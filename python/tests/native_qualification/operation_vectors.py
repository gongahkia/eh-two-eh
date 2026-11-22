"""Independent private-control wire vectors. Reference only."""

import hashlib
import json
from collections.abc import Callable
from itertools import pairwise
from typing import Literal

from yeokcham import codec
from yeokcham.codec import Value
from yeokcham.errors import Code, ContentError, require

DOMAINS = (
    b"yeokcham/plan/v2",
    b"yeokcham/restore-action/v1",
    b"yeokcham/observation/v2",
    b"yeokcham/restore-pair/v1",
    b"yeokcham/restore-materialized/v1",
    b"yeokcham/restore-recovery/v1",
    b"yeokcham/restore-confirmation/v1",
    b"yeokcham/restore-request/v1",
    b"yeokcham/private-migration/v1",
)
EXPECTED_DIGESTS = (
    "07798b6c895a15ae09e81b251491d05acc265cab1336116c74ab072834058237",
    "999090b87aff59fabdc48d5f21ec859b03839c31c32fe0e290cfa7b7dd31913a",
    "7a2fcb7b8e06f5475610cb30f00b1547b9a2196b79ed247d12550dd9915744ea",
    "14167539aac56587567afa2754f65fea6998d54d72228f7361d68a34a9a54e9b",
    "8e9eb2c647fea283dc8a169d5c4c585bd22bb02b0932b4c56e1e4edc475954c0",
    "d9871d64e84093560809bcea028990d7c32ec5230acf9fac0360d00e67ac2acf",
    "724345e672a916e26d7b7de7a2c38c0ffc70863b2e459948027c6abea4e2a510",
    "2596c8e059103fe8c825b8b8c2cd3f1a72e87576a3b7a6c4461e9a410a63ad94",
    "7417eec2b9ad89db75fe5f8798648520819f7589138167bbb1278f366ec24bc6",
)
ARITIES = (21, 13, 12, 13, 10, 17, 9, 7, 9)
REPO = b"r" * 32
SPACE = b"w" * 16
OPERATION = b"o" * 16
TARGET = b"t" * 32
SOURCE = b"s" * 32
KEY = b"one-key"


def wire(value: Value) -> bytes:
    """Independent, intentionally small CBOR constructor for vector values."""

    def header(major: int, n: int) -> bytes:
        lead = major * 32
        if n < 24:
            return bytes((lead + n,))
        if n <= 255:
            return bytes((lead + 24, n))
        if n <= 65535:
            return bytes((lead + 25,)) + n.to_bytes(2, "big")
        if n <= 4294967295:
            return bytes((lead + 26,)) + n.to_bytes(4, "big")
        return bytes((lead + 27,)) + n.to_bytes(8, "big")

    if value is None:
        return bytes.fromhex("f6")
    if type(value) is int and value >= 0:
        return header(0, value)
    if isinstance(value, bytes):
        return header(2, len(value)) + value
    if isinstance(value, list):
        return header(4, len(value)) + b"".join(map(wire, value))
    raise ValueError("not a private wire value")


def identity(value: list[Value], encode: Callable[[Value], bytes] = wire) -> bytes:
    assert type(value[0]) is int
    return hashlib.sha256(DOMAINS[value[0]] + b"\0" + encode(value)).digest()


