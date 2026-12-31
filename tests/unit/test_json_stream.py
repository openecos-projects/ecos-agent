"""Exercise the bounded JSON reader independently of the ECC adapter."""

import json
import subprocess
import sys

import pytest

from ecos_agent.runtime.json_stream import _object, run_bounded_json_object


def test_json_member_boundaries_and_limits():
    value = {
        'k"ey': ['a\\"}],\\', {"nested": [True, False, None, -3.56e-6, "π"]}],
        "big": [{"tricky": '\\"]}},{:'}] * 9,
        "small": "abc",
        "tail": {"ok": True},
    }
    raw = " \n" + json.dumps(value, ensure_ascii=False, indent=2)
    expected = {**value, "omittedLargeFields": ["big"]}
    del expected["big"]
    for width in range(1, len(raw) + 1):
        chunks = (raw[i : i + width] for i in range(0, len(raw), width))
        assert _object(chunks, frozenset({"big", "small"}), 5, 256) == expected
    raw = '{"z":"123456789012345","a":[1,2,3,4,5,6,7],"tail":true}'
    assert _object(iter(raw), frozenset(), 5, 12) == {
        "omittedLargeFields": ["a", "z"],
        "tail": True,
    }


@pytest.mark.parametrize(
    "bad",
    [
        "[1,,2]",
        "[,1]",
        '{,"a":1}',
        "[1, ]",
        '{"a":1,}',
        "[1 2]",
        '{"a":1 "b":2}',
        '[{"a":1} {"b":2}]',
        '["a""b"]',
        "[{]]",
        "[[}]",
        "[{]{}]",
        "[" + "1, " * 64 + ",2]",
        "[" + "1, " * 64 + "2 3,4]",
        "[truefalse]",
        "[1-2]",
        "[01]",
        "[1.]",
        "[foo]",
    ],
)
def test_omitted_container_rejects_invalid_structure(bad):
    raw = '{"big":[0,' + bad + ',3],"tail":1}'
    for width in range(1, len(raw) + 1):
        chunks = (raw[i : i + width] for i in range(0, len(raw), width))
        with pytest.raises(ValueError):
            _object(chunks, frozenset({"big"}), 2, 32)


def test_array_batches_preserve_split_values_and_tail():
    values = [1] * 64 + [2.5, 1e-10, "a", "b", {"x": 1}, {"x": 2, "y": 3}, [4]]
    raw = json.dumps({"big": values, "tail": 1})
    for split in range(len(raw)):
        chunks = iter([raw[:split], raw[split:]])
        assert _object(chunks, frozenset({"big"}), 2, 32) == {
            "omittedLargeFields": ["big"],
            "tail": 1,
        }


def test_json_subprocess_utf8_stderr_fallback_and_deadline(tmp_path):
    def run(script, timeout=5, **options):
        return run_bounded_json_object(
            [sys.executable, "-c", script], cwd=tmp_path, timeout=timeout, **options
        )

    code, parsed, _, err, _ = run(
        r"""import sys
sys.stderr.write("x"*300000)
sys.stdout.buffer.write(b' ' * (262144-7) + '{"x":"π"}'.encode("utf-8"))
""",
        stderr_limit=30,
    )
    assert (code, parsed, err) == (0, {"x": "π"}, "x" * 30)
    assert run("print('plain text')", field_limit=5) == (0, None, "plain", "", False)
    with pytest.raises(subprocess.TimeoutExpired):
        run("import time; print('{',flush=True); time.sleep(5)", timeout=0.1)


def test_json_key_bound_and_omission_cap():
    raw = json.dumps({str(i): i for i in range(132)})
    result = _object(iter(raw), frozenset(), 8, 8, max_keys=3)
    assert result.pop("omittedLargeFieldsTruncated") is True
    assert result.pop("omittedLargeFields") == sorted(str(i) for i in range(3, 131))
    assert result == {"0": 0, "1": 1, "2": 2}


def test_json_duplicate_releases_allowance():
    raw = '{"a":1234,"b":2,"a":1,"b":234}'
    assert _object(iter(raw), frozenset(), 8, 8, total_limit=4) == {"a": 1, "b": 234}


def test_long_names_cannot_bypass_retention_limit():
    first, second = "a" * 33000, "b" * 33000
    raw = json.dumps({first: 1, second: 2, "tail": 3})
    result = _object(iter([raw]), frozenset(), 8, 8, total_limit=65536)
    assert result == {first: 1, "tail": 3, "omittedLargeFields": [second]}


def test_default_value_and_key_limits():
    value = '"' + "x" * (2 * 1024 * 1024 - 2) + '"'
    chunks = iter(['{"a":', value, ',"b":', value, ',"c":', value, ',"d":', value, ',"e":0}'])
    result = _object(chunks, frozenset(), 8, len(value))
    assert result["omittedLargeFields"] == ["e"]
    raw = json.dumps({str(i): i for i in range(2049)})
    assert _object(iter([raw]), frozenset(), 8, 8)["omittedLargeFields"] == ["2048"]


def test_subprocess_passes_through_memory_and_key_limits(tmp_path):
    code, parsed, *_ = run_bounded_json_object(
        [sys.executable, "-c", """print('{"a":123,"b":123,"c":4,"d":5}')"""],
        cwd=tmp_path,
        timeout=5,
        total_limit=5,
        max_keys=2,
    )
    assert code == 0
    assert parsed == {"a": 123, "c": 4, "omittedLargeFields": ["b", "d"]}
