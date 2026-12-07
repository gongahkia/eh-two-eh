import os

import pytest
from yeokcham._native_rename import rename_exchange, rename_noreplace
from yeokcham.observation import _fd


def test_noreplace_preserves_both_entries_on_collision(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"prepared")
    target.write_bytes(b"already present")
    with _fd(os.open(tmp_path, os.O_DIRECTORY)) as directory:
        with pytest.raises(FileExistsError):
            rename_noreplace(directory, b"source", directory, b"target")
        assert source.read_bytes() == b"prepared"
        assert target.read_bytes() == b"already present"
        target.unlink()
        rename_noreplace(directory, b"source", directory, b"target")
    assert not source.exists()
    assert target.read_bytes() == b"prepared"


def test_exchange_swaps_entries_between_open_directories(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "entry").write_bytes(b"previous")
    (right / "entry").write_bytes(b"restored")
    with (
        _fd(os.open(left, os.O_DIRECTORY)) as source,
        _fd(os.open(right, os.O_DIRECTORY)) as target,
    ):
        rename_exchange(source, b"entry", target, b"entry")
    assert (left / "entry").read_bytes() == b"restored"
    assert (right / "entry").read_bytes() == b"previous"