def vectors() -> tuple[list[Value], ...]:
    def native(kind: int, identifier: int) -> list[Value]:
        return [
            0,
            b"b" * 16,
            bytes.fromhex("000000008000015c"),
            0,
            51,
            kind,
            77,
            bytes([identifier]) * 20,
        ]

    root: list[Value] = [[b"fixture"], [native(2, 1), native(2, 2)]]
    slot: list[Value] = [native(2, 3), b"slot"]
    pre: list[Value] = [native(0, 4), 0, b"x" * 32]
    post: list[Value] = [native(1, 5), 2, b"y" * 32]
    paths: list[Value] = [[b"raw-\xff"]]
    limits: list[Value] = [64, 8192, 4194304, 67108864, 83886080, 16384]
    action: list[Value] = [
        1,
        1,
        OPERATION,
        0,
        0,
        paths[0],
        native(2, 2),
        pre,
        post,
        slot,
        slot,
        1,
        3,
    ]
    observed: list[Value] = [
        2,
        1,
        REPO,
        SPACE,
        root,
        SOURCE,
        100,
        None,
        200,
        0,
        limits,
        [[paths[0], pre, 5, 10, 20]],
    ]
    plan: list[Value] = [
        0,
        1,
        REPO,
        SPACE,
        0,
        OPERATION,
        [SPACE, 1],
        TARGET,
        [4, 3, 4],
        b"a" * 16,
        root,
        identity(observed),
        b"z" * 32,
        SOURCE,
        SOURCE,
        limits,
        0,
        paths,
        [],
        [action],
        b"n" * 16,
    ]
    finished: list[Value] = [
        2,
        1,
        REPO,
        SPACE,
        root,
        TARGET,
        210,
        None,
        100,
        0,
        limits,
        [[paths[0], post, 7, 10, 20]],
    ]
    pair: list[Value] = [
        3,
        1,
        OPERATION,
        0,
        2,
        0,
        identity(finished),
        1,
        [1, post],
        [0],
        [1, pre],
        3,
        None,
    ]
    proof: list[Value] = [
        4,
        1,
        OPERATION,
        0,
        identity(plan),
        2,
        2,
        TARGET,
        identity(finished),
        [identity(pair)],
    ]
    recovery: list[Value] = [
        5,
        1,
        REPO,
        SPACE,
        OPERATION,
        1,
        identity(plan),
        3,
        0,
        identity(observed),
        SOURCE,
        SOURCE,
        limits,
        [],
        [],
        [identity(pair)],
        b"q" * 16,
    ]
    confirmation: list[Value] = [
        6,
        1,
        REPO,
        SPACE,
        OPERATION,
        0,
        identity(plan),
        b"n" * 16,
        0,
    ]
    request: list[Value] = [7, 1, REPO, SPACE, 0, OPERATION, identity(plan)]
    destination: list[Value] = [[b"destination"], [native(2, 1), native(2, 6)]]
    handoff: list[Value] = [8, 1, REPO, b"d" * 32, root, destination, b"h" * 16, 1, 2]
    return plan, action, observed, pair, proof, recovery, confirmation, request, handoff


def as_array(value: Value, size: int | None = None) -> list[Value]:
    require(isinstance(value, list), Code.INVALID_ENCODING, "private array required")
    assert isinstance(value, list)
    require(size is None or len(value) == size, Code.INVALID_ENCODING, "wrong arity")
    return value


def raw_bytes(value: Value, size: int) -> bytes:
    require(
        type(value) is bytes and len(value) == size, Code.INVALID_CONTENT, "byte length"
    )
    assert isinstance(value, bytes)
    return value


def unsigned(value: Value) -> int:
    require(
        type(value) is int and value >= 0, Code.INVALID_ENCODING, "unsigned required"
    )
    assert type(value) is int
    return value


def path(value: Value) -> tuple[bytes, ...]:
    result = []
    pieces = as_array(value)
    require(bool(pieces), Code.INVALID_CONTENT, "empty path")
    require(len(pieces) <= 64, Code.RESOURCE_LIMIT, "path count")
    for depth, piece in enumerate(pieces):
        require(
            isinstance(piece, bytes) and 0 < len(piece) <= 255,
            Code.INVALID_CONTENT,
            "component",
        )
        assert isinstance(piece, bytes)
        require(
            piece not in {b".", b"..", b".yeokcham", b".yeokcham-v2"}
            and (depth != 0 or piece != b".git")
            and b"/" not in piece
            and b"\0" not in piece,
            Code.INVALID_CONTENT,
            "reserved or traversing component",
        )
        result.append(piece)
    return tuple(result)


def admit_action(
    value: Value, op: bytes, generation: int, ordinal: int
) -> tuple[bytes, ...]:
    row = as_array(value, ARITIES[1])
    require(row[:2] == [1, 1], Code.UNSUPPORTED, "action version")
    require(
        row[2:5] == [op, generation, ordinal],
        Code.INVALID_CONTENT,
        "action owner or order",
    )
    require(row[11] in (0, 1, 2) and row[12] == 3, Code.UNSUPPORTED, "action or flush")
    for side in row[7:9]:
        if side is not None:
            n, _, oid = as_array(side, 3)
            kind = as_array(n, 8)
            require(kind[0] == 0 and kind[6] == 77, Code.UNSUPPORTED, "native identity")
            raw_bytes(kind[1], 16)
            raw_bytes(kind[2], 8)
            raw_bytes(kind[7], 20)
            raw_bytes(oid, 32)
    if row[11] == 1:
        require(
            all(part is not None for part in row[7:11]) and row[9] == row[10],
            Code.INVALID_CONTENT,
            "exchange requires exact pair and one slot",
        )
    return path(row[5])


def read_control(raw: bytes) -> list[Value]:
    row = as_array(codec.decode(raw, max_depth=24, max_bytes=8388608))
    require(len(row) >= 2, Code.INVALID_ENCODING, "missing version")
    tag, version = unsigned(row[0]), unsigned(row[1])
    require(tag < len(ARITIES) and version == 1, Code.UNSUPPORTED, "unknown control")
    try:
        plain = wire(row)
    except ValueError as error:
        raise ContentError(Code.INVALID_ENCODING, str(error)) from error
    require(plain == raw, Code.INVALID_ENCODING, "canonical subset required")
    return as_array(row, ARITIES[tag])


