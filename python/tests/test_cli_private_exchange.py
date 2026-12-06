"""Transfer separately saved work without moving either attached checkout."""

import json
import shutil

from test_cli_backup import signer
from test_contextual_cli import invoke, project, result


def receive_args(transfer, key, manifest, sender):
    return (
        "private",
        "receive",
        str(transfer),
        "--recovery-key",
        str(key),
        "--manifest",
        manifest,
        "--receipt-key",
        sender,
    )


def test_offline_divergence(tmp_path):
    for name in ("left", "right"):
        (tmp_path / name).mkdir(mode=0o700)
    left, _, left_state = project(tmp_path / "left")
    right, _, right_state = project(tmp_path / "right")
    for work, state in ((left, left_state), (right, right_state)):
        result(work, state, "init")
    left_id = result(left, left_state, "private", "id")["recipient"]
    right_id = result(right, right_state, "private", "id")["recipient"]
    assert left_id != right_id

    (left / "story").write_bytes(b"left offline work\n")
    left_saved = result(left, left_state, "save")["reference"]
    (left / "later").write_bytes(b"unselected later Save only\n")
    result(left, left_state, "save")
    (right / "story").write_bytes(b"right offline work\n")
    right_saved = result(right, right_state, "save")["reference"]
    (left / "story").write_bytes(b"left still editing\n")
    (right / "story").write_bytes(b"right still editing\n")
    left_history = result(left, left_state, "history")
    right_history = result(right, right_state, "history")
    right_spaces = result(right, right_state, "space-list")

    key_dir = tmp_path / "offline"
    key_dir.mkdir(mode=0o700)
    outgoing = {}
    for name, work, state, reference, recipient in (
        ("left", left, left_state, left_saved, right_id),
        ("right", right, right_state, right_saved, left_id),
    ):
        transfer = tmp_path / name / "transfer"
        key = key_dir / name
        with signer(tmp_path / name) as (socket, sender):
            export = (
                "private",
                "export",
                reference,
                str(transfer),
                "--recipient",
                recipient,
                "--recovery-key",
                str(key),
                "--receipt-key",
                sender,
                "--signer-socket",
                str(socket),
            )
            sent = result(work, state, *export)
            assert result(work, state, *export) == sent
        assert sent["origin"] == reference and sent["recipient"] == recipient
        assert key.stat().st_mode & 0o777 == 0o600
        assert not (transfer / key.name).exists()
        assert all(
            b"offline work" not in entry.read_bytes()
            for entry in transfer.rglob("*")
            if entry.is_file()
        )
        outgoing[name] = transfer, key, sent["manifest"], sender

    transfer, key, manifest, sender = outgoing["left"]
    received_args = receive_args(transfer, key, manifest, sender)
    bad_key = key_dir / "wrong"
    raw = key.read_bytes()
    bad_key.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    bad_key.chmod(0o600)
    damaged = tmp_path / "damaged"
    shutil.copytree(transfer, damaged)
    object_file = next(
        entry for entry in (damaged / "blobs").iterdir() if entry.name != manifest
    )
    data = object_file.read_bytes()
    object_file.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    for commands in (
        receive_args(transfer, key, manifest, outgoing["right"][-1]),
        receive_args(transfer, key, "0" * 64, sender),
        receive_args(transfer, bad_key, manifest, sender),
        receive_args(damaged, key, manifest, sender),
    ):
        refused = invoke(right, right_state, *commands, "--json", code=1)
        assert json.loads(refused.stderr)["code"] == "IntegrityFailure"
    wrong_recipient = invoke(left, left_state, *received_args, "--json", code=1)
    assert json.loads(wrong_recipient.stderr)["code"] == "IntegrityFailure"
    assert result(right, right_state, "space-list") == right_spaces

    arrived_left = result(right, right_state, *received_args)
    assert result(right, right_state, *received_args) == arrived_left
    arrived_right = result(left, left_state, *receive_args(*outgoing["right"]))
    assert result(left, left_state, "history") == left_history
    assert result(right, right_state, "history") == right_history
    assert (left / "story").read_bytes() == b"left still editing\n"
    assert (right / "story").read_bytes() == b"right still editing\n"

    for name, work, state, arrived, original in (
        ("left", right, right_state, arrived_left, left_saved),
        ("right", left, left_state, arrived_right, right_saved),
    ):
        media, custody, _, key = outgoing[name]
        shutil.rmtree(media)
        custody.unlink()
        local = arrived["reference"]
        assert arrived["origin"] == original
        assert arrived["origin_parent"] == 0
        assert arrived["reference"].split(":")[-1] == original.split(":")[-1]
        proof = result(work, state, "private", "origin", local)
        assert proof["origin"] == original
        assert proof["receipt_key"] == key
        assert proof["signed_origin_verified"] is True
        detached = result(work, state, "history", "--space", local.split(":")[2])
        assert detached["reference"] == local and len(detached["saves"]) == 1
        view = work.with_name(f"from-{name}")
        result(work, state, "attach", str(view), "--from", local)
        assert (view / "story").read_bytes() == f"{name} offline work\n".encode()
        assert not (view / "later").exists()
        (view / "story").write_bytes(b"continued on receiving device\n")
        continuation = result(view, state, "save")
        assert continuation["base"] == local and continuation["save"] == 1
