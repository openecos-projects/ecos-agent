"""Force specific reader/writer interleavings without depending on poll timing."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from ecc_fixture import write_json

from ecos_agent.adapters.ecc_backend.quality import read_snapshot
from ecos_agent.contracts.exporter import export
from ecos_agent.contracts.loader import RAW
from ecos_agent.core.errors import BoundaryError
from ecos_agent.security import path_guard
from ecos_agent.security.path_guard import read_object


@pytest.mark.parametrize("name", ["project.json", "engineering-snapshot.json"])
def test_ecc_reader_sees_only_complete_generations(tmp_path, monkeypatch, name):
    path = tmp_path / name
    old = {"revision": 1}
    new = {"revision": 2, "metrics": [1, 2]}
    write_json(path, old)
    writing, resume = Event(), Event()

    def pause_mid_write(data, stream):
        payload = json.dumps(data)
        stream.write(payload[:5])
        stream.flush()
        writing.set()
        assert resume.wait(5)
        stream.write(payload[5:])

    monkeypatch.setattr(json, "dump", pause_mid_write)
    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(write_json, path, new)
        try:
            assert writing.wait(5)
            assert read_object(path) == old
        finally:
            resume.set()
        writer.result()
    assert read_object(path) == new
    assert list(tmp_path.iterdir()) == [path]


def test_snapshot_poll_reopens_after_empty_and_partial_external_writes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    snapshot = home / "engineering-snapshot.json"
    record = {"workspaceId": "trial", "workspaceRevision": 3}
    payload = json.dumps(record).encode()
    read = path_guard.read_bytes
    observed = []

    # An external ECC may still write in place. Advance it only after the
    # polling reader has actually read each intermediate state from disk.
    with snapshot.open("wb") as writer:
        chunks = iter([payload[:5], payload[5:], b""])

        def read_then_advance(path):
            data = read(path)
            observed.append(data)
            writer.write(next(chunks))
            writer.flush()
            return data

        monkeypatch.setattr(path_guard, "read_bytes", read_then_advance)
        assert read_snapshot(tmp_path, "trial") == record
    assert observed == [b"", payload[:5], payload]


def test_permanent_corruption_and_wrong_shape_still_fail(tmp_path):
    path = tmp_path / "flow.json"
    path.touch()
    with pytest.raises(json.JSONDecodeError):
        read_object(path)
    write_json(path, [])
    with pytest.raises(BoundaryError, match="JSON object"):
        read_object(path)


def test_contract_export_replaces_only_after_a_complete_write(tmp_path, monkeypatch):
    path = tmp_path / "contract.json"
    write_json(path, {"old": True})
    path.chmod(0o640)

    def fail_replace(source, target):
        assert Path(source).parent == path.parent and target == path
        assert Path(source).read_bytes() == RAW
        raise OSError("publication failed")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError, match="publication failed"):
            export(path)
    assert read_object(path) == {"old": True}
    assert list(tmp_path.iterdir()) == [path]
    export(path)
    assert path.read_bytes() == RAW
    assert path.stat().st_mode & 0o777 == 0o640


def test_contract_export_does_not_replace_a_symlink(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="regular output file"):
        export(link)
    assert link.is_symlink()
