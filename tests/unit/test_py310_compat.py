"""Exercise the Python 3.10 fallback even on hosts with the standard TOML reader."""

import hashlib
import importlib
import json
import math
import shutil
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from ecos_agent.adapters.ecc_backend.configure import project_configure
from ecos_agent.adapters.ecc_backend.diagnostics import read_clock_config
from ecos_agent.adapters.rtl import fastcheck
from ecos_agent.core import toml as toml_mod
from ecos_agent.core.capabilities import CapabilityProfile
from ecos_agent.runtime.project import LocalProject

ROOT = Path(__file__).resolve().parents[2]
PROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
ECC = """
[design]
top = "chip"
rtl = [
    "rtl/top.sv", # input
    'rtl/alu.v',
]
frequency_mhz = 125.5
sdc = "timing.toml"

[flow]
preset = 'syn_sta'
no_clock = false
"""
PARAMS = """
[params]
"floorplan.core_utilization" = 0.45
"place.enable_plots" = false
[design]
frequency_mhz = 1_000
[flow]
no_clock = true
"""
TIMING = '''
primary_clocks = """
# Default timing
create_clock -name clk -period 10 [get_ports clk]
"""
input_delays = ""
'''
CODEX = """
[mcp_servers.ecos_ecc]
command = "/usr/bin/python3"
args = ["-I", "/opt/ecos/ecos-agent.pyz", "mcp"]
env = { ECOS_ECC_BIN = "/opt/ecos/bin/ecc" }
"""
RICH = (
    r'''
bare-key_1 = "π # inside \b\t\n\f\r\"\\\u03b1\U0001F600"
'quoted.key' = 'literal \n #'
a.b.c = 1
a . "b.c" . d = 2
"" = ""
multiline = """
a "quote" and "" plus \
    continued

end"""""
numbers = [0, +42, -1_234, 0xDE_AD, 0o7_55, 0b10_01, 1.0, 1e5, -0.5e-2, 1_000.5, 1e+1_0]
special = [inf, +inf, -inf, nan, +nan, -nan]
timestamps = [
    2025-01-02T03:04:05Z, # UTC
    2025-01-02 03:04:05.123456+08:00,
    2025-01-02t03:04:05.12-03:30,
    2025-01-02t03:04:05z,
    2025-01-02T03:04:05, 2025-01-02, 03:04:05.123456789,
]
mixed = [false, [1, 2,], { k = true, a.b = { c = [1] }, a.d = 2 }, {}]
'''
    + r"""
literal = '''
a 'quote' and '' plus \n
end'''''
[engine."options.v1"] # implicit parent
enabled = true
[engine]
name = "ECC"
[[engine.runs]]
id = 1
[engine.runs.result]
ok = false
[[engine.runs.steps]]
name = "synthesis"
[[engine.runs.steps]]
name = "sta"
[[engine.runs]] # new namespace
id = 2
[engine.runs.result]
ok = true
[[engine.runs.steps]]
name = "sta"
"""
)


def test_string_profile():
    core = CapabilityProfile.CORE
    assert isinstance(core, str) and core == "core"
    assert str(core) == f"{core}" == ", ".join([core]) == "core"
    assert json.dumps([core]) == '["core"]'


def assert_same(actual, expected):
    assert type(actual) is type(expected)
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key in expected:
            assert_same(actual[key], expected[key])
    elif isinstance(expected, list):
        for item, reference in zip(actual, expected, strict=True):
            assert_same(item, reference)
    elif isinstance(expected, float) and math.isnan(expected):
        assert math.isnan(actual)
    else:
        assert actual == expected


