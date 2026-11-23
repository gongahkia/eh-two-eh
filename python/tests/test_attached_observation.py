from contextlib import contextmanager

import pytest
from yeokcham import content, observation
from yeokcham.attached_observation import observe_attached
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_reader import AttachmentReader
from yeokcham.attachment_writer import AttachmentWriter
from yeokcham.identities import RepositoryId, WorkspaceId

REPO = RepositoryId(b"r" * 32)
SPACE = WorkspaceId(b"w" * 16)


@pytest.fixture
def attachment(tmp_path):
    store, parent, stage = (tmp_path / name for name in ("store", "parent", "stage"))
    parent.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with AttachmentWriter.initialize(store, REPO) as writer:
        writer.register_workspace(SPACE)
        writer.attach(
            SPACE,
            parent=parent,
            staging=stage,
            leaf=b"work",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
    with AttachmentReader.open(store, REPO) as reader:
        evidence = reader.inspect_claim(SPACE)
    return parent / "work", evidence


def test_observes_attached_work_but_excludes_only_the_verified_marker(attachment):
    work, evidence = attachment
    (work / "report").write_bytes(b"unsaved work")
    (work / "report").chmod(0o700)
    (work / "shortcut").symlink_to("report")
    with observe_attached(evidence.claim, evidence.seal) as result:
        assert isinstance(result, observation.ObservedDirectory)
        entries = content.Verifier(result.resolve).snapshot(result.snapshot)
        assert set(entries) == {(b"report",), (b"shortcut",)}
        assert entries[b"report",].data == b"unsaved work"
        assert entries[b"report",].mode is content.Mode.EXECUTABLE
        assert entries[b"shortcut",].data == b"report"
        assert entries[b"shortcut",].mode is content.Mode.SYMLINK
    with observation.observe_directory(bytes(work)) as result:
        assert isinstance(result, observation.ObservationRefused)
        assert result.code == "Scope"


def test_additional_metadata_is_refused(attachment):
    work, evidence = attachment
    (work / ".yeokcham").mkdir()
    with observe_attached(evidence.claim, evidence.seal) as result:
        assert isinstance(result, observation.ObservationRefused)
        assert result.code == "Scope"


def test_verified_marker_does_not_consume_the_user_tree_budget(attachment):
    work, evidence = attachment
    (work / "f").write_bytes(b"data")
    limits = observation.ObservationLimits(entries=1, path_bytes=1)
    with observe_attached(evidence.claim, evidence.seal, limits=limits) as result:
        assert isinstance(result, observation.ObservedDirectory)
        assert [entry.path for entry in result.evidence.entries] == [(b"f",)]


def test_marker_replacement_during_observation_refuses_before_returning_bytes(
    attachment, monkeypatch
):
    work, evidence = attachment
    marker = work / ".yeokcham-v2" / "attachment.cbor"
    previous = marker.with_name("replacement")
    recheck = observation._Scan.recheck

    def replace_marker(self, fd):
        marker.rename(previous)
        marker.write_bytes(previous.read_bytes())
        marker.chmod(0o400)
        recheck(self, fd)

    monkeypatch.setattr(observation._Scan, "recheck", replace_marker)
    with observe_attached(evidence.claim, evidence.seal) as result:
        assert isinstance(result, observation.ObservationRefused)
    assert previous.is_file() and marker.read_bytes() == previous.read_bytes()


def test_unavailable_staging_parent_refuses_attached_observation(
    attachment, monkeypatch
):
    _, evidence = attachment
    from yeokcham import _attachment_linux

    anchor = _attachment_linux._anchor

    @contextmanager
    def missing_stage(binding, boot, protected):
        if binding == evidence.claim.staging:
            raise FileNotFoundError("fixture staging parent unavailable")
        with anchor(binding, boot, protected) as fd:
            yield fd

    monkeypatch.setattr(_attachment_linux, "_anchor", missing_stage)
    with observe_attached(evidence.claim, evidence.seal) as result:
        assert isinstance(result, observation.ObservationRefused)
