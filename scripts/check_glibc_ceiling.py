"""Reject Linux onedir bundles that require glibc newer than 2.34."""

import argparse
import os
import re
import subprocess
from pathlib import Path

CEILING = (2, 34)
# In GNU readelf's version needs entries, Flags follows Name. Definitions reverse them.
REQUIREMENT = re.compile(rb"\bName:\s+GLIBC_(\d+(?:\.\d+)+)\s+Flags:")


def check(bundle: Path) -> None:
    count = 0
    violations = []
    for path in sorted(bundle.rglob("*")):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        count += 1
        output = subprocess.check_output(
            ["readelf", "-WV", path], env={**os.environ, "LC_ALL": "C"}
        )
        for version in sorted(set(REQUIREMENT.findall(output))):
            if tuple(map(int, version.split(b"."))) > CEILING:
                violations.append(f"{path} requires GLIBC_{version.decode()}")

    if not count:
        raise SystemExit(f"No ELF files found in {bundle}")
    ceiling = ".".join(map(str, CEILING))
    if violations:
        raise SystemExit(f"glibc {ceiling} ceiling exceeded:\n" + "\n".join(violations))
    print(f"Checked {count} ELF files against glibc {ceiling}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    check(parser.parse_args().bundle)
