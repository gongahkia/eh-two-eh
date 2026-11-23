"""Check isolated receipt of the exact selected public object closure."""

from dataclasses import replace

import pytest
from test_public_projection import state
from yeokcham import content
from yeokcham.errors import ContentError
from yeokcham.identities import StoredObjectId
from yeokcham.public_projection import Selection, project_public
from yeokcham.snapshot_packet import freeze_snapshot, verify_snapshot_packet


def test_offline_public_packet_is_complete_exact_and_private_leaf_free():
    basis, public = state({b"retained": (content.Mode.REGULAR, b"base\r\n")})
    source, private = state(
        {
            b"published": (content.Mode.EXECUTABLE, b"approved\r\n"),
            b"hidden": (content.Mode.REGULAR, b"private later bytes"),
        }
    )
    preview = project_public(
        basis=basis,
        public=public.get,
        source=source,
        private=private.get,
        selections=(Selection((b"published",)),),
    )
    available = (
        dict(preview.new_trees)
        | public
        | {key: private[key] for key in preview.selected_objects}
    )
    packet = freeze_snapshot(preview.result, available.get)
    received = verify_snapshot_packet(preview.result, packet)
    assert received == packet
    tree = content.Verifier(dict(received.objects).get).snapshot(received.state)
    assert set(tree) == {(b"retained",), (b"published",)}
    assert tree[(b"published",)].data == b"approved\r\n"
    assert tree[(b"published",)].mode is content.Mode.EXECUTABLE

    hidden = (
        content.Verifier(private.get).snapshot_structure(source)[(b"hidden",)].content
    )
    extra = StoredObjectId(hidden.raw)
    injected = tuple(
        sorted((*packet.objects, (extra, private[extra])), key=lambda v: v[0].raw)
    )
    corrupt_id, corrupt_bytes = packet.objects[0]
    situations = (
        (basis, packet, "exact selection"),
        (preview.result, replace(packet, objects=packet.objects[1:]), "missing object"),
        (
            preview.result,
            replace(packet, objects=injected),
            "outside the authorized closure",
        ),
        (
            preview.result,
            replace(packet, objects=(packet.objects[0], *packet.objects)),
            "duplicate",
        ),
        (
            preview.result,
            replace(
                packet, objects=((corrupt_id, corrupt_bytes[:-1]), *packet.objects[1:])
            ),
            "declared length",
        ),
    )
    for target, wrong, detail in situations:
        with pytest.raises(ContentError, match=detail):
            verify_snapshot_packet(target, wrong)
