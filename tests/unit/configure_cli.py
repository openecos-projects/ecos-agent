"""Minimal public CLI double for the combinational configure fixture."""

import json
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(args[args.index("--project") + 1])
if args[:2] == ["project", "apply"]:
    assert {
        "design.top=alu",
        "design.frequency_mhz=80",
        "flow.no_clock=True",
        "flow.preset=syn_sta",
    } <= set(args)
    assert args[args.index("--add-rtl") + 1] == "rtl/alu.v"
    (root / "ecc.toml").write_text(
        '[design]\nname="chip"\ntop="alu"\nfrequency_mhz=80\nrtl=["rtl/alu.v"]\n[flow]\nno_clock=true\n'
    )
else:
    assert args[:2] == ["workspace", "create"] and args[-1] == "baseline"
    (root / "baseline").mkdir()
    (root / "project.json").write_text(
        json.dumps(
            {
                "base_design": {"top_module": "alu"},
                "workspaces": [{"workspace_id": "baseline", "workspace_path": "baseline"}],
            }
        )
    )
