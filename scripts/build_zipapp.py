"""Build a timestamp-independent Python zip application and verify isolated startup."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]


def smoke(command: list[str]) -> None:
    data = subprocess.check_output([*command, "probe", "--json"], timeout=25)
    info = json.loads(data)
    assert len(data) < 16384 and info["schemaVersion"] == 1
    requests = [
        {
            "jsonrpc": "2.0",
            "method": "initialize",
            "id": 1,
            "params": {"protocolVersion": "2025-03-26"},
        },
        {"jsonrpc": "2.0", "method": "tools/list", "id": 2},
        {"jsonrpc": "2.0", "method": "resources/list", "id": 3},
    ]
    output = subprocess.check_output(
        [*command, "mcp"],
        input="".join(json.dumps(r) + "\n" for r in requests),
        text=True,
        timeout=20,
    )
    init, tools, books = [json.loads(line)["result"] for line in output.splitlines()]
    assert init["serverInfo"] == {"name": "ecc-mcp", "version": info["agentVersion"]}
    assert [t["name"] for t in tools["tools"]] == info["tools"]
    assert len(books["resources"]) == 9


def build(output: Path) -> None:
    src = ROOT / "src"
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as archive:

        def add(name: str, data: bytes) -> None:
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = (0o40755 if name.endswith("/") else 0o100644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)

        add("__main__.py", b"from ecos_agent.cli.main import main\nraise SystemExit(main())\n")
        for path in sorted((src / "ecos_agent").rglob("*")):
            if "__pycache__" in path.parts:
                continue
            name = path.relative_to(src).as_posix()
            if path.is_dir():
                add(name + "/", b"")
            elif path.suffix in {".py", ".json", ".md"}:
                add(name, path.read_bytes())
    smoke([sys.executable, "-I", str(output.resolve())])
    print(f"{output} ({output.stat().st_size} bytes) verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/ecos-agent.pyz")
    build(parser.parse_args().output)
