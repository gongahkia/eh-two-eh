-- Scratch contract for fresh detached metadata only. No physical operation tables.
CREATE TABLE repository(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    id BLOB NOT NULL CHECK(length(id)=32),
    profile TEXT NOT NULL CHECK(profile='detached-v1')
) STRICT;
CREATE TABLE space(
    id BLOB PRIMARY KEY CHECK(length(id)=16),
    version INTEGER NOT NULL DEFAULT 0 CHECK(version>=0),
    cursor INTEGER CHECK(cursor BETWEEN 0 AND 9223372036854775806),
    next_seq INTEGER DEFAULT 0 CHECK(next_seq BETWEEN 0 AND 9223372036854775806),
    FOREIGN KEY(id,cursor) REFERENCES save(space,seq) DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE save_request(
    space BLOB NOT NULL REFERENCES space(id),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    digest BLOB NOT NULL CHECK(length(digest)=32),
    expected_version INTEGER NOT NULL CHECK(expected_version>=0),
    parent INTEGER CHECK(parent BETWEEN 0 AND 9223372036854775806),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32),
    changed INTEGER NOT NULL CHECK(changed IN (0,1)),
    result_seq INTEGER NOT NULL CHECK(result_seq BETWEEN 0 AND 9223372036854775806),
    result_version INTEGER NOT NULL CHECK(result_version>=0),
    PRIMARY KEY(space,key),
    FOREIGN KEY(space,parent) REFERENCES save(space,seq),
    FOREIGN KEY(space,result_seq) REFERENCES save(space,seq) DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE UNIQUE INDEX one_changed_request_per_save ON save_request(space,result_seq) WHERE changed=1;
CREATE TABLE save(
    space BLOB NOT NULL REFERENCES space(id),
    seq INTEGER NOT NULL CHECK(seq BETWEEN 0 AND 9223372036854775806),
    parent INTEGER CHECK(parent>=0 AND parent<seq),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32),
    key BLOB NOT NULL,
    PRIMARY KEY(space,seq),
    UNIQUE(space,key),
    UNIQUE(space,seq,snapshot),
    FOREIGN KEY(space,key) REFERENCES save_request(space,key),
    FOREIGN KEY(space,parent) REFERENCES save(space,seq)
) STRICT;
CREATE TABLE restore_draft(
    id BLOB PRIMARY KEY CHECK(length(id)=32),
    space BLOB NOT NULL REFERENCES space(id),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    expected_version INTEGER NOT NULL CHECK(expected_version>=0),
    source_seq INTEGER NOT NULL,
    expected_next INTEGER,
    source_state BLOB NOT NULL,
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL,
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 192),
    UNIQUE(space,key),
    FOREIGN KEY(space,source_seq,source_state) REFERENCES save(space,seq,snapshot),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot)
) STRICT;
CREATE TABLE draft_close(
    draft BLOB PRIMARY KEY REFERENCES restore_draft(id)
) STRICT;
CREATE TRIGGER space_initial BEFORE INSERT ON space
WHEN NEW.version!=0 OR NEW.cursor IS NOT NULL OR NEW.next_seq IS NOT 0
BEGIN SELECT RAISE(ABORT,'Space must start empty'); END;
CREATE TRIGGER space_advance BEFORE UPDATE ON space
WHEN NEW.id IS NOT OLD.id OR OLD.version=9223372036854775807
 OR NEW.version!=OLD.version+1 OR OLD.next_seq IS NULL
 OR NEW.cursor IS NOT OLD.next_seq
 OR NEW.next_seq IS NOT (CASE OLD.next_seq WHEN 9223372036854775806 THEN NULL ELSE OLD.next_seq+1 END)
 OR NOT EXISTS(SELECT 1 FROM save s JOIN save_request q USING(space,key)
      WHERE s.space=OLD.id AND s.seq=NEW.cursor AND s.parent IS OLD.cursor
      AND q.expected_version=OLD.version AND q.result_version=NEW.version AND q.changed=1)
