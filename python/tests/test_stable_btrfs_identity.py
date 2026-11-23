"""Check rebind identity evidence on the admission profile's Btrfs filesystem."""

import os

from yeokcham import _attachment_linux as native
from yeokcham import observation


def test_file_and_parent_evidence_follow_objects_and_distinguish_substitution(tmp_path):
    directory = tmp_path / "parent"
    directory.mkdir()
    member = directory / "marker"
    member.write_bytes(b"same marker bytes")
    with (
        observation._fd(os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)) as parent,
        observation._fd(os.open(member, os.O_RDONLY | os.O_NOFOLLOW)) as old,
    ):
        parent_identity = native.stable_btrfs_identity(parent)
        member_identity = native.stable_btrfs_identity(old)
        assert (parent_identity.kind, member_identity.kind) == (2, 0)
        assert parent_identity.filesystem_uuid == member_identity.filesystem_uuid
        assert parent_identity.subvolume_uuid == member_identity.subvolume_uuid
        original = member.with_name("moved")
        member.rename(original)
        member.write_bytes(b"same marker bytes")
        with observation._fd(os.open(member, os.O_RDONLY | os.O_NOFOLLOW)) as replaced:
            assert native.stable_btrfs_identity(replaced) != member_identity
        with observation._fd(os.open(original, os.O_RDONLY | os.O_NOFOLLOW)) as moved:
            assert native.stable_btrfs_identity(moved) == member_identity
        assert native.stable_btrfs_identity(parent) == parent_identity
