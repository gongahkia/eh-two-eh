"""Audit retained Save closure without consulting or changing the live tree."""

import pytest
from test_local_cli import SPACE, cmd, setup


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_history_verification_rechecks_older_closure_even_when_cursor_is_healthy(
    tmp_path, damage
):
    store, work, _ = setup(tmp_path)
    file = work / "file"
    file.write_bytes(b"old bytes")
    first = cmd(store, "save", SPACE.hex(), "--key", "older")
    file.write_bytes(b"new bytes")
    second = cmd(store, "save", SPACE.hex(), "--key", "newer")
    file.write_bytes(b"unsaved bytes")
    args = ("history-verify", SPACE.hex(), "--limit", "1")
    page = cmd(store, *args)
    assert page["verified"] == [{"save": first["save"], "state": first["state"]}]
    assert page["next_after"] == first["save"]
    rest = (*args, "--after", str(page["next_after"]))
    current = cmd(store, *rest)
    assert current["version"] == page["version"]
    assert current["verified"] == [{"save": second["save"], "state": second["state"]}]
    assert current["next_after"] is None

    before = cmd(store, "status", SPACE.hex())
    path = store / "objects" / first["state"]
    path.unlink()
    if damage == "corrupt":
        path.write_bytes(b"not an object")
        path.chmod(0o600)
    cmd(store, *args, fail="missing object" if damage == "missing" else "bad header")
    assert cmd(store, *rest) == current
    assert cmd(store, "status", SPACE.hex()) == before
    assert file.read_bytes() == b"unsaved bytes"
