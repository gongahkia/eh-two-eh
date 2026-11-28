# Operator-managed reference exchange

Peers exchange immutable artifacts using the existing offer and receive
operations. File delivery and HTTPS retrieval have the same bounded decoders.
The operator supplies the repository identity and exact intended record.
For a fresh peer, the operator also pins the authority root and expected
authority epoch through a trusted channel. HTTPS authenticates the endpoint
and protects the transfer. Repository signatures authorize the content.

A bootstrap is an assertion about the one initial public basis. Its
signer must have Branch authority at the pinned epoch. The assertion binds
the repository, genesis record, State, epoch and author in that order as
canonical CBOR under a dedicated local reference signature domain.
It carries a bounded complete authority proof and exactly the reachable
State objects. The original offline candidate offer uses its existing
bytes. Both artifact types have distinct magic and exact capability checks.
No public envelope allocation is needed for this reference profile.

Bootstrap export requires the initial basis to still be the current head.
Receipt verifies the standalone proof and object closure, then installs the
authority and basis together into an initialized empty reference store.
An exact retry may replay the initial basis after the receiver advances.
Receipt leaves attached Spaces and private Saves alone. Existing work stays
private unless it is selected by an explicit publication operation.

Use a local SSH signer socket explicitly when requesting the provider's
capability. The socket is for the operator's local custody process. The
provider gets exact domain-separated input and returns an Ed25519
signature that Yeokcham verifies against the pinned public key.
See [RFC 9987](https://datatracker.ietf.org/doc/html/rfc9987#section-5.6)
and [RFC 8709](https://datatracker.ietf.org/doc/html/rfc8709#section-6).

## Using the workflow

An operator can give a peer the initial public basis through
`workflow-offer RECORD DESTINATION --bootstrap --author KEY --signer-socket SOCKET`.
The peer initializes a reference store and uses
`workflow-receive SOURCE --record RECORD --root ROOT --epoch EPOCH`.
For the HTTPS form, `SOURCE` is the exact artifact URL and `--ca-file`
selects an operator-provided certificate authority if needed. Subsequent
candidate offers use the existing offer and receive commands. The receiver
checks the expected record before admission. The qualification peer used
loopback TLS. Endpoint operation and access control remain the operator's
responsibility in this artifact-exchange profile.

`workflow-publish` and `workflow-accept` can use an explicit local
`--signer-socket`. Acceptance qualifies the exact current inputs before
dispatch and rechecks them at commit. The original request key replays a
committed receipt even after the signer is gone.

A fresh `reviewed-workflow` store supports the usual Save, offer, receive,
preview and acceptance operations. `workflow-policy` installs a root-signed
policy. `workflow-review` prepares or signs a decision over exact selected
records. The review subject binds the accepted parent, ordered selection
and exact result. Each contributor's principal is excluded from the
required approval count. Changing the policy or a decision between
qualification and acceptance aborts the commit. The prior local formats
and unreviewed signature bytes are preserved.

## Qualification

- Two independent stores used pinned HTTPS bootstrap and candidate receipt.
  Unknown TLS trust, the wrong repository root and the wrong requested record
  were refused. A peer that stalled before sending headers hit the transfer
  deadline. SIGKILL before and after the bootstrap COMMIT left the
  authority and basis either both absent or both installed. The receiver's
  Space list remained empty.
  [Peer fixture](../../../python/tests/test_reference_peer.py)
- A disposable OpenSSH process signed with a separately unlocked
  passphrase-protected key. An unloaded or absent key and a stopped signer
  were refused. Acceptance qualification rejected a false result before
  dispatch. An end-to-end CLI run used the protected socket to sign bootstrap,
  publication and direct acceptance. The original acceptance replayed after
  the signer stopped.
  [Signing fixture](../../../python/tests/test_signing_provider.py)
- A reviewed composition required a fresh decision on the entire result.
  Approval of a constituent and approvals from contributors were
  insufficient. Withdrawing approval at the acceptance boundary left the
  branch unchanged. A fresh eligible decision allowed acceptance and replay.
  [Review fixture](../../../python/tests/test_review_workflow.py)

## Local recovery

An enrolled, unmoved Prepared restore can be cancelled across a reboot
using its original key and exact serial. The cancellation verifies the
enrolled Btrfs volume, rebound attachment and private stage, then
reconstructs the original preimage proof. It keeps the live files and
the private stage, releases the Prepared owner and permits explicit
rebind. The three-boot guest probe also forked its disk at Prepared and
introduced a new file on the next boot. Cancellation paused and kept
the live bytes, stage and ownership. Bare-metal reboot and Recovery
after a confirmed move remain open.
[Guest probe](../../../python/tests/native_qualification/rebind_boot_probe.py)

In-place restore can exchange retained ignore files whose ordered parsed
rules are unchanged. Preview and postimage survey use the exact historical
bytes for their respective States. An interruption after the rule file
exchange replayed the existing plan and kept both displaced bytes and an
ignored file in place. Changes in visibility and rule inventory are
refused. Explicit Safety recovery across rule changes remains open.
[Ignore fixture](../../../python/tests/test_managed_ignore.py)

Archive recovery can install an authenticated linear Save history in a
fresh detached store. It replays original Save and no-change request
keys, independently checks the resulting closure, and publishes the
store with an exclusive rename. An exact installation can be reopened
and reverified. Nonlinear history and active in-place restore are
refused. Native and public workflow state, pending operations and
reclamation have separate recovery requirements.
[Archive fixture](../../../python/tests/test_archive_workflow.py)

The Yeokcham, Git and Jujutsu handoff fixtures were run for all three
interrupted participants alongside the peer and exact composition
baselines. The 13 cases passed. A broader comparative study still needs
representative projects, matched collection and operator measurement.
[Handoff fixtures](../../../python/tests/test_cli_agent_handoff.py)

## Remaining production scope

The original milestone qualified bootstrap and individual candidate
transfer. A later milestone adds authenticated accepted-history clone,
detached materialization and reconciliation for the reference profile.
Subsequent reference profiles add incremental transfer, governed history
and managed checkout. The canonical public registry and broader operational
qualification remain open. M8 packaging and migration are deferred.
[Established history and reconciliation](REFERENCE_ACCEPTED_HISTORY.md) · [Incremental exchange and managed clone](REFERENCE_INCREMENTAL_GOVERNED_CLONE.md)

## Regression

The final audit accounted for all 1,374 collected Python tests with
zero failures, errors, skips or duplicate cases. An initial acceptance
fixture exposed a lock name outside the admitted namespace. The
corrected acceptance, peer and archive receipts supersede their earlier
results. Ruff, strict mypy and documentation links passed. The prior
composed workflow's rendered DDL and profile marker are byte-identical.
The audit, guest serial logs and protected CLI probe are retained under
`/home/gongahkia/yc41`.
