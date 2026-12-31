"""Read TOML with the standard library or a TOML 1.0 parser on Python 3.10."""

import importlib
import re
import sys
from datetime import date, datetime, time
from typing import Any, BinaryIO, NoReturn

try:
    _TOMLLIB = importlib.import_module("tomllib") if sys.version_info >= (3, 11) else None
except ModuleNotFoundError:
    _TOMLLIB = None


class _FallbackTOMLDecodeError(ValueError):
    pass


TOMLDecodeError: type[ValueError] = (
    _TOMLLIB.TOMLDecodeError if _TOMLLIB is not None else _FallbackTOMLDecodeError
)
_Table = dict[str, Any]


def loads(text: str) -> dict[str, Any]:
    if _TOMLLIB is not None:
        return _TOMLLIB.loads(text)
    return _loads_fallback(text)


def load(stream: BinaryIO) -> dict[str, Any]:
    if _TOMLLIB is not None:
        return _TOMLLIB.load(stream)
    data = stream.read()
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("File must be opened in binary mode")
    return _loads_fallback(data.decode("utf-8"))


_BARE = re.compile(r"[A-Za-z0-9_-]+")
_FORBIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
_CONTINUATION = re.compile(r"[ \t]*\n[ \t\n]*")
_DIGITS = r"[0-9](?:_?[0-9])*"
_NUMBER = re.compile(
    r"(?P<base>0(?:x[\da-fA-F](?:_?[\da-fA-F])*|o[0-7](?:_?[0-7])*|b[01](?:_?[01])*))"
    rf"|[+-]?(?:inf|nan|(?:0|[1-9](?:_?[0-9])*)(?:\.{_DIGITS})?(?:[eE][+-]?{_DIGITS})?)",
    re.ASCII,
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]+))?")
_OFFSET = re.compile(r"[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]")


