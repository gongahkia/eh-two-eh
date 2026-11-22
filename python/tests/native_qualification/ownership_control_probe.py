"""Structural validation and cross-control checks for disposable reference vectors."""

import hashlib
import json
from collections.abc import Callable
from itertools import pairwise

from operation_vectors import (
    ARITIES,
    DOMAINS,
    EXPECTED_DIGESTS,
    as_array,
    identity,
    path,
    raw_bytes,
    read_control,
    vectors,
    wire,
)
from yeokcham import codec
from yeokcham.codec import Value
from yeokcham.errors import Code, ContentError, require

MAX = 2**63 - 1
CAPS = (64, 8192, 4194304, 67108864, 83886080, 16384)
MARKER_DOMAIN = b"yeokcham/space-attachment/v1\0"


def check(predicate: bool, detail: str) -> None:
    require(predicate, Code.INVALID_CONTENT, detail)


def number(value: Value, high: int = MAX) -> int:
    check(type(value) is int and 0 <= value <= high, "unsigned range")
    assert type(value) is int
    return value


def optional_number(value: Value, high: int = MAX) -> None:
    if value is not None:
        number(value, high)


def field(value: Value, literal: int) -> None:
    require(type(value) is int and value == literal, Code.UNSUPPORTED, "feature")


def native(value: Value, native_kind: int | None = None) -> list[Value]:
    row = as_array(value, 8)
    field(row[0], 0)
    field(row[6], 77)
    raw_bytes(row[1], 16)
    raw_bytes(row[2], 8)
    number(row[3], 2**32 - 1)
    number(row[4], 2**32 - 1)
    kind = number(row[5], 2)
    check(native_kind is None or native_kind == kind, "native kind")
    raw_bytes(row[7], 20)
    return row


def binding(value: Value) -> None:
    location, ancestors = as_array(value, 2)
    names = path(location)
    chain = [native(item, 2) for item in as_array(ancestors, len(names) + 1)]
    check(all(n[1:5] == chain[0][1:5] for n in chain), "mount scope")
    check(len({wire(n) for n in chain}) == len(chain), "ancestor reuse")


def image(value: Value) -> int:
    entry, mode, oid = as_array(value, 3)
    i = number(mode, 3)
    native(entry, (0, 0, 1, 2)[i])
    raw_bytes(oid, 32)
    return i


def component(value: Value) -> None:
    path([value])


def slot(value: Value) -> None:
    parent, leaf = as_array(value, 2)
    native(parent, 2)
    component(leaf)


def limits(value: Value) -> None:
    for item, cap in zip(as_array(value, 6), CAPS, strict=True):
        number(item, cap)


def inventory(
    value: Value,
    get_path: Callable[[Value], tuple[bytes, ...]],
    *,
    disjoint: bool = False,
) -> list[tuple[bytes, ...]]:
    rows = as_array(value)
    require(len(rows) <= CAPS[1], Code.RESOURCE_LIMIT, "path inventory")
    names = [get_path(item) for item in rows]
    require(
        sum(sum(map(len, row)) for row in names) <= CAPS[2],
        Code.RESOURCE_LIMIT,
        "aggregate path bytes",
    )
    check(all(a < b for a, b in pairwise(names)), "inventory order or duplicate")
    if disjoint:
        check(all(a != b[: len(a)] for a, b in pairwise(names)), "prefix overlap")
    return names


def action(row: list[Value]) -> None:
    raw_bytes(row[2], 16)
    number(row[3])
    number(row[4], CAPS[1] - 1)
    path(row[5])
    native(row[6], 2)
    kind = number(row[11], 2)
    field(row[12], 3)
    nonnull = tuple(value is not None for value in row[7:11])
    check(
        nonnull
        == (
            (False, True, True, False),
            (True, True, True, True),
            (True, False, False, True),
        )[kind],
        "action pre/post/slot layout",
    )
    for value in row[7:9]:
        if value is not None:
            image(value)
    for value in row[9:11]:
        if value is not None:
            slot(value)
    check(kind != 1 or row[9] == row[10], "exchange slot")


def actions(
    value: Value, op: Value, generation: int, paths: list[tuple[bytes, ...]]
) -> None:
    rows = as_array(value)
    names = inventory(
        rows, lambda item: path(as_array(item, ARITIES[1])[5]), disjoint=True
    )
    affected = set(paths)
    for i, item in enumerate(rows):
        row = as_array(item, ARITIES[1])
        field(row[0], 1)
        field(row[1], 1)
        check(row[2:5] == [op, generation, i], "action scope")
        action(row)
        check(names[i] in affected, "action outside scope")


