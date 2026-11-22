import os

import pytest
import test_attached_observation as fixtures
from test_detached_store import objects
from yeokcham import codec, content, observation
from yeokcham.attached_observation import observe_attached
from yeokcham.errors import Code, ContentError
from yeokcham.identities import SnapshotId

attachment = fixtures.attachment


def test_survey_binds_regular_directory_and_symlink_native_keys(attachment):
    work, evidence = attachment
    (work / "folder").mkdir()
    (work / "folder" / "file").write_bytes(b"actual original")
    (work / "link").symlink_to("folder/file")
    with observe_attached(
        evidence.claim, evidence.seal, include_native_keys=True
    ) as result:
        assert isinstance(result, observation.ObservedDirectory)
        assert result.evidence.root_key == evidence.seal.root
        keys = {entry.path: entry.key for entry in result.evidence.entries}
    assert keys[b"folder",].kind == 2
    assert keys[b"folder", b"file"].kind == 0
    assert keys[b"link",].kind == 1
    original = keys[b"folder", b"file"]
    (work / "folder" / "file").rename(work / "saved-original")
    replacement = work / "folder" / "file"
    replacement.write_bytes(b"actual original")
    with observe_attached(
        evidence.claim, evidence.seal, include_native_keys=True
    ) as result:
        assert isinstance(result, observation.ObservedDirectory)
        keys = {entry.path: entry.key for entry in result.evidence.entries}
    assert keys[b"folder", b"file"] != original
    assert os.stat(work / "saved-original").st_ino != os.stat(replacement).st_ino


def test_snapshot_source_budget_counts_each_expanded_file():
    payload = {}
    file_id = content.write_content([b"content"], payload.__setitem__)
    tree = content.encode_tree(
        [content.File(name, content.Mode.REGULAR, file_id) for name in (b"a", b"b")]
    )
    root = codec.object_id(tree)
    payload[root] = tree
    snapshot = content.encode_snapshot(content.TreeId(root.raw))
    raw = codec.object_id(snapshot)
    payload[raw] = snapshot
    verifier = content.Verifier(payload.get)
    with pytest.raises(ContentError) as refusal:
        verifier.snapshot(SnapshotId(raw.raw), max_source_bytes=13, max_file_bytes=0)
    assert refusal.value.code is Code.RESOURCE_LIMIT
    assert len(verifier.snapshot(SnapshotId(raw.raw), max_source_bytes=14)) == 2


def test_snapshot_rejects_oversized_manifest_before_reading_chunks():
    snapshot, payload = objects(b"z" * 78000)
    reads = []

    def read(identity):
        raw = payload[identity]
        reads.append(codec.unpack(raw, identity).kind)
        return raw

    with pytest.raises(ContentError) as refusal:
        content.Verifier(read).snapshot(snapshot, max_source_bytes=77999)
    assert refusal.value.code is Code.RESOURCE_LIMIT
    assert reads == [3, 2, 14]