class _Parser:
    def __init__(self, text: str):
        self.text = text.replace("\r\n", "\n")
        self.pos = 0
        # Containers stay in the result. Track declarations by identity so each
        # array element has its own namespace even when the key path repeats.
        self.kinds: dict[int, str] = {}

    def fail(self, message: str) -> NoReturn:
        line = self.text.count("\n", 0, self.pos) + 1
        column = self.pos - self.text.rfind("\n", 0, self.pos)
        raise TOMLDecodeError(f"{message} (at line {line}, column {column})")

    def peek(self) -> str:
        return self.text[self.pos : self.pos + 1]

    def take(self, token: str) -> bool:
        if not self.text.startswith(token, self.pos):
            return False
        self.pos += len(token)
        return True

    def expect(self, token: str) -> None:
        if not self.take(token):
            self.fail(f"Expected {token!r}")

    def match(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        found = pattern.match(self.text, self.pos)
        if found:
            self.pos = found.end()
        return found

    def space(self) -> None:
        while self.peek() in (" ", "\t"):
            self.pos += 1

    def trivia(self) -> None:
        """Skip spaces, comments and newlines between statements or array items."""
        while True:
            self.space()
            if self.take("#"):
                end = self.text.find("\n", self.pos)
                self.pos = len(self.text) if end < 0 else end
            if not self.take("\n"):
                return

    def parse(self) -> _Table:
        if invalid := _FORBIDDEN.search(self.text):
            self.pos = invalid.start()
            self.fail("Invalid character")
        root: _Table = {}
        current = root
        self.trivia()
        while self.peek():
            if self.take("["):
                current = self.header(root)
            else:
                self.assign(current)
            self.space()
            if self.peek() not in ("", "#", "\n"):
                self.fail("Expected end of statement")
            self.trivia()
        return root

    def key(self) -> list[str]:
        parts = []
        while True:
            self.space()
            if self.peek() in ("'", '"'):
                parts.append(self.string(key=True))
            elif bare := self.match(_BARE):
                parts.append(bare[0])
            else:
                self.fail("Expected key")
            self.space()
            if not self.take("."):
                return parts

    def descend(self, table: _Table, path: list[str], *, header: bool) -> _Table:
        for name in path:
            child = table.setdefault(name, {})
            kind = self.kinds.get(id(child))
            if header and kind == "array":
                child = child[-1]
            elif not isinstance(child, dict) or kind == "inline":
                self.fail("Cannot extend value")
            elif not header:
                if kind == "explicit":
                    self.fail("Cannot redefine table with dotted key")
                self.kinds[id(child)] = "dotted"
            table = child
        return table

    def header(self, root: _Table) -> _Table:
        array = self.take("[")
        *path, name = self.key()
        self.expect("]]" if array else "]")
        parent = self.descend(root, path, header=True)
        if array:
            if name not in parent:
                parent[name] = []
                self.kinds[id(parent[name])] = "array"
            if self.kinds.get(id(parent[name])) != "array":
                self.fail("Cannot redefine value as array of tables")
            table: _Table = {}
            parent[name].append(table)
        else:
            table = parent.setdefault(name, {})
            if not isinstance(table, dict) or id(table) in self.kinds:
                self.fail("Table already defined")
        self.kinds[id(table)] = "explicit"
        return table

    def assign(self, table: _Table) -> None:
        *path, name = self.key()
        self.expect("=")
        self.space()
        parent = self.descend(table, path, header=False)
        if name in parent:
            self.fail("Duplicate key")
        parent[name] = self.value()

    def string(self, *, key: bool = False) -> str:
        quote = self.peek()
        self.pos += 1
        multi = not key and self.take(quote * 2)
        if multi:
            self.take("\n")
        pieces = []
        while char := self.peek():
            if char == quote:
                if not multi:
                    self.pos += 1
                    return "".join(pieces)
                if self.take(quote * 3):
                    for _ in range(2):
                        if self.take(quote):
                            pieces.append(quote)
                    return "".join(pieces)
            if char == "\n" and not multi:
                self.fail("Newline in string")
            self.pos += 1
            if quote == '"' and char == "\\":
                if multi and self.match(_CONTINUATION):
                    continue
                char = self.escape()
            pieces.append(char)
        self.fail("Unterminated string")

    def escape(self) -> str:
        char = self.peek()
        if char in _ESCAPES:
            self.pos += 1
            return _ESCAPES[char]
        if char in ("u", "U"):
            width = 4 if char == "u" else 8
            start = self.pos + 1
            digits = self.text[start : start + width]
            if len(digits) == width and re.fullmatch("[0-9a-fA-F]+", digits):
                code = int(digits, 16)
                if code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF:
                    self.pos = start + width
                    return chr(code)
        self.fail("Invalid escape")

    def value(self) -> Any:
        if self.peek() in ('"', "'"):
            return self.string()
        if self.take("["):
            return self.array()
        if self.take("{"):
            return self.inline()
        if self.take("true"):
            return True
        if self.take("false"):
            return False
        if day := self.match(_DATE):
            parsed = date.fromisoformat(day[0])
            if self.peek() in ("T", "t", " "):
                self.pos += 1
                if clock := self.match(_TIME):
                    return datetime.combine(parsed, self.clock(clock, self.match(_OFFSET)))
                self.pos -= 1
            return parsed
        if clock := self.match(_TIME):
            return self.clock(clock)
        if number := self.match(_NUMBER):
            if number["base"]:
                return int(number[0], 0)
            if number[0].lstrip("+-").replace("_", "").isdigit():
                return int(number[0])
            return float(number[0])
        self.fail("Expected value")

    @staticmethod
    def clock(clock: re.Match[str], offset: re.Match[str] | None = None) -> time:
        # Python 3.10 accepts only three or six fractional digits and numeric offsets.
        fraction = (clock[2] or "")[:6].ljust(6, "0")
        zone = offset[0] if offset else ""
        if zone in ("Z", "z"):
            zone = "+00:00"
        return time.fromisoformat(f"{clock[1]}.{fraction}{zone}")

    def array(self) -> list[Any]:
        items = []
        self.trivia()
        while not self.take("]"):
            items.append(self.value())
            self.trivia()
            if self.take("]"):
                break
            self.expect(",")
            self.trivia()
        return items

    def inline(self) -> _Table:
        table: _Table = {}
        self.space()
        if not self.take("}"):
            while True:
                self.assign(table)
                self.space()
                if self.take("}"):
                    break
                self.expect(",")
        self.kinds[id(table)] = "inline"
        return table


def _loads_fallback(text: str) -> dict[str, Any]:
    if not isinstance(text, str):
        raise TypeError("Expected a string")
    parser = _Parser(text)
    try:
        return parser.parse()
    except TOMLDecodeError:
        raise
    except (ValueError, RecursionError) as exc:
        parser.fail(str(exc))
