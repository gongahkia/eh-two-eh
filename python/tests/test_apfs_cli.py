"""Exercise the local workflow on qualified Btrfs or an enrolled APFS image."""

import json
import os
import signal
import subprocess
import sys

import pytest
from test_contextual_cli import invoke, project, result
from yeokcham import codec
from yeokcham.attachment_control import AttachmentBinding, NativeKey
from yeokcham.errors import ContentError
from yeokcham.observation import MEDIUM_LIMITS
from yeokcham.restore_staged_plan import decode_observation, limit_fields

_KILL_AFTER_MOVE = """
import os
import signal
import sys

from yeokcham.cli import main
from yeokcham.detached_store import DetachedStore

def event(_store, name):
    if name == 'restore-action-renamed':
        os.kill(os.getpid(), signal.SIGKILL)

DetachedStore._event = event
raise SystemExit(main(sys.argv[1:]))
"""


def test_compact_observation_respects_the_volume_key_format():
    anchor = NativeKey(b"b" * 16, b"m" * 8, 1, 2, 2, b"a" * 16, 1)
    parent = NativeKey(*anchor.scope, 2, b"p" * 16, 1)
    binding = AttachmentBinding((b"parent",), (anchor, parent))
    handle = b"f" * 16
    image = [[0, handle], 0, b"c" * 32]
    row = [[b"file"], image, 5, 6, 7]
    value = [
        2,
        2,
        b"r" * 32,
        b"w" * 16,
        binding.value(),
        None,
        None,
        None,
        0,
        0,
        limit_fields(MEDIUM_LIMITS),
        [row],
    ]
    assert decode_observation(codec.encode(value), compact=True)[11] == [
        [
            [b"file"],
            [NativeKey(*anchor.scope, 0, handle, 1).value(), 0, b"c" * 32],
            5,
            6,
            7,
        ]
    ]
    image[0] = [0, b"f" * 20]
    with pytest.raises(ContentError, match="attachment byte field width"):
        decode_observation(codec.encode(value), compact=True)


def test_private_saves_and_interrupted_restore(tmp_path):
    work, nested, state = project(tmp_path)
    story = work / "story"
    upper, lower = work / "Topic.txt", work / "topic.txt"
    accent = work / "caf\u00e9.txt"
    binary = nested / "program"
    original = b"#!/bin/sh\n# exact binary\0\xff"
    upper.write_bytes(b"Uppercase name\n")
    lower.write_bytes(b"Lowercase name\n")
    accent.write_bytes(b"NFC name\n")
    binary.write_bytes(original)
    binary.chmod(0o700)

    assert result(work, state, "doctor")["status"] == "RuntimeReady"
    initial = result(work, state, "init")
    assert result(nested, state, "status")["working_state"] == "clean"
    story.write_bytes(b"second\n")
    binary.unlink()
    upper.write_bytes(b"Updated uppercase file\n")
    assert result(nested, state, "save")["save"] == 1
    changes = result(nested, state, "diff", "0", "1")["changes"]
    assert {row["path"] for row in changes} == {"Topic.txt", "nested/program", "story"}

    note = work / "private-note"
    note.write_bytes(b"Keep this private edit\n")
    key = "apfs-recovery"
    preview = result(nested, state, "restore", "0", "--key", key)
    assert preview["target_state"] == initial["state"]
    confirm = ("restore", "--key", key, "--confirm", preview["confirm"])
    interrupted = subprocess.run(
        [sys.executable, "-B", "-c", _KILL_AFTER_MOVE, *confirm],
        cwd=nested,
        env={**os.environ, "XDG_STATE_HOME": str(state)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert interrupted.returncode == -signal.SIGKILL, interrupted.stderr
    assert b"second\n" == story.read_bytes()

    receipt = result(work, state, *confirm)
    assert receipt["status"] == "Done"
    assert result(nested, state, *confirm) == receipt
    assert result(work, state, "status")["working_state"] == "clean"
    assert story.read_bytes() == b"first\n"
    assert upper.read_bytes() == b"Uppercase name\n"
    assert lower.read_bytes() == b"Lowercase name\n"
    assert accent.read_bytes() == b"NFC name\n"
    assert binary.read_bytes() == original and binary.stat().st_mode & 0o100
    assert not note.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="requires APFS filename semantics")
def test_apfs_refuses_unicode_alias(tmp_path):
    work, _, state = project(tmp_path)
    original = work / "caf\u00e9.txt"
    decomposed = work / "cafe\u0301.txt"
    decomposed.write_bytes(b"Preserve the original spelling\n")
    assert original.samefile(decomposed)
    refused = invoke(work, state, "init", code=1)
    assert b"NFC UTF-8 names" in refused.stderr
    assert decomposed.read_bytes() == b"Preserve the original spelling\n"

    decomposed.unlink()
    original.write_bytes(b"Allowed NFC spelling\n")
    result(work, state, "init")
    alias = invoke(work, state, "restore", "0", "--path", decomposed.name, code=1)
    assert alias.stderr
    assert original.read_bytes() == b"Allowed NFC spelling\n"


def test_recreated_workspace_refuses_a_copied_marker(tmp_path):
    work, _, state = project(tmp_path)
    initial = result(work, state, "init")
    moved = work.with_name("original")
    work.rename(moved)
    work.mkdir()
    metadata = work / ".yeokcham-v2"
    metadata.mkdir(mode=0o700)
    marker = (moved / metadata.name / "attachment.cbor").read_bytes()
    copy = metadata / "attachment.cbor"
    copy.write_bytes(marker)
    copy.chmod(0o400)
    refused = invoke(work, state, "save", "--json", code=1)
    assert json.loads(refused.stderr)["code"] == "RecoveryRequired"
    assert (moved / "story").read_bytes() == b"first\n"
    work.rename(work.with_name("substitute"))
    moved.rename(work)
    status = result(work, state, "status")
    assert status["cursor"]["state"] == initial["state"]
    assert status["working_state"] == "clean"
