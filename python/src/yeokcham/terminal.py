"""Terminal capabilities and cell-aware layout for human output."""

import os
import shlex
import shutil
import sys
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass


def _cells(character: str) -> int:
    if unicodedata.category(character) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(character) in ("W", "F") else 1


def cells(text: str) -> int:
    return sum(map(_cells, text))


@dataclass(frozen=True)
class Terminal:
    columns: int
    color: bool = False
    utf8: bool = True

    @classmethod
    def detect(cls) -> "Terminal":
        try:
            columns = os.get_terminal_size(sys.stdout.fileno()).columns
        except OSError:
            columns = 0
        if not columns:
            columns = shutil.get_terminal_size(fallback=(80, 24)).columns
        color = (
            sys.stdout.isatty()
            and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb"
        )
        utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
        return cls(columns, color, utf8)

    def paint(self, text: str, style: str) -> str:
        return f"\x1b[{style}m{text}\x1b[0m" if self.color and text else text

    def wrap(
        self, text: str, *, prefix: str = "", continuation: str = ""
    ) -> Iterator[str]:
        """Keep all characters, including significant spaces in diff lines."""
        start = 0
        used = cells(prefix)
        for index, character in enumerate(text):
            width = _cells(character)
            if index > start and width and used + width > self.columns:
                yield prefix + text[start:index]
                prefix = continuation
                start = index
                used = cells(prefix)
            used += width
        yield prefix + text[start:]

    def shell(self, arguments: list[str]) -> Iterator[str]:
        """Fold a copyable command between arguments when it fits."""
        line = shlex.quote(arguments[0])
        for argument in arguments[1:]:
            word = shlex.quote(argument)
            if cells(line) + cells(word) + 3 > self.columns:
                yield line + " \\"
                line = "  " + word
            else:
                line += " " + word
        yield line

    def paragraph(self, text: str) -> Iterator[str]:
        """Wrap prose between words where possible."""
        line = ""
        width = 0
        for word in text.split():
            size = cells(word)
            if line and width + 1 + size > self.columns:
                yield line
                line, width = "", 0
            if size > self.columns:
                yield from self.wrap(word)
            elif line:
                line += " " + word
                width += 1 + size
            else:
                line, width = word, size
        if line:
            yield line
