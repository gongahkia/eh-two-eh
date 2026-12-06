"""Opt-in terminal progress for exact reference receipt and checkout."""

import argparse
import sys
from time import monotonic


def progress_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--progress", action="store_true", help="show transfer progress on stderr"
    )


class TransferProgress:
    def __init__(self, *, online: bool):
        self._online = online
        self._received = 0
        self._reused = 0
        self._next_update = 0.0

    def phase(self, message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    def object_verified(self, reused: bool) -> None:
        self._reused += int(reused)
        self._received += int(not reused)
        if monotonic() >= self._next_update:
            self.objects()

    def objects(self) -> None:
        source = "downloaded" if self._online else "read from the invitation"
        self.phase(
            f"Verified objects: {self._received:,} {source}, {self._reused:,} reused."
        )
        self._next_update = monotonic() + 1.0
