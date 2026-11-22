-- Restricted reference DDL, never applied to an existing store.
PRAGMA foreign_keys=ON;
CREATE TABLE workspace(
    space BLOB PRIMARY KEY CHECK(length(space)=16),
    version INTEGER NOT NULL CHECK(version>=0),
    cursor INTEGER CHECK(cursor>=0),
    next_seq INTEGER CHECK(next_seq>=0 AND next_seq<9223372036854775807),
    FOREIGN KEY(space,cursor) REFERENCES capture(space,sequence) DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE capture(
    space BLOB NOT NULL REFERENCES workspace(space),
    sequence INTEGER NOT NULL CHECK(sequence>=0 AND sequence<9223372036854775807),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32),
    parent INTEGER CHECK(parent>=0 AND parent<sequence),
    PRIMARY KEY(space,sequence),
    FOREIGN KEY(space,parent) REFERENCES capture(space,sequence)
) STRICT;
CREATE TABLE plan(
    id BLOB PRIMARY KEY CHECK(length(id)=32),
    repo BLOB NOT NULL CHECK(length(repo)=32),
    space BLOB NOT NULL REFERENCES workspace(space),
    operation BLOB NOT NULL UNIQUE CHECK(length(operation)=16),
    expected_version INTEGER NOT NULL CHECK(expected_version>=0),
    expected_cursor INTEGER NOT NULL CHECK(expected_cursor>=0),
    target_sequence INTEGER NOT NULL CHECK(target_sequence>=0),
    target_state BLOB NOT NULL CHECK(length(target_state)=32),
    action_count INTEGER NOT NULL CHECK(action_count BETWEEN 0 AND 8192),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    UNIQUE(id,space,operation),
    FOREIGN KEY(space,target_sequence) REFERENCES capture(space,sequence)
) STRICT;
CREATE TABLE operation(
    id BLOB PRIMARY KEY CHECK(length(id)=16),
    space BLOB NOT NULL REFERENCES workspace(space),
    plan BLOB NOT NULL UNIQUE CHECK(length(plan)=32),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    args BLOB NOT NULL CHECK(length(args)=32),
    phase INTEGER NOT NULL CHECK(phase BETWEEN 0 AND 7),
    serial INTEGER NOT NULL CHECK(serial>=0),
    generation INTEGER NOT NULL CHECK(generation>=0),
    origin INTEGER CHECK(origin IN (0,1,2,6)),
    CHECK((origin IS NOT NULL)=(phase=5)),
    UNIQUE(space,key),
    UNIQUE(id,space),
    FOREIGN KEY(plan,space,id) REFERENCES plan(id,space,operation)
) STRICT;
CREATE UNIQUE INDEX active_owner ON operation(space) WHERE phase NOT IN (4,7);
CREATE TABLE reservation(
    space BLOB NOT NULL,
    seq INTEGER NOT NULL CHECK(seq>=0 AND seq<9223372036854775807),
    op BLOB NOT NULL,
    generation INTEGER NOT NULL CHECK(generation>=0),
    PRIMARY KEY(space,seq),
    UNIQUE(op,generation),
    FOREIGN KEY(op,space) REFERENCES operation(id,space)
) STRICT;
CREATE TABLE pair(
    op BLOB NOT NULL REFERENCES operation(id),
    generation INTEGER NOT NULL CHECK(generation>=0),
    ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 0 AND 8191),
    serial INTEGER NOT NULL CHECK(serial>0),
    proof BLOB NOT NULL CHECK(length(proof)=32),
    PRIMARY KEY(op,generation,ordinal,serial)
) STRICT;
CREATE TABLE materialized(
    op BLOB NOT NULL REFERENCES operation(id),
    generation INTEGER NOT NULL CHECK(generation>=0),
    serial INTEGER NOT NULL CHECK(serial>0),
    proof BLOB NOT NULL CHECK(length(proof)=32),
    PRIMARY KEY(op,generation,serial)
) STRICT;
CREATE TABLE recovery(
    op BLOB NOT NULL REFERENCES operation(id),
    generation INTEGER NOT NULL CHECK(generation>0),
    intent BLOB NOT NULL CHECK(length(intent)=32),
    PRIMARY KEY(op,generation)
) STRICT;
CREATE TABLE result(
    op BLOB PRIMARY KEY REFERENCES operation(id),
    space BLOB NOT NULL,
    sequence INTEGER NOT NULL CHECK(sequence>=0),
    version INTEGER NOT NULL CHECK(version>=0),
    FOREIGN KEY(op,space) REFERENCES operation(id,space),
    FOREIGN KEY(space,sequence) REFERENCES capture(space,sequence)
) STRICT;
CREATE TABLE pin(
    op BLOB NOT NULL REFERENCES operation(id),
    owner INTEGER NOT NULL CHECK(owner IN (0,1)),
    role INTEGER NOT NULL CHECK(role BETWEEN 0 AND 2),
    state BLOB NOT NULL CHECK(length(state)=32),
    PRIMARY KEY(op,owner,role,state),
    UNIQUE(op,owner,role)
) STRICT;
CREATE TRIGGER burn BEFORE INSERT ON reservation
WHEN NOT EXISTS(
    SELECT 1 FROM operation o JOIN workspace w USING(space)
    WHERE o.id=NEW.op AND o.phase IN (0,5) AND w.next_seq=NEW.seq
    AND (o.generation=NEW.generation OR (o.phase=5 AND o.generation+1=NEW.generation))
)
BEGIN SELECT RAISE(ABORT,'reservation owner or allocator'); END;
CREATE TRIGGER operation_start BEFORE INSERT ON operation
WHEN NEW.phase!=0 OR NEW.serial!=0 OR NEW.generation!=0 OR NOT EXISTS(
    SELECT 1 FROM plan p JOIN workspace w USING(space) JOIN capture c
    ON c.space=p.space AND c.sequence=p.target_sequence
    WHERE p.id=NEW.plan AND p.expected_version=w.version
    AND p.expected_cursor=w.cursor AND p.target_state=c.snapshot
)
BEGIN SELECT RAISE(ABORT,'prepared context'); END;
CREATE TRIGGER pair_scope BEFORE INSERT ON pair
WHEN NOT EXISTS(
    SELECT 1 FROM operation o JOIN plan p ON p.id=o.plan
    WHERE o.id=NEW.op AND o.phase IN (1,6) AND o.generation=NEW.generation
    AND o.serial<9223372036854775807 AND NEW.serial=o.serial+1
    AND NEW.ordinal<p.action_count
)
BEGIN SELECT RAISE(ABORT,'pair scope'); END;
CREATE TRIGGER proof_scope BEFORE INSERT ON materialized
WHEN NOT EXISTS(
    SELECT 1 FROM operation o JOIN plan p ON p.id=o.plan
    WHERE o.id=NEW.op AND o.phase IN (1,6) AND o.generation=NEW.generation
    AND o.serial<9223372036854775807 AND NEW.serial=o.serial+1
    AND p.action_count=(SELECT count(DISTINCT e.ordinal) FROM pair e
        WHERE e.op=o.id AND e.generation=o.generation AND e.serial<=o.serial)
)
BEGIN SELECT RAISE(ABORT,'materialized coverage'); END;
CREATE TRIGGER transition BEFORE UPDATE ON operation
WHEN NEW.id IS NOT OLD.id OR NEW.space IS NOT OLD.space OR NEW.plan IS NOT OLD.plan
 OR NEW.key IS NOT OLD.key OR NEW.args IS NOT OLD.args
 OR OLD.serial>=9223372036854775807 OR NEW.serial!=OLD.serial+1
 OR NOT (NEW.generation=OLD.generation OR (
    OLD.phase=5 AND NEW.phase=6 AND NEW.generation=OLD.generation+1
    AND EXISTS(SELECT 1 FROM recovery WHERE op=OLD.id AND generation=NEW.generation)))
 OR NOT (
    (OLD.phase=0 AND NEW.phase IN (1,7))
    OR (OLD.phase IN (0,1,2,6) AND NEW.phase=5 AND NEW.origin=OLD.phase)
    OR (OLD.phase=5 AND NEW.phase=OLD.origin AND NEW.generation=OLD.generation)
    OR (OLD.phase=5 AND OLD.origin!=2 AND NEW.phase=6 AND NEW.generation=OLD.generation+1)
    OR (OLD.phase IN (1,6) AND NEW.phase=OLD.phase AND EXISTS(
        SELECT 1 FROM pair WHERE op=OLD.id AND generation=OLD.generation AND serial=NEW.serial))
    OR (OLD.phase IN (1,6) AND NEW.phase=2 AND EXISTS(
        SELECT 1 FROM materialized WHERE op=OLD.id AND generation=OLD.generation AND serial=NEW.serial))
    OR (OLD.phase=2 AND NEW.phase=3 AND EXISTS(
        SELECT 1 FROM result WHERE op=OLD.id AND space=OLD.space))
    OR (OLD.phase=3 AND NEW.phase=4 AND NOT EXISTS(
        SELECT 1 FROM pin p WHERE p.op=OLD.id AND p.owner=0 AND NOT EXISTS(
            SELECT 1 FROM pin r WHERE r.op=p.op AND r.owner=1
            AND r.role=p.role AND r.state=p.state)))
 )
