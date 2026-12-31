"""Keep bounded members of a JSON object while draining a subprocess's pipes."""

import codecs
import json
import os
import re
import subprocess
import time
from collections.abc import Iterable, Iterator
from itertools import chain
from pathlib import Path
from threading import Thread

from ecos_agent.runtime.process import stop_child
from ecos_agent.security.environment import child_environment

_TOKEN = re.compile(r'[^][{},:" \t\r\n]+|[][{},:"]')
_STRING_MARK = re.compile(r'["\\]')
_KEY_LIMIT = 65536
_MAX_DEPTH = 1024
_BLOCK = 262144

# Consume runs of common array elements in C. Leave partial elements to the
# scanner, which carries string, delimiter and separator state across blocks.
_NUM = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
_SHORT_NUM = r"-?(?:0|[1-9][0-9]{0,31})(?:\.[0-9]{1,32})?(?:[eE][+-]?[0-9]{1,8})?"
_JSON_ATOM = re.compile(r"(?:true|false|null|" + _NUM + r")")
_INTEGERS = re.compile(r"(?:(?:0|[1-9][0-9]{0,31}),[ \t\r\n]*){32,}")
_STRING = r'"[^"\\]*"'
_STRINGS = re.compile(r"(?:" + _STRING + r", *){1,4096}")
_ATOMS = re.compile(r"(?:" + _SHORT_NUM + r", *|true, *|false, *|null, *){1,4096}")
_PAIR = _STRING + r": *(?:" + _SHORT_NUM + r"|" + _STRING + r"|true|false|null)"
_SINGLE_ROWS = re.compile(r"(?:\{" + _PAIR + r"\}, *){1,4096}")
_ROWS = re.compile(r"(?:\{" + _PAIR + r"(?:, *" + _PAIR + r")*\}, *){1,4096}")


def _array_run(text: str, index: int) -> re.Match[str] | None:
    """Only consume complete comma-terminated items, never part of a number."""
    first = text[index]
    if first == '"':
        return _STRINGS.match(text, index)
    if first == "{":
        return _SINGLE_ROWS.match(text, index) or _ROWS.match(text, index)
    if first.isdigit() and (run := _INTEGERS.match(text, index)):
        return run
    return _ATOMS.match(text, index)


def _blocks(chunks: Iterable[str]) -> Iterator[str]:
    for chunk in chunks:
        for offset in range(0, len(chunk), _BLOCK):
            yield chunk[offset : offset + _BLOCK]


