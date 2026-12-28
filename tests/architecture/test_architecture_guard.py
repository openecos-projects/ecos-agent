"""Check the entire source tree, including imports deferred until a call or type check."""

import ast
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "ecos_agent"
LAYERS = {
    "core": 0,
    "contracts": 1,
    "security": 1,
    "knowledge": 2,
    "protocol": 2,
    "runtime": 2,
    "adapters": 3,
    "sessions": 4,
    "bootstrap": 4,
    "cli": 4,
    "__main__": 4,
    "__init__": 4,
}
# Only the composition layer connects distinct components at the same level.
COMPOSITION = {
    "__init__": {"cli"},
    "__main__": {"cli"},
    "cli": {"bootstrap", "sessions"},
    "bootstrap": {"sessions"},
}
LIMITS = {"security/output_budget.py": 400, "security/budget_compaction.py": 400}
Graph = dict[str, set[str]]


def module_name(path: Path) -> str:
    parts = path.with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(("ecos_agent", *parts))


def inventory() -> dict[str, Path]:
    modules = {}
    for path in sorted(SRC.rglob("*.py")):
        name = module_name(path.relative_to(SRC))
        assert name not in modules, f"Ambiguous module {name}"
        modules[name] = path
    return modules


MODULES = inventory()


def component(module: str) -> str:
    owner = module.partition(".")[2].partition(".")[0] or "__init__"
    assert owner in LAYERS, f"Unowned module {module}"
    return owner


def imports(source: bytes, package: str, modules: set[str], filename: str):
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                # 'from . import sibling' names a module, 'from .sibling import f' a symbol.
                child = f"{base}.{alias.name}"
                yield child if child in modules else base


def import_graph(sources: dict[Path, bytes]) -> Graph:
    modules = {module_name(path) for path in sources}
    graph: Graph = {name: set() for name in modules}
    for path, source in sources.items():
        name = module_name(path)
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for target in imports(source, package, modules, str(path)):
            if target.partition(".")[0] == "ecos_agent":
                assert target in modules, f"Unresolved import {name} -> {target}"
                graph[name].add(target)
    return graph


def check_direction(graph: Graph) -> None:
    for name, targets in graph.items():
        owner = component(name)
        for target in targets:
            dependency = component(target)
            if dependency == owner:
                continue
            if LAYERS[dependency] > LAYERS[owner]:
                raise AssertionError(f"Upward import {name} -> {target}")
            if LAYERS[dependency] == LAYERS[owner]:
                assert dependency in COMPOSITION.get(owner, set()), (
                    f"Peer import {name} -> {target}"
                )


def components(graph: Graph) -> Graph:
    result: Graph = {component(name): set() for name in graph}
    for name, targets in graph.items():
        owner = component(name)
        result[owner].update(component(target) for target in targets if component(target) != owner)
    return result


def check_acyclic(graph: Graph) -> None:
    """Tarjan's strongly connected components, including singleton self-imports."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    active: set[str] = set()
    cycles = []

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        active.add(node)
        for child in sorted(graph[node]):
            if child not in index:
                visit(child)
                low[node] = min(low[node], low[child])
            elif child in active:
                low[node] = min(low[node], index[child])
        if low[node] != index[node]:
            return
        group = []
        while True:
            member = stack.pop()
            active.remove(member)
            group.append(member)
            if member == node:
                break
        if len(group) > 1 or node in graph[node]:
            cycles.append(sorted(group))

    for name in sorted(graph):
        if name not in index:
            visit(name)
    assert not cycles, f"Import cycles: {cycles}"


@pytest.fixture(scope="module")
def graph() -> Graph:
    return import_graph({path.relative_to(SRC): path.read_bytes() for path in MODULES.values()})


def test_explicit_owners():
    assert {component(name) for name in MODULES} == LAYERS.keys()


def test_import_direction(graph):
    check_direction(graph)


def test_component_dag(graph):
    check_acyclic(components(graph))


def test_module_dag(graph):
    check_acyclic(graph)


def test_source_sizes():
    paths = {path.relative_to(SRC).as_posix(): path for path in MODULES.values()}
    assert LIMITS.keys() <= paths.keys()
    for name, path in paths.items():
        lines = len(path.read_bytes().splitlines())
        limit = LIMITS.get(name, 700)
        assert lines < limit, f"{name} has {lines} lines, must be below {limit}"


@pytest.mark.parametrize("name", MODULES)
def test_cold_import(name):
    # Isolate every import from pytest, previous imports, site packages and PYTHONPATH.
    result = subprocess.run(
        [
            sys.executable,
            "-ISB",
            "-c",
            "import importlib, sys; sys.path.insert(0, sys.argv[1]); "
            "module = importlib.import_module(sys.argv[2]); print(module.__file__)",
            str(SRC.parent),
            name,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(MODULES[name]), result.stderr


def test_contract_resource_parity():
    resource = Path("contracts/mcp_contract.v1.json")
    assert (ROOT / resource).read_bytes() == (SRC / resource).read_bytes()


@pytest.mark.parametrize(
    "source",
    [
        b"import os, ecos_agent.adapters.backend as backend",
        b"def run():\n    from ..adapters import backend",
        b"if TYPE_CHECKING:\n    from ecos_agent.adapters.backend import Client",
    ],
)
def test_rejects_upward_import(source):
    graph = import_graph({Path("core/api.py"): source, Path("adapters/backend.py"): b""})
    with pytest.raises(AssertionError, match=r"Upward import .*core.api -> .*adapters.backend"):
        check_direction(graph)


def test_package_exports_belong_to_the_entrypoint():
    graph = import_graph(
        {
            Path("__init__.py"): b"SERVER_NAME = 'test'",
            Path("protocol/server.py"): b"from ecos_agent import SERVER_NAME",
        }
    )
    with pytest.raises(AssertionError, match="Upward import"):
        check_direction(graph)


def test_rejects_unowned_leaf_even_without_imports():
    with pytest.raises(AssertionError, match="Unowned module"):
        check_direction(import_graph({Path("unknown/leaf.py"): b""}))


def test_rejects_peer_import():
    graph = import_graph(
        {
            Path("security/__init__.py"): b"from .. import contracts",
            Path("contracts/__init__.py"): b"",
        }
    )
    with pytest.raises(AssertionError, match="Peer import"):
        check_direction(graph)


def test_rejects_two_module_cycle():
    graph = import_graph(
        {Path("core/a.py"): b"from . import b", Path("core/b.py"): b"from .a import value"}
    )
    check_direction(graph)
    with pytest.raises(AssertionError, match=r"Import cycles: .*core.a.*core.b"):
        check_acyclic(graph)


def test_rejects_component_cycle_even_without_module_cycle():
    graph = import_graph(
        {
            Path("contracts/a.py"): b"from ..security import x",
            Path("contracts/b.py"): b"",
            Path("security/x.py"): b"from ..contracts import b",
        }
    )
    check_acyclic(graph)
    with pytest.raises(AssertionError, match="Import cycles: .*contracts.*security"):
        check_acyclic(components(graph))
