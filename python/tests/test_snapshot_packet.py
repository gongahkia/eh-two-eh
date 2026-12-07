"""Check isolated receipt of the exact selected public object closure."""

from dataclasses import replace

import pytest
from test_public_projection import state
from yeokcham import codec, content
from yeokcham.errors import ContentError
from yeokcham.identities import StoredObjectId
from yeokcham.public_projection import Selection, project_public
from yeokcham.snapshot_packet import (
    freeze_snapshot,
    read_snapshot_basis,
    verify_compact_snapshot_packet,
    verify_snapshot_packet,
)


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


def test_compact_packet_reuses_only_objects_in_the_verified_basis():
    asset = (content.Mode.REGULAR, bytes(range(256)) * 500)
    basis, base_objects = state({b"asset": asset})
    target, result_objects = state(
        {b"asset": asset, b"guide": (content.Mode.REGULAR, b"a new guide")}
    )
    full = freeze_snapshot(target, result_objects.get)
    _, known = read_snapshot_basis(basis, base_objects.get)
    compact = replace(
        full, objects=tuple(item for item in full.objects if item[0] not in known)
    )
    assert len(compact.objects) < len(full.objects)
    assert (
        verify_compact_snapshot_packet(target, compact, known, base_objects.get) == full
    )

    # Even a correct local object cannot fill an omission outside the signed basis.
    with pytest.raises(ContentError, match="missing object"):
        verify_compact_snapshot_packet(
            target,
            replace(compact, objects=compact.objects[:-1]),
            known,
            result_objects.get,
        )
    with pytest.raises(ContentError, match="repeats a basis object"):
        verify_compact_snapshot_packet(target, full, known, base_objects.get)

    _, unrelated = state({b"hidden": (content.Mode.REGULAR, b"other files")})
    extra = next(item for item in unrelated.items() if item[0] not in result_objects)
    injected = replace(
        compact,
        objects=tuple(sorted((*compact.objects, extra), key=lambda item: item[0].raw)),
    )
    with pytest.raises(ContentError, match="outside the authorized closure"):
        verify_compact_snapshot_packet(target, injected, known, base_objects.get)

    base_chunk = next(
        identity
        for identity in known
        if codec.unpack(base_objects[identity]).kind == 13
    )
    bad_basis = base_objects | {base_chunk: base_objects[base_chunk][:-1]}
    with pytest.raises(ContentError, match="declared length"):
        verify_compact_snapshot_packet(target, compact, known, bad_basis.get)