def _pieces(chunks: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Yield fragments split at root separators, checking even discarded containers."""
    stack: list[str] = ["{"]
    last = "{"
    atom = ""
    quoted = escaped = False
    for text in _blocks(chunks):
        start = 0
        pos = int(escaped)
        escaped = False
        while pos < len(text):
            if quoted:
                mark = _STRING_MARK.search(text, pos)
                if not mark:
                    break
                pos = mark.end()
                if mark[0] == "\\":
                    escaped = pos == len(text)
                    pos += 1
                else:
                    quoted = False
                continue

            match = _TOKEN.search(text, pos)
            if last == "atom" and (not match or match.start() != 0):
                if not _JSON_ATOM.fullmatch(atom):
                    raise ValueError
                atom = ""
                last = "value"
            if not match:
                break
            if not stack:
                raise ValueError
            pos = match.end()
            token = match[0]
            parent = stack[-1]
            if token in (",", ":", "]", "}"):
                if last == "atom":
                    if not _JSON_ATOM.fullmatch(atom):
                        raise ValueError
                    atom = ""
                if token == ":":
                    if last != "key":
                        raise ValueError
                elif token == ",":
                    if last not in ("atom", "value"):
                        raise ValueError
                else:
                    if parent != ("[" if token == "]" else "{") or last not in (
                        parent,
                        "atom",
                        "value",
                    ):
                        raise ValueError
                if len(stack) == 1:
                    yield text[start : match.start()], token
                    start = pos
                if token in "]}":
                    stack.pop()
                    last = "value"
                else:
                    last = token
                continue

            if parent == "{" and last in ("{", ","):
                if token != '"':
                    raise ValueError
                last = "key"
                quoted = True
                continue
            if last == "atom" and token[0] not in '[{"':
                atom += token
                if len(atom) > 4096:
                    raise ValueError
                continue  # A primitive continued directly from the previous block.
            if last not in (":", "[", ","):
                raise ValueError

            if parent == "[" and (batch := _array_run(text, match.start())):
                last = ","
                pos = batch.end()
                continue
            if token in ("[", "{"):
                if len(stack) >= _MAX_DEPTH:
                    raise ValueError
                stack.append(token)
                last = token
            elif token == '"':
                quoted = True
                last = "value"
            else:
                if len(token) > 4096:
                    raise ValueError
                last = "atom"
                atom = token
        yield text[start:], ""
    if last == "atom" and not _JSON_ATOM.fullmatch(atom):
        raise ValueError


def _members(chunks: Iterator[str]) -> Iterator[tuple[str, str, bool]]:
    """Yield the key, value fragment and end flag for each top-level member."""
    for text in chunks:
        if text := text.lstrip():
            if not text.startswith("{"):
                raise ValueError
            break
    else:
        raise ValueError

    key = None
    parts: list[str] = []
    size = 0
    empty = True
    done = False
    for part, sep in _pieces(chain([text[1:]], chunks)):
        if done:
            if sep or part.strip():
                raise ValueError
            continue
        if not size:
            part = part.lstrip()
        size += len(part)
        if key is None:
            if size > _KEY_LIMIT:
                raise ValueError
            if part:
                parts.append(part)
            if not sep:
                continue
            if sep == "}" and not size and empty:
                done = True
                continue
            if sep != ":" or not isinstance(key := json.loads("".join(parts)), str):
                raise ValueError
            empty = False
            parts.clear()
            size = 0
        else:
            if sep and (sep not in ",}" or not size):
                raise ValueError
            if part or sep:
                yield key, part, bool(sep)
            if sep:
                done = sep == "}"
                key = None
                size = 0
    if not done:
        raise ValueError


def object_keys(chunks: Iterator[str]) -> Iterator[str]:
    """Inspect top-level names without retaining the corresponding values."""
    for key, _, end in _members(chunks):
        if end:
            yield key


def _object(
    chunks: Iterator[str],
    bulk_keys: frozenset[str],
    bulk: int,
    limit: int,
    total_limit: int = 8 * 1024 * 1024,
    max_keys: int = 2048,
) -> dict:
    result: dict = {}
    sizes: dict[str, int] = {}
    omitted: set[str] = set()
    truncated = False
    # Bound names separately so many long keys cannot bypass the value budget.
    name_limit = max(total_limit, _KEY_LIMIT)
    name_chars = retained = size = 0
    parts: list[str] | None = []
    for key, part, end in _members(chunks):
        if not size:
            # A duplicate replaces the previous value and releases its allowance.
            if key in result:
                retained -= sizes.pop(key)
                name_chars -= len(key)
                del result[key]
            omitted.discard(key)
        size += len(part)
        if parts is not None:
            if (
                size > (bulk if key in bulk_keys else limit)
                or retained + size > total_limit
                or name_chars + len(key) > name_limit
                or len(result) >= max_keys
            ):
                parts = None
                if len(omitted) < 128:
                    omitted.add(key)
                else:
                    truncated = True
            elif part:
                parts.append(part)
        if end:
            if parts is not None:
                result[key] = json.loads("".join(parts))
                sizes[key] = size
                name_chars += len(key)
                retained += size
            parts, size = [], 0
    if omitted:
        result["omittedLargeFields"] = sorted(omitted)
    if truncated:
        result["omittedLargeFieldsTruncated"] = True
    return result


def run_bounded_json_object(
    argv: list[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    role: str = "frontend",
    bulk_keys: frozenset[str] = frozenset(),
    bulk_field_limit: int = 32768,
    field_limit: int = 2 * 1024 * 1024,
    total_limit: int = 8 * 1024 * 1024,
    max_keys: int = 2048,
    stderr_limit: int = 256 * 1024,
) -> tuple[int, object | None, str, str, bool]:
    """Return status, parsed object, stdout prefix, stderr and whether raw JSON is usable."""
    deadline = time.monotonic() + timeout
    child = subprocess.Popen(
        argv,
        cwd=cwd,
        env=child_environment(role),
        start_new_session=os.name == "posix",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
    )
    err = bytearray()
    raw = ""
    parsed = None
    object_started = truncated = False

    def chunks() -> Iterator[str]:
        nonlocal raw, object_started, truncated
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        # For object output only retain a bounded error prefix. Other output
        # needs the full fallback allowance for the caller's JSON decoder.
        capture = field_limit
        started = False
        assert child.stdout is not None
        with child.stdout as stream:
            while True:
                block = stream.read(_BLOCK)
                if time.monotonic() >= deadline:
                    return
                text = decoder.decode(block, final=not block)
                if not started and (prefix := text.lstrip()):
                    started = True
                    if prefix.startswith("{"):
                        object_started = True
                        capture = min(field_limit, 256 * 1024 + 1)
                if len(raw) + len(text) > capture:
                    truncated = True
                if len(raw) < capture:
                    raw += text[: capture - len(raw)]
                yield text
                if not block:
                    return

    def read_stdout() -> None:
        nonlocal parsed
        source = chunks()
        try:
            parsed = _object(
                source, bulk_keys, bulk_field_limit, field_limit, total_limit, max_keys
            )
        except (ValueError, RecursionError):
            for _ in source:
                pass

    def read_stderr() -> None:
        assert child.stderr is not None
        with child.stderr as stream:
            while block := stream.read(65536):
                err.extend(block[: stderr_limit - len(err)])

    # Bound even a blocked read (including pipes inherited by descendants).
    threads = [Thread(target=reader, daemon=True) for reader in (read_stdout, read_stderr)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
            if thread.is_alive() or time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
        code = child.wait(timeout=max(0.0, deadline - time.monotonic()))
    except BaseException:
        stop_child(child)
        raise
    usable = not truncated and (not object_started or parsed is not None)
    return (
        code,
        parsed,
        raw if code or parsed is None else "",
        err.decode("utf-8", "replace"),
        usable,
    )
