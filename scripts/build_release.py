"""Bundle the contract with immutable content and checksum the staged release."""

import argparse
import gzip
import hashlib
import io
import json
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encoded(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    src = ROOT / "src/ecos_agent"
    contract = ROOT / "contracts/mcp_contract.v1.json"
    data = contract.read_bytes()
    if (src / "contracts" / contract.name).read_bytes() != data:
        raise ValueError("Contract drift")
    spec = json.loads(data)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    files = {contract.name: data, "LICENSE": (ROOT / "LICENSE").read_bytes()}
    for path in sorted((ROOT / "contracts").rglob("*.json")):
        files[path.relative_to(ROOT / "contracts").as_posix()] = path.read_bytes()
    for book in spec["playbooks"]:
        raw = (src / "knowledge/playbooks" / book["filename"]).read_bytes()
        if len(raw) != book["bytes"] or sha(raw) != book["sha256"]:
            raise ValueError("Playbook drift")
        files["playbooks/" + book["filename"]] = raw
    meta = dict(
        agentVersion=version,
        contractVersion=spec["contractVersion"],
        serverName=spec["serverName"],
        contractDigest=sha(data),
        schemaVersion=1,
    )
    files["manifest.json"] = encoded({**meta, "files": {k: sha(v) for k, v in files.items()}})
    target = out / f"ecos-agent-contract-{version}.tar.gz"
    with (
        target.open("wb") as stream,
        gzip.GzipFile(fileobj=stream, mode="wb", filename="", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as archive,
    ):
        for name, raw in sorted(files.items()):
            item = tarfile.TarInfo(name)
            item.size = len(raw)
            archive.addfile(item, io.BytesIO(raw))
    artifacts = {}
    for path in sorted(out.glob("ecos*")):
        if path.is_file() and path.name.endswith((".tar.gz", ".whl", ".pyz")):
            with path.open("rb") as f:
                artifacts[path.name] = dict(
                    bytes=path.stat().st_size, sha256=hashlib.file_digest(f, "sha256").hexdigest()
                )
    manifest = encoded({**meta, "artifacts": artifacts})
    (out / "release-manifest.json").write_bytes(manifest)
    sums = {k: v["sha256"] for k, v in artifacts.items()}
    sums["release-manifest.json"] = sha(manifest)
    (out / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(sums.items())), encoding="utf-8"
    )
    print(f"Verified {len(files)} contract files and indexed {len(artifacts)} artifacts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    build(parser.parse_args().dist)