@pytest.mark.parametrize(
    "text",
    [PROJECT, ECC, PARAMS, TIMING, CODEX, RICH, RICH.replace("\n", "\r\n")],
    ids=["pyproject", "ecc", "params", "timing", "codex", "rich", "crlf"],
)
def test_toml_parity(text, monkeypatch):
    parsed = toml_mod._loads_fallback(text)
    if sys.version_info >= (3, 11):
        stdlib = importlib.import_module("tomllib")
        assert toml_mod.TOMLDecodeError is stdlib.TOMLDecodeError
        assert_same(parsed, stdlib.loads(text))
    monkeypatch.setattr(toml_mod, "_TOMLLIB", None)
    assert_same(toml_mod.loads(text), parsed)
    assert_same(toml_mod.load(BytesIO(text.encode())), parsed)


def test_fallback_values():
    data = toml_mod._loads_fallback(RICH)
    assert data["a"] == {"b": {"c": 1}, "b.c": {"d": 2}}
    assert data["multiline"] == 'a "quote" and "" plus continued\n\nend""'
    assert data["literal"] == "a 'quote' and '' plus \\n\nend''"
    assert data["numbers"] == [0, 42, -1234, 57005, 493, 9, 1.0, 1e5, -0.005, 1000.5, 1e10]
    assert data["timestamps"] == [
        datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        datetime(2025, 1, 2, 3, 4, 5, 123456, timezone(timedelta(hours=8))),
        datetime(2025, 1, 2, 3, 4, 5, 120000, timezone(-timedelta(hours=3, minutes=30))),
        datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        datetime(2025, 1, 2, 3, 4, 5),
        date(2025, 1, 2),
        time(3, 4, 5, 123456),
    ]
    first, second = data["engine"]["runs"]
    assert first["steps"] == [{"name": "synthesis"}, {"name": "sta"}]
    assert second == {"id": 2, "steps": [{"name": "sta"}], "result": {"ok": True}}


@pytest.mark.parametrize(
    "text",
    [
        "a=1\na=2",
        "[a]\n[a]",
        "a.b=1\n[a]",
        "[a.b]\n[a]\nb.c=1",
        "a=1\n[a.b]",
        "a=[]\n[[a]]",
        "[[a]]\n[a]",
        "[a]\n[[a]]",
        "a={}\na.b=1",
        "a={b={}}\n[a.b.c]",
        "a={x=1,x=2}",
        "a={x={}, x.y=2}",
        "a={x=1,}",
        "a={x=1,\ny=2}",
        "a={x=1",
        "a=[1,2",
        "a=[,]",
        "a=[1 2]",
        "[a",
        "[[a]",
        "a..b=1",
        "bad!=1",
        "π=1",
        "x=true false",
        "x=TRUE",
        "x=1\ry=2",
        "x=1 # \x00",
        'x="open',
        "x='open",
        'x="""open',
        "x='''open",
        'x="a\nb"',
        "x='a\nb'",
        "x='\x7f'",
        'x="\x01"',
        r'x="\q"',
        r'x="\uD800"',
        r'x="\U00110000"',
        r'x="\u123"',
        r'x="\u+123"',
        "x=01",
        "x=-01",
        "x=1__0",
        "x=1_",
        "x=0x_1",
        "x=+0b10",
        "x=01.5",
        "x=.1",
        "x=1.",
        "x=1e_2",
        "x=1_.2",
        "x=1._2",
        "x=1e+",
        "x=2025-02-29",
        "x=25:00:00",
        "x=12:00:00Z",
        "x=2025-01-02T03:04:05+08:60",
    ],
)
def test_invalid_toml(text, monkeypatch):
    with pytest.raises(toml_mod.TOMLDecodeError):
        toml_mod._loads_fallback(text)
    monkeypatch.setattr(toml_mod, "_TOMLLIB", None)
    with pytest.raises(toml_mod.TOMLDecodeError):
        toml_mod.loads(text)
    with pytest.raises(toml_mod.TOMLDecodeError):
        toml_mod.load(BytesIO(text.encode()))


def test_binary_input(monkeypatch):
    monkeypatch.setattr(toml_mod, "_TOMLLIB", None)
    with pytest.raises(ValueError):
        toml_mod.load(BytesIO(b'x="\xff"'))
    with pytest.raises(TypeError):
        toml_mod.load(StringIO("x=1"))
    stream = Mock()
    stream.read.return_value = bytearray(b"x=1")
    assert toml_mod.load(stream) == {"x": 1}


