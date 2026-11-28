"""Bounded byte-wise TC07 ignore rules for a no-follow tree walk."""

from dataclasses import dataclass, replace

from .errors import Code, ContentError

Path = tuple[bytes, ...]
_Atom = int | None
_Pattern = tuple[_Atom, ...] | None
_ALL = (1 << 256) - 1


class IgnoreSyntax(ValueError):
    def __init__(self, line: int, detail: str):
        self.line = line
        super().__init__(detail)


@dataclass
class IgnoreBudget:
    remaining: int = 16_000_000

    def charge(self, work: int) -> None:
        self.remaining -= work
        if self.remaining < 0:
            raise ContentError(Code.RESOURCE_LIMIT, "ignore matching work budget")


@dataclass(frozen=True)
class IgnoreRule:
    base: Path
    line: int
    include: bool
    basename: bool
    directory_only: bool
    pattern: tuple[_Pattern, ...]

    def matches(self, path: Path, is_directory: bool, budget: IgnoreBudget) -> bool:
        budget.charge(1)
        if self.directory_only and not is_directory:
            return False
        relative = path[len(self.base) :]
        if not relative or path[: len(self.base)] != self.base:
            return False
        if self.basename:
            relative = relative[-1:]
        ends = {0}
        length = len(relative)
        for pattern in self.pattern:
            if not ends:
                return False
            if pattern is None:
                # A whole ** consumes only directory components.
                ends = set(range(min(ends), length + int(is_directory)))
            else:
                ends = {
                    pos + 1
                    for pos in ends
                    if pos < length and _matches(pattern, relative[pos], budget)
                }
        return length in ends


def winner(
    rules: tuple[IgnoreRule, ...], path: Path, directory: bool, budget: IgnoreBudget
) -> IgnoreRule | None:
    return next(
        (rule for rule in reversed(rules) if rule.matches(path, directory, budget)),
        None,
    )


def _matches(pattern: tuple[_Atom, ...], name: bytes, budget: IgnoreBudget) -> bool:
    ends = {0}
    length = len(name)
    for token in pattern:
        if not ends:
            return False
        if token is None:
            start = min(ends)
            budget.charge(length - start + 1)
            ends = set(range(start, length + 1))
        else:
            budget.charge(len(ends))
            ends = {
                pos + 1 for pos in ends if pos < length and token & (1 << name[pos])
            }
    return length in ends


_Byte = tuple[int, bool]
_SLASH = (ord("/"), False)
_STAR = (ord("*"), False)
_HYPHEN = (ord("-"), False)


def _bytes(line: bytes) -> list[_Byte]:
    escaped = False
    parts = []
    for byte in line:
        if escaped:
            if byte == ord("/"):
                raise ValueError("escaped path separator")
            parts.append((byte, True))
            escaped = False
        elif byte == ord("\\"):
            escaped = True
        else:
            parts.append((byte, False))
    if escaped:
        raise ValueError("unfinished escape")
    while parts and parts[-1] == (ord(" "), False):
        parts.pop()
    return parts


def _class(members: list[_Byte]) -> int:
    negated = bool(members and members[0] in ((ord("!"), False), (ord("^"), False)))
    if negated:
        members = members[1:]
    if not members:
        raise ValueError("empty bracket class")
    mask, at = 0, 0
    while at < len(members):
        lo = members[at][0]
        if at + 2 < len(members) and members[at + 1] == _HYPHEN:
            hi = members[at + 2][0]
            if lo > hi:
                raise ValueError("reversed bracket range")
            mask |= ((1 << (hi - lo + 1)) - 1) << lo
            at += 3
        else:
            mask |= 1 << lo
            at += 1
    return _ALL ^ mask if negated else mask


def _component(parts: list[_Byte]) -> _Pattern:
    if not parts or bytes(byte for byte, _ in parts) in (b".", b".."):
        raise ValueError("empty or traversing component")
    if parts == [_STAR, _STAR]:
        return None
    atoms: list[_Atom] = []
    at = 0
    while at < len(parts):
        byte, escaped = parts[at]
        at += 1
        if not escaped and byte == ord("*"):
            if not atoms or atoms[-1] is not None:
                atoms.append(None)
        elif not escaped and byte == ord("?"):
            atoms.append(_ALL)
        elif not escaped and byte == ord("["):
            try:
                end = parts.index((ord("]"), False), at)
            except ValueError as error:
                raise ValueError("unclosed bracket class") from error
            atoms.append(_class(parts[at:end]))
            at = end + 1
        else:
            atoms.append(1 << byte)
    return tuple(atoms)


def _rule(base: Path, number: int, line: bytes) -> IgnoreRule | None:
    if b"\0" in line:
        raise ValueError("NUL in ignore rule")
    if line.startswith(b"#"):
        return None
    parts = _bytes(line)
    if not parts:
        return None
    include = parts[0] == (ord("!"), False)
    if include:
        parts = parts[1:]
    if not parts or len(parts) > 4096:
        raise ValueError("empty or oversized ignore rule")
    anchored = parts[0] == _SLASH
    if anchored:
        parts = parts[1:]
    directory = bool(parts and parts[-1] == _SLASH)
    if directory:
        parts = parts[:-1]
    components: list[list[_Byte]] = [[]]
    for item in parts:
        if item == _SLASH:
            components.append([])
        else:
            components[-1].append(item)
    if len(components) > 64:
        raise ValueError("too many ignore pattern components")
    return IgnoreRule(
        base,
        number,
        include,
        not anchored and len(components) == 1,
        directory,
        tuple(map(_component, components)),
    )


def parse_rules(base: Path, data: bytes) -> tuple[IgnoreRule, ...]:
    rules = []
    for number, line in enumerate(data.split(b"\n"), 1):
        try:
            rule = _rule(base, number, line.removesuffix(b"\r"))
            if rule is not None:
                rules.append(rule)
                if len(rules) > 4096:
                    raise ValueError("too many ignore rules")
        except ValueError as error:
            raise IgnoreSyntax(number, str(error)) from error
    return tuple(rules)


def same_program(base: Path, left: bytes, right: bytes) -> bool:
    """Compare ordered rule semantics while ignoring source line numbers."""
    return tuple(replace(rule, line=0) for rule in parse_rules(base, left)) == tuple(
        replace(rule, line=0) for rule in parse_rules(base, right)
    )
