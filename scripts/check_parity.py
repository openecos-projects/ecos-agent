"""Compare live stdio discovery and policies with the published or a frozen contract."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ecos_agent import __version__
from ecos_agent.contracts.catalog import TOOLS


def verify(baseline: Path) -> None:
    frozen = json.loads(baseline.read_bytes())
    cli = shutil.which("ecos-agent")
    assert cli
    digest = subprocess.check_output([cli, "contract", "check"], text=True).strip()
    raw = subprocess.check_output([cli, "contract", "export"])
    assert hashlib.sha256(raw).hexdigest() == digest
    assert raw == Path("contracts/mcp_contract.v1.json").read_bytes()
    routing = Path("contracts/diagnostic-playbook-routing.v1.json")
    assert routing.read_bytes() == (Path("src/ecos_agent") / routing).read_bytes()
    published = json.loads(raw)
    for key in ("sourceEccCommit", "optionalTools"):
        assert published[key] == frozen[key], key
    # Phase 0 predates the append-only Contract 1.1 and 1.2 tools.
    count = frozen["canonicalCount"]
    assert count in (28, 30, 31) and len(frozen["canonicalTools"]) == count
    core = published["canonicalTools"]
    # Older releases lack exactly these optional numeric tuning targets.
    if frozen.get("contractVersion") != published["contractVersion"]:
        tune = next(t for t in frozen["canonicalTools"] if t["name"] == "ecc_tune_session")
        targets = tune["inputSchema"]["properties"]["targets"]["properties"]
        for key in (
            "maxVddDropMv",
            "maxVssBounceMv",
            "maxVddDropRatio",
            "maxVssBounceRatio",
            "maxWorstVoltageDeviationRatio",
        ):
            assert key not in targets
            targets[key] = {"type": "number"}
    assert core[:count] == frozen["canonicalTools"]
    assert [t["name"] for t in core[28:]] == [
        "ecc_area_estimate",
        "ecc_pdk_inspect",
        "ecc_timing_estimate",
    ]
    tools = core + frozen["optionalTools"]
    assert published["canonicalCount"] == len(core) == 31 and len(tools) == 33
    for row in tools:
        spec = TOOLS[row["name"]]
        assert spec.required_policy.name.lower().replace("_", "-") == row["minimumPolicy"]
        assert {key: v.name.lower().replace("_", "-") for key, v in spec.actions.items()} == row[
            "actionPolicies"
        ]
    books = frozen["playbooks"]
    assert len(books) == len(published["playbooks"]) == 9
    if count < 31:
        # Only playbook 03 changed in 1.2. Keep the frozen identity and check the new
        # content against the published hash and size below, like all other books.
        assert books[2]["filename"] == "03_synthesis_and_timing.md"
        for key in ("sha256", "bytes"):
            books[2][key] = published["playbooks"][2][key]
    requests = []

    def request(method: str, **params: Any):
        requests.append(
            json.dumps(dict(jsonrpc="2.0", id=len(requests) + 1, method=method, params=params))
        )

    request("initialize", protocolVersion="2025-03-26")
    request("tools/list")
    request("resources/list")
    request("prompts/list")
    for book in books:
        request("resources/read", uri="ecc://playbooks/" + book["slug"])
        request("prompts/get", name="playbook_" + book["slug"])
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "PATH": folder, "ECC_API_TOKEN": "test-credential"}
        for key in (
            "ECOS_ECC_BIN",
            "CHIPCOMPILER_ECC_FE_ROOT",
            "ECOS_FE_CLI",
            "ECOS_FE_COMPILER_ROOT",
        ):
            env.pop(key, None)
        for mode, count in (("cloud", 31), ("local", 31), ("local", 32), ("local", 33)):
            if count > len(core):
                binary = Path(folder) / ("ecc-fe" if count == 32 else "chipgeom-probe-cli")
                binary.write_text("#!/bin/sh\nexit 1\n")
                binary.chmod(0o700)
            argv = [cli, "mcp", "--mode", mode]
            if mode == "cloud":
                argv += ["--cloud-url", "https://example.invalid"]
            output = subprocess.check_output(
                argv, env=env, input=("\n".join(requests) + "\n").encode(), timeout=15
            )
            rows = [json.loads(line) for line in output.splitlines()]
            assert [r["id"] for r in rows] == list(range(1, len(requests) + 1))
            init, listing, resources, prompts, *texts = [r["result"] for r in rows]
            assert init["serverInfo"] == {"name": "ecc-mcp", "version": __version__}
            assert init["protocolVersion"] == "2025-03-26"
            expected = [
                {k: t[k] for k in ("name", "description", "inputSchema")} for t in tools[:count]
            ]
            assert listing == {"tools": expected}
            assert len(resources["resources"]) == len(prompts["prompts"]) == len(books)
            for i, book in enumerate(books):
                uri = "ecc://playbooks/" + book["slug"]
                prompt = "playbook_" + book["slug"]
                assert resources["resources"][i]["uri"] == uri
                assert prompts["prompts"][i]["name"] == prompt
                data = texts[2 * i]["contents"][0]["text"].encode()
                assert data == texts[2 * i + 1]["messages"][0]["content"]["text"].encode()
                assert (
                    data
                    == Path("src/ecos_agent/knowledge/playbooks", book["filename"]).read_bytes()
                )
                assert (
                    len(data) == book["bytes"]
                    and hashlib.sha256(data).hexdigest() == book["sha256"]
                )
                assert published["playbooks"][i] == {**book, "uri": uri, "promptName": prompt}
            print(f"{mode} {count} tools, 9 resources and prompts verified")
    print("All minimum and action policies verified", digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "baseline", type=Path, nargs="?", default=Path("contracts/mcp_contract.v1.json")
    )
    verify(parser.parse_args().baseline)
