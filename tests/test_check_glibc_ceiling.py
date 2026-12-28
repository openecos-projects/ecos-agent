"""Exercise the release check offline with a stand-in for GNU readelf."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/check_glibc_ceiling.py"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX readelf double")


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    readelf = tmp_path / "readelf"
    readelf.write_text(
        '#!/bin/sh\ntest "$1" = -WV || exit 1\ntest -s "$2" || exit 1\ntail -c +5 "$2"\n'
    )
    readelf.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    root = tmp_path / "ecos-agent"
    (root / "_internal").mkdir(parents=True)
    return root


def run_check(bundle):
    return subprocess.run([sys.executable, SCRIPT, bundle], capture_output=True, text=True)


def test_accepts_baseline_and_older_requirements(bundle):
    (bundle / "ecos-agent").write_bytes(
        b"\x7fELF\n"
        b"  0x0010:   Name: GLIBC_2.9  Flags: none  Version: 2\n"
        b"  0x0020:   Name: GLIBC_2.34  Flags: none  Version: 3\n"
        b"  0x0030:   Name: GLIBC_2.2.5  Flags: none  Version: 4\n"
        b"  0x0040:   Name: GLIBCXX_3.4  Flags: none  Version: 5\n"
        b"  0x0050: Rev: 1  Flags: none  Index: 2  Cnt: 1  Name: GLIBC_2.35\n"
    )
    (bundle / "_internal/data").write_bytes(b"Name: GLIBC_2.99 Flags: none")
    result = run_check(bundle)
    assert result.returncode == 0, result.stderr
    assert "1 ELF" in result.stdout


def test_reports_all_incompatible_files(bundle):
    (bundle / "ecos-agent").write_bytes(b"\x7fELF\nName: GLIBC_2.35  Flags: none\n")
    (bundle / "_internal/libexample.so.1").write_bytes(b"\x7fELF\nName: GLIBC_2.100  Flags: none\n")
    result = run_check(bundle)
    assert result.returncode != 0
    assert "ecos-agent requires GLIBC_2.35" in result.stderr
    assert "_internal/libexample.so.1 requires GLIBC_2.100" in result.stderr


def test_rejects_empty_bundle(bundle):
    result = run_check(bundle)
    assert result.returncode != 0
    assert "No ELF files" in result.stderr


def test_readelf_failure_stops_check(bundle):
    (bundle / "ecos-agent").write_bytes(b"\x7fELF")
    (bundle.parent / "readelf").write_text("#!/bin/sh\nexit 1\n")
    result = run_check(bundle)
    assert result.returncode != 0
    assert "readelf" in result.stderr
