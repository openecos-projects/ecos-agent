"""Black-box regression adapted from ECC's managed workspace fork CLI suite."""

import json
import os
from pathlib import Path

import pytest

from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.core import toml as tomllib
from ecos_agent.core.errors import ToolError
from ecos_agent.core.models import PolicyTier
from ecos_agent.runtime.discovery import resolve_ecc_bin


def make_pdk(root: Path):
    def put(name, content=""):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    put("VERSION", "ics55-v2\n")
    put("prtech/techLEF/N551P6M_ecos.lef", "VERSION 5.8 ;\n")
    # Workspace creation checks the ICS55 9T standard profile before forking.
    standard_corners = (
        "ss_v1p08_125c",
        "ss_v1p08_-40c",
        "tt_v1p2_25c",
        "ff_v1p32_-40c",
        "ff_v1p32_125c",
    )
    for vt in ("SVT", "LVT", "HVT"):
        prefix = f"IP/STD_cell/ICsprout55_SC9T_BASIC_{vt}"
        cell = f"ICsprout55_9T{vt}"
        put(f"{prefix}/lef/{cell}_basic.lef", "VERSION 5.8 ;\n")
        for corner in standard_corners:
            put(f"{prefix}/liberty/{cell}_{corner}_basic_nldm.lib", "library(test) { }\n")
        put(f"{prefix}/gds/{cell}_basic.gds")
    for name in ("IC055L_GPIO3P3V_CDG_6M_0901", "IC055L_PAD_1P6M_5IM_T4M2"):
        put(f"IP/IO/gds/{name}.gds")
    put("techfile/icsprout55.layermap")
    put("techfile/itf/ICsprout55_lefdef.map")
    for rc in ("TYP", "RCbest", "RCworst", "Cbest", "Cworst"):
        put(f"techfile/itf/ICsprout55_{rc}.itf")
        put(f"techfile/signoff/ICsprout55_{rc}.captab")


def test_real_ecc_fork(tmp_path, monkeypatch):
    binary = os.getenv("ECOS_TEST_ECC_BIN") or os.getenv("ECOS_ECC_BIN")
    if not binary:
        pytest.skip("Set ECOS_TEST_ECC_BIN to the real ECC CLI")
    monkeypatch.setenv("UV_NO_SYNC", "1")
    monkeypatch.setenv("UV_FROZEN", "1")
    pdk = tmp_path / "pdk"
    make_pdk(pdk)
    monkeypatch.setenv("ECC_PDK_ROOT", str(pdk))
    project = tmp_path / "project"
    runner = EccSubprocessRunner(resolve_ecc_bin(binary), tmp_path)
    runner.run("init", str(project), "--design-name", "gcd", plain=True)
    (project / "rtl").mkdir(exist_ok=True)
    (project / "rtl/gcd.v").write_text("module gcd(input clk); endmodule\n")
    runner.run(
        "project",
        "apply",
        "--project",
        str(project),
        "--add-rtl",
        "rtl/gcd.v",
        "--plain",
        plain=True,
    )
    runner.run("workspace", "create", "--project", str(project), "source", "--plain", plain=True)
    source = project / "source"

    def snapshot():
        return {
            p.relative_to(source): p.read_bytes()
            for folder in ("home", "config")
            for p in (source / folder).rglob("*")
            if p.is_file()
        }

    before = snapshot()
    assert Path("home/engineering-snapshot.json") in before
    reader = LocalRead(project, runner, {})
    writer = LocalMutate(reader, PolicyTier.CANDIDATE)
    args = {"workspaceId": "source", "from": "sta"}
    writer.candidate_create({**args, "candidateId": "cand_plots_off", "sets": ["sta.max_paths=17"]})
    params = tomllib.loads((project / "cand_plots_off/home/params.toml").read_text())["params"]
    assert params["skip_display_plots"] is True
    assert params["sta_max_paths"] == 17
    metadata = reader.param_list({"workspaceId": "cand_plots_off", "all": True})
    assert isinstance(metadata, list)
    assert (
        next(r for r in metadata if r["param"] == "flow.skip_display_plots")["current_value"]
        is True
    )
    with pytest.raises(ToolError, match="rolled back"):
        writer.candidate_create(
            {**args, "candidateId": "cand_bad_patch", "sets": ["sta.max_paths=bogus"]}
        )
    assert not (project / "cand_bad_patch").exists()
    manifest = json.loads((project / "project.json").read_bytes())
    assert [r["workspace_id"] for r in manifest["workspaces"]] == ["source", "cand_plots_off"]
    assert snapshot() == before
