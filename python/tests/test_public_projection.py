"""Prove the public closure contains only approved exact private contributions."""

import pytest
from yeokcham import codec, content
from yeokcham.errors import ContentError
from yeokcham.identities import SnapshotId, StoredObjectId, TreeId
from yeokcham.public_projection import Selection, project_public


def state(entries):
    objects = {}

    def put(raw):
        identity = codec.object_id(raw)
        objects[identity] = raw
        return identity

    def write(items):
        tree = []
        for name, value in items.items():
            if isinstance(value, dict):
                tree.append(content.Directory(name, write(value)))
            else:
                mode, data = value
                identity = content.write_content(
                    (data,), objects.__setitem__, expected_size=len(data)
                )
                tree.append(content.File(name, mode, identity))
        return TreeId(put(content.encode_tree(tree)).raw)

    root = write(entries)
    return SnapshotId(put(content.encode_snapshot(root)).raw), objects


def test_projection_derives_scoped_tree_without_loading_or_exporting_unselected_blobs():
    basis, public = state(
        {
            b"keep": (content.Mode.REGULAR, b"public baseline"),
            b"remove": (content.Mode.REGULAR, b"public deletion"),
        }
    )
    chunked = bytes(range(251)) * 1024
    source, private = state(
        {
            b"keep": (content.Mode.REGULAR, b"private change"),
            b"unselected": (content.Mode.REGULAR, b"private secret"),
            b"new": {
                b"raw-\xff": (content.Mode.EXECUTABLE, chunked),
                b"adjacent": (content.Mode.REGULAR, b"another private secret"),
            },
        }
    )
    private_tree = content.Verifier(private.get).snapshot_structure(source)
    rejected = {
        StoredObjectId(private_tree[path].content.raw)
        for path in ((b"keep",), (b"unselected",), (b"new", b"adjacent"))
    }

    def source_resolve(identity):
        assert identity not in rejected
        return private.get(identity)

    selected = (Selection((b"new", b"raw-\xff")), Selection((b"remove",), delete=True))
    preview = project_public(
        basis=basis,
        public=public.get,
        source=source,
        private=source_resolve,
        selections=selected,
    )
    assert preview.scope == ((b"new",), (b"remove",))
    assert not rejected.intersection(preview.selected_objects)
    allowed = (
        dict(preview.new_trees)
        | public
        | {identity: private[identity] for identity in preview.selected_objects}
    )
    output = content.Verifier(allowed.get).snapshot(
        preview.result, max_file_bytes=len(chunked)
    )
    assert set(output) == {(b"keep",), (b"new",), (b"new", b"raw-\xff")}
    assert output[(b"keep",)].data == b"public baseline"
    assert output[(b"new", b"raw-\xff")].data == chunked
    assert output[(b"new", b"raw-\xff")].mode is content.Mode.EXECUTABLE
    assert (
        project_public(
            basis=basis,
            public=public.get,
            source=source,
            private=source_resolve,
            selections=tuple(reversed(selected)),
        )
        == preview
    )


@pytest.mark.parametrize(
    "choices,problem",
    (
        ((Selection((b"file", b"child")),), "obstructs"),
        ((Selection((b"file",)), Selection((b"file", b"child"))), "overlapping"),
        ((Selection((b"file",), delete=True),), "explicit deletion"),
        ((Selection((b"unseen",)),), "selected source path absent"),
    ),
)
def test_projection_requires_exact_explicit_scope(choices, problem):
    basis, public = state({b"file": (content.Mode.SYMLINK, b"elsewhere")})
    source, private = state({b"file": {b"child": (content.Mode.REGULAR, b"selected")}})
    with pytest.raises(ContentError, match=problem):
        project_public(
            basis=basis,
            public=public.get,
            source=source,
            private=private.get,
            selections=choices,
        )


def test_projection_requires_selected_contents_and_exact_basis():
    basis, public = state({b"keep": (content.Mode.REGULAR, b"basis")})
    source, private = state({b"selected": (content.Mode.SYMLINK, b"raw\xff/symlink")})
    entry = content.Verifier(private.get).snapshot_structure(source)[(b"selected",)]
    del private[StoredObjectId(entry.content.raw)]
    with pytest.raises(ContentError, match="missing object"):
        project_public(
            basis=basis,
            public=public.get,
            source=source,
            private=private.get,
            selections=(Selection((b"selected",)),),
        )
