"""Small executable double for the standalone tuning worker."""

import json
import os
import sys
from pathlib import Path

from ecc_fixture import write_json

args = sys.argv[1:]
if args == ["version", "--json"]:
    version = Path(__file__).with_name("version")
    print(json.dumps({"version": version.read_text() if version.exists() else "1.0"}))
    sys.exit(0)
root = Path(args[args.index("--project") + 1])
manifest = root / "project.json"
data = json.loads(manifest.read_text())
quality = root / "quality.json"
report = json.loads(quality.read_text()) if quality.is_file() else {}


def snapshot(ws, value, state, extra_metrics=()):
    path = root / ws / "home/engineering-snapshot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(
        path,
        {
            "workspaceId": ws,
            "workspaceRevision": 2 if state == "Unstart" else 3,
            "flow": {"steps": [{"name": "sta", "state": state}]},
            "metrics": [{"id": "sta_setup_wns", "value": value, "unit": "ns"}, *extra_metrics],
        },
    )


result = []
start = "synthesis" if (root / "synthesis").exists() else "pre_floorplan"

if args[:2] == ["workspace", "fork"]:
    source, name = args[-2:]
    assert source == "base" and name.startswith("cand_l2_") and f"--from={start}" in args
    if (root / "deny_creation").exists():
        print("token=do-not-repeat /private/path", file=sys.stderr)
        sys.exit(7)
    snapshot(name, -9, "Unstart")
    data["workspaces"].append(
        {"workspace_id": name, "workspace_path": name, "source_workspace_id": source}
    )
    write_json(manifest, data)
    result = [{"workspace_revision": 1}]
elif args[:2] == ["workspace", "delete"]:
    name = args[-1]
    assert name.startswith("cand_l2_") and "--expected-revision=3" in args
    data["workspaces"] = [r for r in data["workspaces"] if r["workspace_id"] != name]
    write_json(manifest, data)
elif args[0] == "status":
    steps = ("synthesis", "pre_floorplan", "placement", "cts", "routing", "sta")
    result = [{"step": s, "status": "success"} for s in steps]
elif args[0] == "diagnose":
    result = {}
elif args[:2] == ["param", "list"]:
    keys = (
        "floorplan.core_util",
        "design.frequency_mhz",
        "flow.no_clock",
        "geometry.snapshot",
        "macro.x",
        "placement:place.target_density",
    )
    result = [{"param": k} for k in keys if "placement" not in k or "--step=placement" in args]
    if report:
        for row in result:
            if row["param"] == "placement:place.target_density":
                row.update(firstAffected="placement", value=0.4, support=report["support"])
    if (root / "synthesis").exists():
        result.append({"param": "synthesis.strategy", "value": "DELAY 4"})

elif args[:2] == ["param", "apply"]:
    name = args[args.index("--workspace") + 1]
    assert name.startswith("cand_l2_") and "--set=flow.skip_display_plots=true" in args
    assert all(
        a.split("=")[1]
        in {
            "flow.skip_display_plots",
            "floorplan.core_util",
            "placement:place.target_density",
            "synthesis.strategy",
        }
        for a in args
        if a.startswith("--set=")
    )
    if (root / "thread_drift").exists():
        path = root / name / "home/engineering-snapshot.json"
        record = json.loads(path.read_text())
        record["workspaceSpec"] = {
            "parameters": {
                "cts:placeopt.num_threads": 6,
                "placement:place.target_density": 0.65,
            }
        }
        write_json(path, record)
    result = [{"workspace_revision": 2}]
elif args[0] == "run":
    (root / "started_eda").touch()
    name = args[args.index("--workspace") + 1]
    assert name.startswith("cand_l2_") and f"--from={start}" in args and "--to=sta" in args
    if (root / "fail_fork_input").exists():
        print(
            'failed_step=placement failure_kind=tool_error reason="Invalid committed design path /home/private/file.def.gz" reason_log=06_placement/log/placement.log'
        )
        print("token=never-show-this " + "z" * 120000, file=sys.stderr)
        sys.exit(4)
    if (root / "pause_after_floorplan").is_file():
        import signal
        import time

        def stop(*_):
            (root / "stopped").touch()
            sys.exit(1)

        signal.signal(signal.SIGTERM, stop)
        path = root / name / "home/engineering-snapshot.json"
        d = json.loads(path.read_text())
        d["workspaceRevision"] = 3
        d["flow"]["steps"].append({"name": "post_floorplan", "state": "Success"})
        d["metrics"].append({"id": "die_area", "value": 200, "unit": "um^2"})
        write_json(path, d)
        (root / "active").touch()
        time.sleep(30)
    if report:
        assert os.environ["ECC_TUNING_VERIFY_INPUTS"] == "1"
        snapshot(name, 0.01, "Success", report["coverage"])
    else:
        snapshot(name, 1 if "_r2_" in name else -1, "Success")
elif report and args[:2] == ["report", "tuning"]:
    wid = args[args.index("--workspace") + 1]
    match = report["match"]
    result_quality = dict(
        schemaVersion=1, workspaceId=wid, workspaceRevision=15 if wid == "base" else 3
    )
    if wid == "base":
        assert "--set=placement:place.target_density=0.65" in args
        point = dict(
            key="placement:place.target_density",
            before=0.4,
            after=0.65,
            changed=match != "noop",
            firstAffected="placement",
        )
        result_quality["parameters"] = dict(
            preview=dict(valid=True, changes=[point], errors=[], firstAffected="placement")
        )
    else:
        assert "--compare=base" in args
        result_quality["states"] = dict(
            gate="warning",
            delivery="not_requested",
            eligibility="excluded" if match == "excluded" else "review",
        )
        result_quality["comparison"] = dict(
            baselineId="base",
            match=match if match != "excluded" else "verified",
            reasons=["tools_changed", "/private/path"],
        )
    result = [dict(quality=result_quality)]
else:
    assert args[0] == "log"
print(json.dumps(result))