def test_fallback_in_adapters(tmp_path, monkeypatch):
    monkeypatch.setattr(toml_mod, "_TOMLLIB", None)
    config = tmp_path / "ecc.toml"
    config.write_text(ECC)
    (tmp_path / "timing.toml").write_text(TIMING)
    params = tmp_path / "home/params.toml"
    params.parent.mkdir()
    params.write_text(PARAMS)
    assert read_clock_config(config) == (False, 125.5)
    assert read_clock_config(params) == (True, 1000.0)
    project = LocalProject(tmp_path, None)
    files = [Path("rtl/top.sv"), Path("rtl/alu.v")]
    (tmp_path / "rtl").mkdir()
    for file in files:
        (tmp_path / file).touch()
    assert fastcheck._inputs(project, {}, project.guard) == (files, [], {}, "chip")
    preview = project_configure(
        project, Mock(), {"action": "configure", "frequencyMhz": 200, "dryRun": True}
    )["proposedConfig"]
    assert preview["clockPort"] == "clk" and preview["frequencyMhz"] == 200
    assert preview["topModule"] == "chip" and preview["flowPreset"] == "syn_sta"
    config.write_text("flow.no_clock=true\n[design")
    assert read_clock_config(config) == (None, None)


@pytest.fixture(scope="module")
def python310():
    for candidate in ("/usr/bin/python3", "python3.10", sys.executable, "python3", "python"):
        if binary := shutil.which(candidate):
            version = subprocess.check_output([binary, "-ISB", "--version"], text=True)
            if version.startswith("Python 3.10."):
                return binary
    pytest.skip("Python 3.10 interpreter unavailable")


def test_cold_imports_python310(python310):
    src = ROOT / "src"
    for path in sorted((src / "ecos_agent").rglob("*.py")):
        parts = path.relative_to(src).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        result = subprocess.run(
            [
                python310,
                "-ISB",
                "-c",
                "import importlib, sys; sys.path.insert(0, sys.argv[1]); "
                "print(importlib.import_module(sys.argv[2]).__file__)",
                src,
                module,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, (module, result.stderr)
        assert result.stdout.strip() == str(path)
        assert "ModuleNotFoundError" not in result.stderr


def test_zipapp_python310(python310, tmp_path):
    app = tmp_path / "ecos-agent.pyz"

    def run(*args, stdin=""):
        result = subprocess.run(
            [python310, *args],
            cwd=tmp_path,
            env={"PATH": str(tmp_path), "HOME": str(tmp_path)},
            input=stdin,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert "ModuleNotFoundError" not in result.stdout + result.stderr
        return result.stdout.strip()

    run("-IB", ROOT / "scripts/build_zipapp.py", "--output", app)
    assert "usage: ecos-agent" in run("-I", app, "--help")
    version = toml_mod.loads(PROJECT)["project"]["version"]
    assert run("-I", app, "--version") == version
    raw = (ROOT / "contracts/mcp_contract.v1.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert run("-I", app, "contract", "check") == digest
    probe = json.loads(run("-I", app, "probe", "--json"))
    assert probe["contractDigest"] == digest
    assert probe["profiles"] == ["core"]
    assert probe["tools"] == json.loads(raw)["profiles"]["core"]
    assert len(probe["tools"]) == 31
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "resources/list"},
    ]
    stdin = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests)
    replies = [json.loads(line) for line in run("-I", app, "mcp", stdin=stdin).splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert all(r["jsonrpc"] == "2.0" for r in replies)
    init, tools, books = [r["result"] for r in replies]
    assert init["serverInfo"] == {"name": "ecc-mcp", "version": version}
    assert [t["name"] for t in tools["tools"]] == probe["tools"]
    assert len(books["resources"]) == 9