BEGIN SELECT RAISE(ABORT,'cursor changes only with a new exact Save'); END;
CREATE TRIGGER request_preimage BEFORE INSERT ON save_request
WHEN NOT EXISTS(SELECT 1 FROM space w WHERE w.id=NEW.space
 AND w.version=NEW.expected_version AND w.cursor IS NEW.parent AND (
   (NEW.changed=1 AND w.version<9223372036854775807 AND NEW.result_version=w.version+1
    AND NEW.result_seq=w.next_seq AND NOT EXISTS(
        SELECT 1 FROM save s WHERE s.space=w.id AND s.seq=w.cursor AND s.snapshot=NEW.snapshot))
   OR (NEW.changed=0 AND NEW.result_version=w.version AND NEW.result_seq=w.cursor
    AND EXISTS(SELECT 1 FROM save s WHERE s.space=w.id AND s.seq=w.cursor AND s.snapshot=NEW.snapshot))
 ))
BEGIN SELECT RAISE(ABORT,'request requires exact current inputs'); END;
CREATE TRIGGER save_insert BEFORE INSERT ON save
WHEN NOT EXISTS(SELECT 1 FROM save_request q JOIN space w ON w.id=q.space
 WHERE q.space=NEW.space AND q.key=NEW.key AND q.changed=1
 AND q.parent IS NEW.parent AND q.result_seq=NEW.seq AND q.snapshot=NEW.snapshot
 AND w.cursor IS NEW.parent AND w.next_seq=NEW.seq AND q.expected_version=w.version)
BEGIN SELECT RAISE(ABORT,'Save requires exact request'); END;
CREATE TRIGGER save_advance AFTER INSERT ON save
BEGIN UPDATE space SET version=version+1,cursor=NEW.seq,next_seq=CASE NEW.seq
  WHEN 9223372036854775806 THEN NULL ELSE NEW.seq+1 END WHERE id=NEW.space; END;
CREATE TRIGGER draft_current BEFORE INSERT ON restore_draft
WHEN NOT EXISTS(SELECT 1 FROM space w WHERE w.id=NEW.space AND w.version=NEW.expected_version
 AND w.cursor=NEW.source_seq AND w.next_seq IS NEW.expected_next)
BEGIN SELECT RAISE(ABORT,'draft needs exact Space preimage'); END;
CREATE TRIGGER repository_no_update BEFORE UPDATE ON repository BEGIN SELECT RAISE(ABORT,'immutable repository'); END;
CREATE TRIGGER repository_no_delete BEFORE DELETE ON repository BEGIN SELECT RAISE(ABORT,'retained repository'); END;
CREATE TRIGGER space_no_delete BEFORE DELETE ON space BEGIN SELECT RAISE(ABORT,'retained Space'); END;
CREATE TRIGGER request_no_update BEFORE UPDATE ON save_request BEGIN SELECT RAISE(ABORT,'immutable request'); END;
CREATE TRIGGER request_no_delete BEFORE DELETE ON save_request BEGIN SELECT RAISE(ABORT,'retained request'); END;
CREATE TRIGGER save_no_update BEFORE UPDATE ON save BEGIN SELECT RAISE(ABORT,'immutable Save'); END;
CREATE TRIGGER save_no_delete BEFORE DELETE ON save BEGIN SELECT RAISE(ABORT,'retained Save'); END;
CREATE TRIGGER draft_no_update BEFORE UPDATE ON restore_draft BEGIN SELECT RAISE(ABORT,'immutable draft'); END;
CREATE TRIGGER draft_no_delete BEFORE DELETE ON restore_draft BEGIN SELECT RAISE(ABORT,'retained draft'); END;
CREATE TRIGGER close_no_update BEFORE UPDATE ON draft_close BEGIN SELECT RAISE(ABORT,'immutable disposition'); END;
CREATE TRIGGER close_no_delete BEFORE DELETE ON draft_close BEGIN SELECT RAISE(ABORT,'retained disposition'); END;
