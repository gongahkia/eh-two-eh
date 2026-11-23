"""Prove that separate publication previews read exact retained local Saves."""

import pytest
from test_local_cli import REPO, SPACE, cmd, setup
from test_public_projection import state
from yeokcham import content
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader
from yeokcham.errors import ContentError
from yeokcham.identities import CaptureId
from yeokcham.public_projection import Selection
from yeokcham.publication_preview import preview_saved_publication


def test_exact_save_can_preview_incremental_and_independent_options(tmp_path):
    store, work, _ = setup(tmp_path)
    basis, objects = state(
        {
            b"feature": (content.Mode.REGULAR, b"baseline"),
            b"option": (content.Mode.REGULAR, b"original option"),
        }
    )
    (work / "feature").write_bytes(b"first revision")
    (work / "private").write_bytes(b"private work")
    first = cmd(store, "save", SPACE.hex(), "--key", "first")
    (work / "feature").write_bytes(b"second revision")
    (work / "option").write_bytes(b"alternative")
    second = cmd(store, "save", SPACE.hex(), "--key", "second")
    (work / "feature").write_bytes(b"live unsaved")
    (work / "option").unlink()
    selected = (Selection((b"feature",)),)

    with CopyOutRecoveryReader.open(store, REPO) as reader:
        capture = CaptureId(SPACE, first["save"])
        followup = CaptureId(SPACE, second["save"])
        one = preview_saved_publication(
            reader, capture, basis=basis, public=objects.get, selections=selected
        )
        assert one.repository == REPO and one.source.identity == capture
        assert one.source.snapshot.hex() == first["state"]
        assert one.projection.scope == ((b"feature",),)

        def admit(preview):
            objects.update(preview.projection.new_trees)
            objects.update(
                (identity, reader._metadata._files.read(identity))
                for identity in preview.projection.selected_objects
            )
            return content.Verifier(objects.get).snapshot(preview.projection.result)

        base_result = admit(one)
        assert base_result[(b"feature",)].data == b"first revision"
        assert (b"private",) not in base_result
        with pytest.raises(ContentError, match="no public effect"):
            preview_saved_publication(
                reader,
                capture,
                basis=one.projection.result,
                public=objects.get,
                selections=selected,
            )
        two = preview_saved_publication(
            reader,
            followup,
            basis=one.projection.result,
            public=objects.get,
            selections=selected,
        )
        alternative = preview_saved_publication(
            reader,
            followup,
            basis=one.projection.result,
            public=objects.get,
            selections=(Selection((b"option",)),),
        )
        assert two.source.identity == alternative.source.identity == followup
        assert (
            two.projection.basis
            == alternative.projection.basis
            == one.projection.result
        )
        continuation = admit(two)
        option = admit(alternative)
        assert continuation[(b"feature",)].data == b"second revision"
        assert continuation[(b"option",)].data == b"original option"
        assert option[(b"feature",)].data == b"first revision"
        assert option[(b"option",)].data == b"alternative"
        assert (b"private",) not in option and (b"private",) not in continuation
        assert reader.workspace(SPACE).cursor == followup

    assert (work / "feature").read_bytes() == b"live unsaved"
