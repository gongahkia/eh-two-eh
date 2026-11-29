"""Render text patches with exact gutters and independent matching of reused blocks."""

from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise

from .terminal import Terminal


@dataclass(frozen=True)
class _Line:
    marker: str
    text: str
    before: int | None = None
    after: int | None = None
    newline: bool = True


def _lines(patch: list[str]) -> Iterator[_Line]:
    before = after = 0
    for raw in patch:
        if raw.startswith("@@"):
            _, old_range, new_range, _ = raw.split(" ", 3)
            before = int(old_range[1:].partition(",")[0])
            after = int(new_range[1:].partition(",")[0])
            yield _Line("@", raw.rstrip("\n"))
            continue

        marker = raw[0]
        old_number = before if marker != "+" else None
        new_number = after if marker != "-" else None
        yield _Line(
            marker, raw[1:].rstrip("\n"), old_number, new_number, raw.endswith("\n")
        )
        before += marker != "+"
        after += marker != "-"


def _reused(rows: list[_Line]) -> set[int]:
    removed = [index for index, line in enumerate(rows) if line.marker == "-"]
    added = [index for index, line in enumerate(rows) if line.marker == "+"]
    before = [
        (rows[index].text.lstrip(" \t"), rows[index].newline) for index in removed
    ]
    after = [(rows[index].text.lstrip(" \t"), rows[index].newline) for index in added]
    matches = SequenceMatcher(None, before, after, autojunk=False)
    reused: set[int] = set()
    for old, new, length in matches.get_matching_blocks():
        left = removed[old : old + length]
        right = added[new : new + length]
        for (first_old, first_new), (next_old, next_new) in pairwise(
            zip(left, right, strict=True)
        ):
            first = rows[first_old]
            second = rows[first_new]
            assert first.before is not None and second.after is not None
            contiguous = (
                first.before + 1 == rows[next_old].before
                and second.after + 1 == rows[next_new].after
            )
            if contiguous and any(
                character.isalnum()
                for index in (first_old, next_old)
                for character in rows[index].text
            ):
                reused.update((first_old, first_new, next_old, next_new))
    return reused


def render_patch(patch: list[str], terminal: Terminal) -> Iterator[str]:
    rows = list(_lines(patch))
    reused = _reused(rows)
    if reused:
        yield from terminal.wrap("  -~ / +~  Matching text on both sides")
    digits = len(
        str(max((max(line.before or 0, line.after or 0) for line in rows), default=0))
    )
    numbered = terminal.columns >= 96
    for index, row in enumerate(rows):
        if row.marker == "@":
            for line in terminal.wrap(row.text):
                yield terminal.paint(line, "2;36")
            continue
        gutter = ""
        if numbered:
            gutter = f"{row.before or '':>{digits}} {row.after or '':>{digits}} | "
        marker = row.marker + "~ " if index in reused else row.marker
        style = "36" if index in reused else {"-": "31", "+": "32"}.get(row.marker)
        for line in terminal.wrap(
            row.text.expandtabs(4),
            prefix=gutter + marker,
            continuation=" " * len(gutter) + "> ",
        ):
            yield terminal.paint(line, style) if style else line
        if not row.newline:
            yield terminal.paint("\\ No newline at end of file", "2")
