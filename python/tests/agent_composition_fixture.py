"""Recorded edits and their oracle for the three-tool selection comparison."""

from dataclasses import dataclass

import pytest


@dataclass(frozen=True)
class Composition:
    base: bytes
    left: bytes
    right: bytes
    conflicting: bytes
    merged: bytes


def _edits(base, left, right, alternate):
    first = base.replace(*left)
    return Composition(
        base,
        first,
        base.replace(*right),
        base.replace(left[0], alternate),
        first.replace(*right),
    )


WORKLOADS = (
    pytest.param(
        _edits(
            b"left=0\n# 1\n# 2\n# 3\n# 4\n# 5\n# 6\n# 7\nright=0\n",
            (b"left=0", b"left=1"),
            (b"right=0", b"right=2"),
            b"left=3",
        ),
        id="configuration",
    ),
    pytest.param(
        _edits(
            b"""import argparse


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--quiet", action="store_true")
    return parser.parse_args()


def main():
    settings = parse_args()
    if not settings.quiet:
        print(f"limit: {settings.limit}")
""",
            (b"default=10", b"default=20"),
            (b'print(f"limit:', b'print(f"result limit:'),
            b"default=40",
        ),
        id="python-cli",
    ),
)