def expected(value: Value) -> None:
    version, cursor, next_seq = as_array(value, 3)
    number(version)
    optional_number(cursor, MAX - 1)
    optional_number(next_seq, MAX - 1)


def plan(row: list[Value]) -> None:
    field(row[4], 0)
    raw_bytes(row[5], 16)
    space, seq = as_array(row[6], 2)
    check(raw_bytes(space, 16) == row[3], "target Space")
    number(seq, MAX - 1)
    expected(row[8])
    raw_bytes(row[9], 16)
    binding(row[10])
    for i in (7, 11, 12, 13, 14):
        raw_bytes(row[i], 32)
    limits(row[15])
    field(row[16], 0)
    check(row[18] == [] and row[13] == row[14], "obstruction or safety State")
    actions(row[19], row[5], 0, inventory(row[17], path))
    raw_bytes(row[20], 16)


def entry(value: Value) -> tuple[bytes, ...]:
    name, entry_image, length, mtime, ctime = as_array(value, 5)
    if image(entry_image) == 3:
        check(length is None, "directory length")
    else:
        number(length)
    optional_number(mtime)
    optional_number(ctime)
    return path(name)


def observation(row: list[Value]) -> None:
    binding(row[4])
    raw_bytes(row[5], 32)
    optional_number(row[6])
    optional_number(row[7])
    number(row[8])
    field(row[9], 0)
    limits(row[10])
    inventory(row[11], entry)


def side(value: Value) -> int:
    row = as_array(value)
    check(bool(row), "side")
    kind = number(row[0], 2)
    check(len(row) == (2 if kind == 1 else 1), "side arity")
    if kind == 1:
        image(row[1])
    return kind


def pair(row: list[Value]) -> None:
    raw_bytes(row[2], 16)
    number(row[3])
    check(number(row[4]) > 0, "pair serial")
    number(row[5], CAPS[1] - 1)
    raw_bytes(row[6], 32)
    kind = number(row[7], 4)
    sides = [side(item) for item in row[8:11]]
    check(kind > 1 or 2 not in sides, "unknown exact side")
    number(row[11], 3)
    if row[12] is not None:
        check(kind == 3, "unexpected location")
        locator, leaf, item = as_array(row[12], 3)
        binding(locator)
        component(leaf)
        native(item)


def digests(value: Value, *, sorted_ids: bool) -> None:
    rows = as_array(value)
    require(len(rows) <= CAPS[1], Code.RESOURCE_LIMIT, "proof inventory")
    items = [raw_bytes(item, 32) for item in rows]
    check(len(set(items)) == len(items), "duplicate digest")
    if sorted_ids:
        check(items == sorted(items), "digest order")


def materialized(row: list[Value]) -> None:
    raw_bytes(row[2], 16)
    number(row[3])
    raw_bytes(row[4], 32)
    check(number(row[5]) <= number(row[6]), "serial interval")
    raw_bytes(row[7], 32)
    raw_bytes(row[8], 32)
    digests(row[9], sorted_ids=False)


def recovery(row: list[Value]) -> None:
    raw_bytes(row[4], 16)
    generation = number(row[5])
    check(generation > 0, "noninitial recovery")
    for i in (6, 9, 10, 11):
        raw_bytes(row[i], 32)
    number(row[7])
    kind = number(row[8], 1)
    limits(row[12])
    if kind == 0:
        check(row[13:15] == [[], []], "keep-current mutation")
    actions(row[14], row[4], generation, inventory(row[13], path))
    digests(row[15], sorted_ids=True)
    raw_bytes(row[16], 16)


def confirm(row: list[Value]) -> None:
    raw_bytes(row[4], 16)
    number(row[5])
    raw_bytes(row[6], 32)
    raw_bytes(row[7], 16)
    field(row[8], 0)


def request(row: list[Value]) -> None:
    field(row[4], 0)
    raw_bytes(row[5], 16)
    raw_bytes(row[6], 32)


def handoff(row: list[Value]) -> None:
    raw_bytes(row[3], 32)
    binding(row[4])
    binding(row[5])
    check(row[4] != row[5], "same handoff binding")
    raw_bytes(row[6], 16)
    field(row[7], 1)
    field(row[8], 2)


