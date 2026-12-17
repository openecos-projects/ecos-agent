"""Check relative imports as well as absolute ones, including function-scoped imports."""

import ast
import importlib.util
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]
SRC = ROOT / "src" / "ecos_agent"


def imports(path):
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level and path.is_relative_to(SRC):
                package = ".".join(path.parent.relative_to(ROOT / "src").parts)
                module = importlib.util.resolve_name("." * node.level + module, package)
            for alias in node.names:
                yield module + "." + alias.name


def test_only_stdlib():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["dependencies"] == [] and project["requires-python"] == ">=3.11"
    assert set(project["scripts"]) == {"ecos-agent", "ecc-mcp"}
    for path in SRC.rglob("*.py"):
        for name in imports(path):
            assert name.split(".")[0] in sys.stdlib_module_names | {"ecos_agent"}, (path, name)


def test_engines_are_external():
    for folder in (SRC, ROOT / "tests"):
        for path in folder.rglob("*.py"):
            for name in imports(path):
                assert not {"chipcompiler", "fecompiler"}.intersection(name.split(".")), (
                    path,
                    name,
                )


def test_layer_direction():
    allowed = {
        "core": {"core"},
        "contracts": {"contracts", "core"},
        "protocol": {"protocol", "core", "security", "contracts"},
        "adapters": {"adapters", "runtime", "security", "core", "contracts"},
        "runtime": {"runtime", "security", "core"},
        "security": {"security", "runtime", "core"},
        "knowledge": {"knowledge", "core", "contracts"},
        "sessions": {"sessions", "adapters", "contracts", "security", "runtime", "core"},
    }
    for path in SRC.rglob("*.py"):
        layer = path.relative_to(SRC).parts[0]
        if layer not in allowed:
            continue
        for name in imports(path):
            if name.startswith("ecos_agent."):
                target = name.split(".")[1]
                assert target in allowed[layer] or target in {
                    "__version__",
                    "CONTRACT_VERSION",
                    "SERVER_NAME",
                    "MCP_PROTOCOL_VERSIONS",
                }, (path, name)