BEGIN SELECT RAISE(ABORT,'invalid transition or missing proof'); END;
CREATE TRIGGER release_pin BEFORE DELETE ON pin
WHEN OLD.owner!=0 OR NOT EXISTS(
    SELECT 1 FROM pin WHERE op=OLD.op AND owner=1 AND role=OLD.role AND state=OLD.state
)
 OR (SELECT phase FROM operation WHERE id=OLD.op) NOT IN (4,7)
BEGIN SELECT RAISE(ABORT,'unprotected or active pin'); END;
CREATE TRIGGER immutable_pin BEFORE UPDATE ON pin
BEGIN SELECT RAISE(ABORT,'immutable pin'); END;
CREATE TRIGGER retained_operation BEFORE DELETE ON operation
BEGIN SELECT RAISE(ABORT,'retained operation'); END;
CREATE TRIGGER result_scope BEFORE INSERT ON result
WHEN NOT EXISTS(
    SELECT 1 FROM operation o JOIN plan p ON p.id=o.plan JOIN workspace w USING(space)
    WHERE o.id=NEW.op AND o.space=NEW.space AND o.phase=2 AND o.generation=0
    AND NEW.sequence=p.target_sequence AND p.expected_version=w.version
    AND p.expected_cursor=w.cursor AND w.version<9223372036854775807
    AND NEW.version=w.version+1
)
BEGIN SELECT RAISE(ABORT,'result scope or stale CAS'); END;
