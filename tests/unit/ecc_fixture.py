"""JSON publication shared by the fake ECC commands and their fixtures."""

import json
import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_json(path, data):
    staged = NamedTemporaryFile("w", dir=path.parent, delete=False)
    try:
        with staged:
            json.dump(data, staged)
        os.replace(staged.name, path)
    finally:
        Path(staged.name).unlink(missing_ok=True)


def tune_cli_source(root):
    # Detached workers launch the double without the test suite on sys.path.
    shutil.copyfile(__file__, root / "ecc_fixture.py")
    return Path(__file__).with_name("tune_cli.py").read_text()