VALIDATORS = (
    plan,
    action,
    observation,
    pair,
    materialized,
    recovery,
    confirm,
    request,
    handoff,
)


def read(raw: bytes) -> list[Value]:
    row = read_control(raw)
    tag = number(row[0], len(VALIDATORS) - 1)
    if tag in (0, 2, 5, 6, 7, 8):
        raw_bytes(row[2], 32)
    if tag in (0, 2, 5, 6, 7):
        raw_bytes(row[3], 16)
    VALIDATORS[tag](row)
    return row


def marker(raw: bytes) -> tuple[bytes, bytes, bytes, bytes]:
    row = as_array(codec.decode(raw, max_bytes=192, max_items=7, max_depth=2), 6)
    field(row[0], 10)
    field(row[1], 1)
    repo = raw_bytes(row[2], 32)
    space = raw_bytes(row[3], 16)
    token = raw_bytes(row[4], 16)
    intent = raw_bytes(row[5], 32)
    check(wire(row) == raw, "canonical marker")
    return repo, space, token, intent


def check_edges(records: tuple[list[Value], ...]) -> None:
    pl, ac, orig, pa, mat, rec, conf, req, ha = records
    root_scope = pl[2:4]
    plan_id = identity(pl)
    check(pl[19] == [ac] and pl[11] == identity(orig), "plan inventory")
    check(
        orig[2:4] == root_scope and orig[4:6] == [pl[10], pl[13]], "observation scope"
    )
    # The historical exchange vector describes one private slot. Its stage
    # role is vacant after exchange while its retained role contains preimage.
    check(pa[2:4] == ac[2:4] and pa[5] == ac[4], "pair owner and ordinal")
    finished = [
        *orig[:5],
        pl[7],
        210,
        None,
        100,
        *orig[9:11],
        [[ac[5], ac[8], 7, 10, 20]],
    ]
    check(pa[6] == identity(finished), "post observation")
    check(pa[7:12] == [1, [1, ac[8]], [0], [1, ac[7]], 3], "exchange post pair")
    check(
        mat[2:5] == [pl[5], 0, plan_id]
        and mat[7:10] == [pl[7], identity(finished), [identity(pa)]],
        "materialized references",
    )
    check(number(mat[5]) <= number(pa[4]) <= number(mat[6]), "materialized serial")
    check(
        rec[2:7] == [*root_scope, pl[5], 1, plan_id] and rec[11] == orig[5],
        "recovery owner and result",
    )
    check(conf[2:8] == [*root_scope, pl[5], 0, plan_id, pl[20]], "confirmation context")
    check(req[2:7] == [*root_scope, 0, pl[5], plan_id], "request context")
    check(ha[2] == pl[2], "handoff context")


def rejects(call: Callable[[], object]) -> None:
    try:
        call()
    except ContentError:
        return
    raise AssertionError("admitted invalid reference")


def main() -> None:
    data = vectors()
    shapes = (5, 2, 2, 2, 2, 4, 4, 5, 6)
    extra = (18, 11, 9, 7, 9, 5, 8, 4, 8)
    bad_values: tuple[Value, ...] = ([None], 9, 9, 9, [b"x" * 32] * 2, 0, 7, 7, 9)
    count = 0
    for index, row in enumerate(data):
        raw = wire(row)
        assert read(raw) == row
        assert (
            hashlib.sha256(DOMAINS[index] + b"\0" + raw).hexdigest()
            == EXPECTED_DIGESTS[index]
        )
        wrong_width, bad_feature = row.copy(), row.copy()
        wrong_width[shapes[index]] = b"x"
        bad_feature[extra[index]] = bad_values[index]
        for blob in (
            raw + b"\0",
            raw[:-1],
            wire(row[:-1]),
            wire([index, 2, *row[2:]]),
            wire([99, 1, *row[2:]]),
            wire(wrong_width),
            wire(bad_feature),
        ):
            rejects(lambda blob=blob: read(blob))
            count += 1
    check_edges(data)
    changed = [row.copy() for row in data]
    changed[6][7] = b"x" * 16
    assert read(wire(changed[6])) == changed[6]
    rejects(lambda: check_edges(tuple(changed)))
    print(
        json.dumps(
            {
                "canonical_controls": len(data),
                "encoding_and_shape_negatives": count,
                "cross_record_negative": 1,
                "physical_authorization": False,
            }
        )
    )


if __name__ == "__main__":
    main()
