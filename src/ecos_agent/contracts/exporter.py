"""Export the exact bytes consumed by the running agent."""

import sys
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

from ecos_agent.contracts.catalog import TOOLS
from ecos_agent.contracts.loader import CONTRACT, DIGEST, FILENAME, RAW
from ecos_agent.core.atomic import write_bytes_atomic


def check() -> str:
    for root in (Path.cwd(), Path(__file__).resolve().parents[3]):
        path = root / "contracts" / FILENAME
        if (root / "src/ecos_agent/contracts").is_dir() and not path.is_file():
            raise ValueError("Missing root contract")
        if path.is_file() and path.read_bytes() != RAW:
            raise ValueError("Contract differs from packaged copy")
    names = [row["name"] for key in ("canonicalTools", "optionalTools") for row in CONTRACT[key]]
    if (
        names != sum(CONTRACT["profiles"].values(), [])
        or len(names) != len(TOOLS)
        or len(CONTRACT["canonicalTools"]) != CONTRACT["canonicalCount"]
    ):
        raise ValueError("Tool profile mismatch")
    for spec in TOOLS.values():
        actions = spec.input_schema["properties"].get("action", {}).get("enum", [])
        if spec.actions and set(spec.actions) != set(actions):
            raise ValueError(f"Incomplete action policies for {spec.name}")
    for item in CONTRACT["playbooks"]:
        data = files("ecos_agent.knowledge.playbooks").joinpath(item["filename"]).read_bytes()
        slug = item["slug"]
        if (
            len(data),
            sha256(data).hexdigest(),
            f"ecc://playbooks/{slug}",
            f"playbook_{slug}",
        ) != tuple(item[k] for k in ("bytes", "sha256", "uri", "promptName")):
            raise ValueError(f"Playbook mismatch: {slug}")
    return DIGEST


def export(path: Path | None) -> None:
    if path is None:
        sys.stdout.buffer.write(RAW)
    else:
        write_bytes_atomic(path, RAW)