ScopeCode = Literal["IdentityMismatch", "Stale"]


class ScopeRefusal(Exception):
    def __init__(self, code: ScopeCode):
        self.code = code
        super().__init__(code)


def admit_plan(
    raw: bytes, repo: bytes, space: bytes, expected: list[Value]
) -> list[Value]:
    row = read_control(raw)
    require(row[0] == 0 and row[4] == 0, Code.UNSUPPORTED, "only restore select")
    if row[2:4] != [repo, space]:
        raise ScopeRefusal("IdentityMismatch")
    if row[8] != expected:
        raise ScopeRefusal("Stale")
    target = as_array(row[6], 2)
    if target[0] != space:
        raise ScopeRefusal("IdentityMismatch")
    require(
        row[13] == row[14] and row[18] == [],
        Code.INVALID_CONTENT,
        "safety or obstruction",
    )
    for i in (7, 11, 12, 13, 14):
        raw_bytes(row[i], 32)
    owner = raw_bytes(row[5], 16)
    affected = [path(item) for item in as_array(row[17])]
    require(
        affected == sorted(set(affected)),
        Code.INVALID_CONTENT,
        "duplicate or unordered paths",
    )
    paths = [
        admit_action(item, owner, 0, i) for i, item in enumerate(as_array(row[19]))
    ]
    require(
        paths == sorted(set(paths)),
        Code.INVALID_CONTENT,
        "duplicate or unordered actions",
    )
    require(
        all(a != b[: len(a)] for a, b in pairwise(paths)),
        Code.INVALID_CONTENT,
        "prefix overlap",
    )
    require(
        all(p in affected for p in paths), Code.INVALID_CONTENT, "action outside scope"
    )
    return row


def reject(call: Callable[[], object], code: Code | ScopeCode) -> None:
    try:
        call()
    except (ContentError, ScopeRefusal) as error:
        assert error.code == code, error
    else:
        raise AssertionError(f"expected {code}")


def main() -> None:
    records = vectors()
    for row, expected_digest in zip(records, EXPECTED_DIGESTS, strict=True):
        reference = wire(row)
        actual = codec.encode(row)
        assert actual == reference
        assert read_control(reference) == row
        assert identity(row, codec.encode) == identity(row)
        assert identity(row).hex() == expected_digest
        print(
            json.dumps(
                {"tag": row[0], "hex": reference.hex(), "digest": identity(row).hex()}
            )
        )
    plan, action, *_ = records
    expected = as_array(plan[8])
    assert admit_plan(wire(plan), REPO, SPACE, expected) == plan
    assert admit_action(action, OPERATION, 0, 0) == (b"raw-\xff",)
    for blob, code in [
        (wire(plan) + b"\0", Code.INVALID_ENCODING),
        (wire(plan)[:-1], Code.INVALID_ENCODING),
        (bytes.fromhex("981501"), Code.INVALID_ENCODING),
        (bytes.fromhex("a200000001"), Code.INVALID_ENCODING),
        (bytes.fromhex("9f00ff"), Code.INVALID_ENCODING),
        (wire([0, 2, *plan[2:]]), Code.UNSUPPORTED),
        (codec.encode([0, True, *plan[2:]]), Code.INVALID_ENCODING),
        (wire([0, 1, *plan[2:], None]), Code.INVALID_ENCODING),
        (bytes.fromhex("81") * 25 + b"\0", Code.RESOURCE_LIMIT),
    ]:
        reject(lambda blob=blob: read_control(blob), code)
    reject(
        lambda: admit_plan(wire(plan), b"f" * 32, SPACE, expected), "IdentityMismatch"
    )
    reject(
        lambda: admit_plan(wire(plan), REPO, b"f" * 16, expected), "IdentityMismatch"
    )
    reject(lambda: admit_plan(wire(plan), REPO, SPACE, [5, 3, 4]), "Stale")
    wrong = list(plan)
    wrong[17] = [[b"raw-\xff"], [b"raw-\xff"]]
    reject(lambda: admit_plan(wire(wrong), REPO, SPACE, expected), Code.INVALID_CONTENT)
    wrong[17] = [[b".."]]
    reject(lambda: admit_plan(wire(wrong), REPO, SPACE, expected), Code.INVALID_CONTENT)
    print(json.dumps({"controls": len(records), "negatives": 14}))


if __name__ == "__main__":
    main()
