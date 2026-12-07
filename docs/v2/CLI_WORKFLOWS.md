# V2 CLI workflows and results

[Local quickstart](QUICKSTART.md) covers everyday use on the qualified
Linux/Btrfs profile. Use `yeokcham-v2 --help-all` to find advanced commands and
`yeokcham-v2 COMMAND --help` for their options.

## Local history and handoff

- `status [--space ID]` reports durable history, pending Save requests,
  automatic checks, accepted history and any recorded restore. It compares a fresh
  observation of included working files with the current Save. An incomplete
  scan reports an unknown working state. A size refusal identifies the path
  where the cumulative budget was crossed. If the data is generated or otherwise
  expendable, exclude it with `.yeokchamignore` and retry. Excluded data is
  outside Save and recovery coverage. Use `status --recorded` to skip the scan.
- `diff` with no arguments shows unsaved changes relative to the current Save.
  Each invocation observes the working files anew, including when paging.
  Use two Save numbers for stable pagination across later edits.
- `history [--space ID]` draws the parent graph for the displayed Saves,
  newest first. A gold-and-cyan pennant marks the current Save in color
  on a UTF-8 terminal. The plain graph uses `|>`. `diff A B` compares
  exact Save numbers in the selected Space. Both operands can also be exact
  references. Bounded UTF-8 text has a unified diff. Runs of matching text
  on both sides of a change are marked `-~` and `+~`, including blocks
  with changed indentation. Wide terminals show both line-number columns.
  Other changes carry exact content IDs and modes. For paginated
  comparisons, use the returned
  `next_after_path_hex` with `--after-path-hex`.
  A binary content ID identifies the canonical stored object. To compare raw
  file bytes, open an exact checkout and compare or checksum the file there.
- `restore SAVE --key REQUEST` freezes the preview and retains the earlier
  working State under the restore operation. The confirmation command is
  `restore --key REQUEST --confirm PLAN`. Follow the supplied command when
  Yeokcham chose the key, or provide the same `--key-hex`. You can leave
  a preview and keep saving. If it becomes stale, run `restore SAVE` again
  to get a fresh preview and request key. Inspect an
  interrupted operation with `restore-status` and its original key.
- `restore SAVE --path FILE` previews restoring a file or symlink from that
  exact Save. Repeat `--path` to select up to 128 files. Use paths relative to
  the Space root, even from a child directory. Each selected file must exist in
  the historical Save, and its parent directories must exist in the working
  tree. Managed metadata and ignore files are outside this scope. Follow the
  same confirmation flow. The current Save stays selected, and the result
  appears in the working diff alongside any unrelated unsaved changes. If
  working files change after the preview, run it again with the same paths and
  a fresh key. The first scoped preview upgrades the local Store schema, so
  use a Yeokcham version with scoped restore support to open that Store.
- An exact reference has the form `yc2:REPOSITORY:SPACE:SAVE:STATE`.
  From any directory with access to that local repository, use `diff REF`
  to compare it with its starting point and `attach DESTINATION --from REF`
  to continue it in a distinct Space. For a Space started with `attach`,
  the base identifies the original source Save. For an adopted project, the
  base is its initial Save. The first Save of an adopted project has no
  earlier base. A reference identifies private history within the same
  authorized local store. Save numbers are local to each Space. Across
  Spaces, use `diff --json` for the exact source and destination Space IDs.
  To send a selected change to another peer, use the
  signed [publication and exchange primitives](implementation/REFERENCE_INCREMENTAL_GOVERNED_CLONE.md).

### Try Yeokcham on an existing Git project

Start the trial from a pinned commit in a separate directory. The original
Git checkout can contain staged edits, unstaged edits, and private drafts.
Set `SOURCE` to its absolute path and run this on the qualified Linux setup.

```sh
BASE=$(git -C "$SOURCE" rev-parse --verify 'HEAD^{commit}')
PILOT=$(mktemp -d "$HOME/yeokcham-git.XXXXXX")
export XDG_STATE_HOME="$PILOT/state"
mkdir -m 700 "$PILOT/checkouts"
git clone --no-local --no-checkout -- "$SOURCE" "$PILOT/checkouts/return"
git -C "$PILOT/checkouts/return" switch --detach "$BASE"
mkdir "$PILOT/checkouts/trial"
GIT_INDEX_FILE="$PILOT/index" git -C "$PILOT/checkouts/return" read-tree "$BASE"
GIT_INDEX_FILE="$PILOT/index" git -C "$PILOT/checkouts/return" \
  checkout-index --all --prefix="$PILOT/checkouts/trial/"
cd "$PILOT/checkouts/trial"
yeokcham-v2 init
```

The temporary index materializes the pinned project using Git's normal
checkout rules. This example covers ordinary tracked files, executable
bits, and symlinks. Projects with submodules or external checkout filters
need their usual setup. Add a `.yeokchamignore` rule for generated content
in the trial as needed. Git ignore rules apply to the Git checkout.

Edit one tracked file and run `yeokcham-v2 save`. Copy its exact **Reference**
to `REVIEWED`. A successor can review and open that Save without touching
the original Git checkout.

```sh
yeokcham-v2 diff "$REVIEWED"
yeokcham-v2 attach ../reviewed --from "$REVIEWED"
```

For team review, start with the [team walkthrough](#set-up-the-first-two-peers).
The shared tree starts empty. Publish the review paths from the pinned
baseline in Save #0, have the reviewer accept them, and clone the resulting
invitation into a new checkout using the publisher's existing Store. Make
the edit in that checkout so its starting point is the accepted baseline.
If the edit was already saved in the original trial, use
[`carry`](#carry-selected-private-edits-onto-a-newer-version) to bring the
chosen paths onto the new checkout's starting Save. Share and accept the
selected edit, then use the final invitation to create `reviewed`.

To bring back an approved edit to an existing file, set `EDITED` to its path
relative to the project root. Generate a Git patch from the two checkout
files. Git returns 1 when it finds a difference. Read the patch and check
that it stages cleanly against the pinned commit.

```sh
cd "$PILOT/checkouts"
git diff --no-index --binary --no-ext-diff --no-textconv \
  -- "return/$EDITED" "reviewed/$EDITED" > "$PILOT/selected.patch" || test "$?" -eq 1
git -C return apply -p2 --check --index "$PILOT/selected.patch"
git -C return apply -p2 --index "$PILOT/selected.patch"
git -C return diff --cached
```

The resulting staged patch is in the independent Git clone. Build or test
it there, then integrate it into your original Git project through your
usual review process.

### Find a private Save by path or label

Use a path relative to the project root, even from a child directory.
Path history compares each retained Save with its actual parent and shows
matches newest first. A directory match includes changes in its subtree.
If a path was renamed, search its old name as well as its new name.

```sh
yeokcham-v2 history --path schedule.txt
yeokcham-v2 history --path schedule.txt --before SAVE_NUMBER
```

Each match prints its exact **Reference**. A removed path also prints the
**Before removal** reference, which still contains the path. If the output
offers `--before`, continue with that number even when the current page has no
matches. Use `diff PARENT SAVE` in the same Space to inspect a match against
its parent. Use the printed reference to open that Save separately.

```sh
yeokcham-v2 label before-loading-change "$FOUND_REFERENCE"
yeokcham-v2 label
yeokcham-v2 label before-loading-change
yeokcham-v2 attach ../earlier-plan --from "$FOUND_REFERENCE"
```

For `FOUND_REFERENCE`, copy the reference from the matched Save or its label.
You can also label a Save by its number in the selected Space. Labels are
private to the local Store and can be looked up from its other checkouts.
Repeating a label for the same Save is safe. Choose a new name for another Save.
Keep the printed reference with your recovery materials to identify the same
Save on another device.

### Continue private work across two offline devices

Use this workflow for two checkouts you own. Run `private id` from the
receiving checkout and copy its **Recipient repository**. Each device can
have its own repository, history and signing key. Use a local SSH agent with
the sending device's Ed25519 key and keep its independently verified public
key available on the receiving device.

From the sending checkout, copy the exact Save reference from `save`,
`history` or a label. Choose a new transfer directory outside the workspace
and a separate new key file under an existing mode-0700 directory you own.

```sh
yeokcham-v2 private export "$MY_SAVE" "$TRANSFER" \
  --recipient "$RECIPIENT_REPOSITORY" --recovery-key "$RECOVERY_KEY" \
  --receipt-key "$SENDER_PUBLIC_KEY" --signer-socket "$SSH_AUTH_SOCK"
```

The transfer contains encrypted copies of the selected Save's files and its
origin statement. Keep the recovery key on separate media or deliver it
through a separate trusted channel. Record the printed **Manifest** and
confirm it independently of the transfer directory. Copy the transfer and
the separately held key to the receiving device. Keep the recovery key file
at mode 0600 within its private directory. From the receiving checkout, run the
following command with the confirmed manifest and the sender's independently
trusted public key. Use the file paths on the receiving device.

```sh
yeokcham-v2 private receive "$TRANSFER" --manifest "$MANIFEST" \
  --recovery-key "$RECOVERY_KEY" --receipt-key "$SENDER_PUBLIC_KEY"
yeokcham-v2 private origin "$RECEIVED_SAVE"
yeokcham-v2 attach ../from-other-device --from "$RECEIVED_SAVE"
```

Copy the new **Reference** printed by `private receive` into `RECEIVED_SAVE`.
The receiving Store retains the Save in a separate Space. Both existing
checkouts stay where you left them, including unsaved working edits. Use
`private origin` to check the signed original reference and its parent Save
number, and `attach` to continue the received work in a separate checkout.
Replaying a transfer returns the same local reference. Repeat in the other
direction or export another exact Save to exchange more work. Each transfer
installs one selected Save. Its origin identifies the source history, which
remains available on the sending device.

Keep the original transfer materials if you need to reverify its signature
after restoring the recipient Store's SQLite history from a backup. The
restored Save retains its original reference and signer. Replay the original
transfer to restore the separately held signed origin statement.

If a private command reports an invalid path or cannot find the Store, check
`XDG_STATE_HOME` in that device's shell. Use the same state directory that
was active at `init`. The default is `~/.local/state` when the variable is
unset. A custom state directory needs an absolute path under `/home` on
the qualified filesystem. Enter its canonical path with every `..`
component and symlink resolved. For an existing custom state directory,
`realpath -e /home/USER/STATE` prints the canonical path to use.

### Carry selected private edits onto a newer version

Save the private edits and keep the exact **Reference** from `save` or
`history`. Clone the trusted team invitation into a separate checkout and
use its Save #0 reference as the target. Both references must be available
in the same local Store.

```sh
yeokcham-v2 carry "$PRIVATE_SAVE" checklist.txt old-notes.txt --onto "$TEAM_SAVE"
```

Choose individual file paths. Include the path of a deleted file to carry
the deletion. The preview compares the source with its starting Save. Use
`--base ORIGINAL_SAVE` when the edits started from a different exact Save.
Compatible edits to the same text file can merge. For flagged conflicts,
add `--keep-current PATH` or `--take-private PATH`, then read the new diff.
A choice takes the entire file version, including deletion if that version
omits the file. For a directory or a change that would replace an ancestor,
work from a separate checkout and resolve the filesystem layout yourself.

Repeat the preview with the same references, paths and choices, adding
`--to DIRECTORY --confirm STATE` with the **Carry result** from the preview.
If the preview prints a next-page cursor, use `--after-path-hex` to read
the remaining changes before confirming.
Use a new directory below a private parent. Save #0 records the target
version. If the result changes it, Save #1 records the carried edits.
Both original checkouts stay in place. You can inspect the new Save or
share its selected paths against the team version you cloned.

`--json` emits one version-1 envelope on stdout for a single result, including
`command`, `outcome`, `repository`, the selected `space` when applicable, and
`result`. Results use `ok`, `paused` or `choice_required`. Errors are a
version-1 object on stderr with outcome `error` and a stable `code`. Exit
status is 0 for a completed command, 1 for an error or a result that requires
action, and 2 for invalid CLI syntax. A read such as `status` can succeed
and report a blocked operation. Explicit invocations with `--store`,
`--repository` and no `--json` retain their original output.

For `status --json`, `pending_saves` counts incomplete Save requests.
Use `working_state` to tell whether the working files match the current
Save. `unknown` means the comparison could not finish. A successful status
query can report `managed.status` as `Blocked`.

Human output uses color on an interactive terminal unless `NO_COLOR` is set
or `TERM=dumb`. Layout uses the terminal width. Exact IDs and references
stay copyable as single tokens. `--json` carries the exact unified patch
without display markers.

`service-run --json` emits one envelope per event. An event that reports a
blocked check uses outcome `blocked`. Supervisor-wide events have no
repository or Space.

## Resume a workspace after reboot

On the qualified Btrfs profile, `init` records the filesystem and subvolume
that own the workspace. At the first automatic check after a reboot, Automatic
Saves verifies the enrolled volume, workspace directory and attachment marker
before it resumes. A paused Space stays paused. A restore that owns the Space
keeps Automatic Saves blocked until the restore is resolved.

If `status` reports that the workspace needs a rebind, such as after a mount
change in the same boot, inspect it, preview the new binding and confirm that
exact preview before continuing.

```sh
yeokcham-v2 rebind-status
yeokcham-v2 rebind-plan --key after-reboot
yeokcham-v2 rebind-confirm --key after-reboot --confirm "$CONFIRM"
```

Use the confirmation from the preview and a fresh request key for each new
boot or mount. For an older project, `rebind-plan` may direct you to run
`yeokcham-v2 rebind-enroll` first. It verifies the original adoption's
recorded volume, directory and marker before enrolling. If the older
workspace has no recorded volume, enrollment requires its original native
binding. You can also use an exact Save reference to attach a separate
directory.

## Set up the first two peers

Start with `yeokcham-v2 init` in the existing project. Save 0 can contain
private files. Obtain an OpenSSH Ed25519 public key from each person and
verify whose key it is. Each publisher can share selected paths. The
designated reviewers can also accept and sign invitations. The policy
requires approval from one enrolled person who did not author any selected
revision.

From the initialized project, use an SSH agent holding the reviewer's key.
Pass its absolute socket path to `--signer-socket` for each signing command.
The examples use `SSH_AUTH_SOCK` for that path.

```sh
yeokcham-v2 team init --publisher ./author.pub --reviewer ./reviewer.pub --signer-socket "$SSH_AUTH_SOCK"
yeokcham-v2 invite ../history-offer --author ./reviewer.pub --signer-socket "$SSH_AUTH_SOCK"
```

Repeat `--publisher KEY.pub` for each publisher, using a distinct key each time.
The initial shared tree is empty, even if the project already has private
Saves. Repeating setup with the same keys returns the original genesis and
preserves later accepted work. By default the first reviewer also signs
the authority and review policy. To use a separate authority key, add
`--root ./authority.pub` to `team init` and use its agent for that command.
For custom grants, multi-device identities or a deliberately populated
public genesis, the advanced `workflow-pin-authority`, `workflow-seed`
and `workflow-policy` commands remain available.

Give each peer the offer directory or its HTTPS location. Deliver
the printed `yc2-clone` trust reference separately over an authenticated
channel. Before review begins, give reviewers each publisher's verified
public key and teammate name over an authenticated channel as well.
Run the following from the directory that will hold the checkout.
For a one-machine pilot, give each peer its own signing key and a separate
checkout parent with mode `0700`. Set an absolute `XDG_STATE_HOME` under
`/home`, outside the checkout parent, for each peer. Use the canonical path
without `..` segments. Pass a new destination directory name to `clone`.

```sh
yeokcham-v2 clone "$OFFER_LOCATION" project --trust "$TRUST_REFERENCE"
```

The clone checks the repository's authority, epoch, accepted record and
policy before checking out files. [Peer setup and clone](implementation/REFERENCE_INCREMENTAL_GOVERNED_CLONE.md)

## Continue from a teammate's invitation

To work from the version in an invitation, use `clone` with the invitation
and its independently delivered trust reference. Give the new checkout an
absent directory name under your project parent. Keep the same
`XDG_STATE_HOME` so Yeokcham can reuse verified history. Your previous
checkout keeps its private Saves and working files.

```sh
yeokcham-v2 clone "$OFFER_LOCATION" project-current --trust "$TRUST_REFERENCE"
cd project-current
```

If you have earlier private edits, use [carry](#carry-selected-private-edits-onto-a-newer-version)
with their exact Save reference and the reference from the new checkout.
Preview the selected changes and explicitly choose a side for conflicts.

Save your changes and share the paths you want reviewed. The share receipt
names the accepted record that served as the publication base. If `status`
shows a separate selected record for shared review, the checkout base is the
starting version for this checkout and its proposals. An accepting reviewer can use
`catch-up` to advance shared review. Use
`receive SOURCE --trust REFERENCE` when you only need to retain the signed
history or apply a membership update.

## Add or revoke a publisher

Use the SSH agent holding the authority key defined at setup. If you used
the default, that is the reviewer's key. Run one membership change per command.

```sh
yeokcham-v2 team add --publisher "$NEW_PUBLISHER" --signer-socket "$ROOT_SOCKET"
yeokcham-v2 team revoke --publisher "$DEPARTING_PUBLISHER" --signer-socket "$ROOT_SOCKET"
yeokcham-v2 invite ../membership-update --author "$REVIEWER" --signer-socket "$REVIEWER_SOCKET"
```

The change installs a signed authority epoch and review policy together.
Issue a new invitation, send its trust reference independently, and have
existing peers receive it from their own checkouts.

```sh
yeokcham-v2 receive "$UPDATE_LOCATION" --trust "$UPDATE_TRUST"
```

Receiving this update leaves private Saves and working files in place.
Disconnected peers still operate with the authorization they last received.
Updated peers refuse first receipt of offers signed under an old epoch.
Already received offers remain in the Store. Retained publishers can
share the same private Save under the current epoch using a new request key.
Obtain fresh approval for that exact revision before accepting it.
If an invitation also includes newer accepted history, use a fresh
`clone` to open that exact shared version in a separate checkout.

### Confirm receipt of a membership update

Once a peer has received the invitation, they can use their own team key
to confirm they verified its exact authority epoch and review policy. Use the
same separately delivered trust reference for both commands. The signing key
must belong to the membership named by the update.

```sh
yeokcham-v2 receive "$UPDATE_LOCATION" --trust-file "$UPDATE_TRUST_FILE"
yeokcham-v2 team acknowledge ../received-membership.receipt \
  --trust-file "$UPDATE_TRUST_FILE" --author "$PEER_KEY" --signer-socket "$PEER_SOCKET"
```

Send the receipt file back to the operator. The operator can record and list
receipts from any checkout of the team's repository in their local Store.

```sh
yeokcham-v2 team record-receipt ../received-membership.receipt
yeokcham-v2 team receipts
```

`team receipts` lists the current membership and the fingerprint of each
confirmed key. `No receipt recorded` means the operator has no verified
receipt for that key and the current policy. A receipt confirms what the key
holder verified. Files and the selected shared record stay as they were.
An offline peer can receive the latest invitation directly and acknowledge
it even after missing several updates. Each receipt covers its exact epoch
and policy. Replaying it preserves one entry per key and policy. Keep the
signed receipt files so you can record them again after restoring to a new
Store.

### Replace an accepting reviewer

Repeat `--reviewer KEY.pub` at team setup to give multiple people the
ability to accept and sign invitations. Use a separate `--root` authority
key if the operational reviewers may change. The authority key stays
pinned when a reviewer is replaced. Verify the replacement's public key
independently and use a fresh key outside the current roster.

```sh
yeokcham-v2 team replace-reviewer --old "$OUTGOING" --new "$INCOMING" \
  --signer-socket "$ROOT_SOCKET"
yeokcham-v2 invite ../reviewer-update --author "$INCOMING" --signer-socket "$NEW_SOCKET"
```

Deliver the invitation and its trust reference separately. A disconnected
peer can still accept with its last known epoch. If its old invitation is
refused after the replacement, have that peer receive the membership
update first. A current accepting reviewer can then export that peer's
exact, locally verified accepted record with `invite --record RECORD`.
Each peer must receive the reissued invitation and its independently
delivered trust reference. Original acceptance signatures remain part of
the historical proof. Review a new join under the current policy.

## Share paths from a Save

In a project with a pinned authority and an accepted base, select paths from
an exact Save. Paths are relative to the project root. Use `--delete PATH`
for an intentional removal. The request key identifies this publication, so
reuse it if delivery is interrupted. For any `--author` argument use either the
raw public key in hex or the path to the signer's OpenSSH Ed25519 `.pub` file.
The corresponding private key stays in the SSH agent.

```sh
yeokcham-v2 share 1 notes.txt --author "$AUTHOR" --signer-socket "$SSH_AUTH_SOCK" --key notes-v1 --offer ../notes.offer
yeokcham-v2 receive ../notes.offer --record "$REVISION"
```

Run the first command on the sender and the second on the receiving peer.
The `share --offer` path is one revision file. The `invite` command
produces a directory containing accepted history for `clone`.
Each new share starts an independent Topic. In a clone, the exact accepted
record that opened the checkout is the publication base. Private Saves
continued from that clone keep the same base. In a project started with
`init`, `share` uses the Store's selected accepted record. The publication
receipt identifies the base. An offer can include files from that already
accepted version, so treat the entire offer as team data. Private
unselected files stay local.

When the recipient uses a release with compact offers and already has the
exact publication base, add `--compact` to `share --offer` or `publish --offer`.
The file carries the same signed revision with only the objects missing
from its base. The recipient uses the same `receive` command. If the base is
missing, receive a trusted invitation for that exact record and retry the
offer. For a recipient using an earlier release, export a full offer of the
same revision with `yeokcham-v2 workflow-offer "$REVISION" notes.offer`.

Receipt leaves the recipient's working files and accepted history in place.
Use `preview RECORD --published` to check exactly what a signed offer
contains against its publication base, even when local shared review is
behind. Reviewers use plain `preview RECORD` to check a proposal against
their accepted record and prepare acceptance.
Use `workflow-reserve` when
continuing an existing Topic or choosing a specific publication basis.

## Hand off a publication for signing

If someone else holds the signing key, prepare the selected paths from an
exact Save using their public key. Give them the printed **Publication
reference**.

```sh
yeokcham-v2 share 1 notes.txt --author "$PUBLISHER" --key notes-v1 --prepare
```

The signer uses the same local Store, even from outside the author's
checkout. Inspect the exact changes and signing fingerprint before signing.

```sh
yeokcham-v2 publish "$PUBLICATION_REFERENCE"
yeokcham-v2 publish "$PUBLICATION_REFERENCE" --signer-socket "$SSH_AUTH_SOCK" --offer notes.offer
```

Preparation freezes the original Save, selected paths, publication base,
and signing identity. Later edits stay in the original checkout. If
authorization changes before signing, prepare again with a new request
key under the current authority. Keep the original publication reference
to retry a completed publication or recover its offer file. After signing,
the recipient receives and reviews the offer as usual.

## Resume signing and review with the inbox

Run `yeokcham-v2 inbox` from any checkout of the project. It lists unsigned
publication references and proposal revisions outside known accepted
history in your local Store. A proposal may still need approval or depend
on an older base. Each entry shows its next action and up to three selected
paths. Review eligibility for any exact selection comes from `preview`.
Inspect the original proposal with `preview RECORD --published`, or run
`preview RECORD` to see how it fits the current shared version. To inspect
an unsigned handoff, use `publish REFERENCE` without a signer socket.
The inbox reports when review is behind or has several accepted heads.
Receive offers before looking for them in the inbox. Use the printed
cursor options to page through a larger queue.

For remote catch-up, create an invitation with `invite` and serve the complete
directory at an HTTPS base URL. Give the peer the URL and deliver the printed
trust reference separately over an authenticated channel. For a server using
a private certificate authority, give the peer that trusted CA certificate
in PEM format through the authenticated channel as well.

From an existing checkout, put the trust reference in `TRUST_FILE` and run
the following. Use `clone "$OFFER_URL" DIRECTORY` with the same options to
open a new checkout. Omit `--ca-file` when the system already trusts the CA.

```sh
yeokcham-v2 receive "$OFFER_URL" --trust-file "$TRUST_FILE" --ca-file "$CA_FILE" --progress
yeokcham-v2 catch-up
```

Progress goes to stderr and counts downloads and locally reused objects.
If transfer stops, repeat the same receive or clone command. Yeokcham reuses
verified objects retained by an earlier attempt. After receipt, `catch-up`
shows the verified record available for review. To open that received
version in a new directory from the same Store, run
`yeokcham-v2 checkout RECORD NEW_DIRECTORY` with the full offered record ID.
The original working files stay in place.

### Bring a checkout forward

In a checkout opened with `clone` or `checkout`, receive the invitation and
use the exact **Offered shared record** from its verified receipt.

```sh
yeokcham-v2 receive SOURCE --trust-file TRUST_FILE
yeokcham-v2 update RECORD
```

The preview lists the files that would be added, replaced or removed. Run
the printed `update --key-hex KEY --confirm PLAN` command to apply that
exact record in place. Yeokcham starts a new private Save under the accepted
record and keeps the earlier private Saves with their original team bases.
Even when the bytes already match, the new Save records the new basis.
A received invitation and a review selection leave the working files alone.

For a checkout with private edits, use `yeokcham-v2 update RECORD --carry`.
The preview lists the team's changes, the private changes, and any
conflicting files. Compatible edits are carried automatically. For each
overlapping file, repeat the preview with `--keep-team PATH` or
`--take-private PATH`. These choices take the whole version of that file,
including removal. Once the preview is ready, review its working diff and
run the printed confirmation. The update records a new private Save based
on the incoming accepted record. Earlier private Saves keep their original
bases, and the journal makes a safety Save for displaced unsaved work.

For an overlapping directory layout, use `checkout RECORD DIRECTORY` with
[carry](#carry-selected-private-edits-onto-a-newer-version) in a separate
checkout. Use a fresh preview if files change before confirmation. If the
operation is interrupted,
run `status` and follow its `restore-status` command. The original
confirmation resumes an operation whose file moves still match the journal.
Follow the recovery preview when Yeokcham reports a file conflict.

Use a Yeokcham version with checkout update support to reopen a Store after
its first update preview. A private archive recovery restores the exact
Save history. To reopen a team base after archive recovery, use a verified
invitation or `checkout` from restored shared history.

## Review and accept shared work

From a governed project, preview candidate record IDs returned by a verified
receipt. Reviewers and acceptors use the public keys and SSH agent sockets
authorized by the project's policy. Keep preview files outside the project.

If a teammate accepted shared work while you were away, receive their newer
invitation with `receive SOURCE --trust REFERENCE`. Run `catch-up` to see
the record available for review, then sign the selection with your reviewer key.

```sh
yeokcham-v2 catch-up
yeokcham-v2 catch-up --record "$RECEIVED_RECORD" --author "$REVIEWER" \
  --signer-socket "$SSH_AUTH_SOCK"
```

Use the **Record to select** printed by the preview. Catch-up selects an
already accepted record for local review. Private Saves and working files
stay in their original checkout. Use [update](#bring-a-checkout-forward) to
bring a clean checkout forward or `clone` to open a new one. If several
accepted heads have diverged, run `reconcile`.

Once the local accepted record is current, receive or preview the candidate
as usual. If the preview reports that the proposal uses a different base,
give the publisher an invitation for the current record. They can
[carry the selected edits](#carry-selected-private-edits-onto-a-newer-version)
into a fresh checkout and share them with a new request key. Use the new
revision ID for review.

Run `preview REVISION` and read the exact changes. Before approving, compare
each displayed signing-key fingerprint with `ssh-keygen -lf KEY.pub` using
the independently verified contributor key from team setup. Get any missing
key from the team operator through the authenticated channel before signing.

```sh
yeokcham-v2 preview "$REVISION"
yeokcham-v2 review approve --select "$REVISION" --author "$REVIEWER" --signer-socket "$SSH_AUTH_SOCK"
yeokcham-v2 preview "$REVISION" --author "$ACCEPTOR" --write-intent ../accept.intent
yeokcham-v2 accept ../accept.intent --signer-socket "$SSH_AUTH_SOCK" --key accept-note
```

To review multiple revisions together, preview their record IDs and repeat
`--select` for each ID in that same selection. Export the intent for the
same IDs after approval, then accept the intent as shown above.

```sh
yeokcham-v2 preview "$FIRST" "$SECOND"
yeokcham-v2 review approve --select "$FIRST" --select "$SECOND" \
  --author "$REVIEWER" --signer-socket "$SSH_AUTH_SOCK"
yeokcham-v2 preview "$FIRST" "$SECOND" --author "$ACCEPTOR" --write-intent ../accept.intent
```

Read the text patches, binary identities or conflicting paths. A preview
can show the patch while review is still required before acceptance.
For large selections, continue with `--after-path-hex` as in `diff`.
An unresolved selection or outstanding required review produces no
acceptance file. Authors cannot count toward
their own required approvals. The file contains exactly the previewed signing bytes and can be exported again to the
same path if identical. Acceptance revalidates the parent, authorization and review
context. If any of these changed, inspect a fresh preview and use a new filename.
If selected revisions conflict, the preview lists the affected paths and
the related revisions. Short, single-line text alternatives appear beside
the revisions that propose them. Preview the records individually to
compare their changes. Automatic merging examines up to six competing
changes per path. A wider selection names the path that needs a smaller
selection.
Acceptance advances the accepted shared history and leaves the reviewer's
working files and private Saves in place. Run `checkout RECORD DIRECTORY`
from a managed checkout to open an accepted record already verified in that
Store. To give another Store the accepted version, run `invite` from the
accepting workspace and give the recipient the offer and trust reference
to use with `clone`.

### Resolve conflicts between signed proposals

Run `preview FIRST SECOND` to find the conflicting paths and related revisions.
An unresolved preview exits 1 to show that a choice is required.
Repeat `--choose PATH=RECORD` for each conflict, using the full ID of the signed
revision whose version should appear at that path. A directory conflict takes
the chosen subtree. The preview combines the other compatible changes from
the selected revisions.

```sh
yeokcham-v2 preview "$FIRST" "$SECOND" --choose "schedule.txt=$FIRST" \
  --author "$ACCEPTOR" --write-proposal ../resolution.proposal
yeokcham-v2 preview --resolution ../resolution.proposal
yeokcham-v2 review approve --resolution ../resolution.proposal \
  --author "$INDEPENDENT_REVIEWER" --signer-socket "$REVIEW_SOCKET"
yeokcham-v2 preview --resolution ../resolution.proposal --write-intent ../resolution.intent
yeokcham-v2 accept ../resolution.intent --signer-socket "$ACCEPT_SOCKET" --key resolve-schedule
```

The approval covers the exact revisions, choices and resolved result. At least
one independent reviewer must approve. The resolution author and the source
authors cannot count toward this requirement. If the parent or your choices
change, prepare and review a new resolution. To combine competing edits within
the same file, save the combined content privately and share it as a new
revision for review.

### Correct an accepted change

Share a new revision from the latest accepted version. The original signed
revision, acceptance and review decisions stay in shared history. Teammates
can still retrieve the original published contents after a correction
changes or deletes the file. Use `preview REVISION --published` to inspect
the original patch.

To undo the effects of an acceptance on selected files, identify the accepted
record immediately before the mistake (the **Parent** in its acceptance
preview), the **Accepted shared record** from its acceptance receipt, and the
current accepted record from `status`. Receive and catch up to any newer team
history first. Open those three records from a managed checkout in the same
Store. Each destination needs a private parent directory.

```sh
yeokcham-v2 checkout "$BEFORE_RECORD" ../before-mistake
yeokcham-v2 checkout "$MISTAKEN_RECORD" ../after-mistake
yeokcham-v2 checkout "$CURRENT_RECORD" ../team-current
```

Use the three printed Save #0 references. Carry the older file version with
the mistaken version as its explicit base. The preview shows the proposed
correction against the latest team version. Later edits on other paths stay
in the result, and compatible later edits on the same path can merge.

```sh
yeokcham-v2 carry "$BEFORE_SAVE" schedule.txt --base "$MISTAKEN_SAVE" --onto "$CURRENT_SAVE"
yeokcham-v2 carry "$BEFORE_SAVE" schedule.txt --base "$MISTAKEN_SAVE" --onto "$CURRENT_SAVE" \
  --to ../correction --confirm "$CARRY_STATE"
```

Set `CARRY_STATE` to the preview's **Carry result**. If the preview lists a
conflicting path, inspect the later changes before choosing a file version.
Use `--keep-current PATH` in both the preview and confirmation to keep the
team's version of that file, then edit it in the correction checkout if it
still needs a fix. If only a few lines need correcting in an acceptance
that also made desired edits to the same path, make those edits in the
checkout of the current record. Original working files and unsaved private
edits stay in their checkouts.

Save any manual edits and share only the corrected paths, with a fresh
request key. Pass the correction's Save number or exact `yc2` reference to
`share`. Use `--delete PATH` for a file added by mistake that the
correction removes. The reviewer previews the correction against the
current accepted record and approves the new revision before accepting it.

### Join versions accepted independently while offline

Receive both peers' verified invitations in one Store. `inbox` shows that
shared history diverged. Run `reconcile` to inspect the accepted heads,
conflicting paths and short text alternatives. For longer alternatives,
clone each peer's trusted invitation into a separate directory to inspect it.

The key authorized to accept shared work prepares the join. A different
team member approves that specific proposal. Repeat `--choose PATH=HEAD`
for every conflicting path, using the chosen accepted head's exact ID.

```sh
yeokcham-v2 reconcile --choose "schedule.txt=$HEAD" \
  --author "$ACCEPTOR" --write-proposal ../join.proposal
yeokcham-v2 review approve --reconcile ../join.proposal \
  --author "$INDEPENDENT_REVIEWER" --signer-socket "$REVIEW_SOCKET"
yeokcham-v2 reconcile --choose "schedule.txt=$HEAD" \
  --author "$ACCEPTOR" --write-intent ../join.intent
yeokcham-v2 accept ../join.intent --signer-socket "$ACCEPT_SOCKET" --key join-offline-work
```

An interrupted invitation transfer can be retried with the same source and
trust reference. Only a complete, verified receipt adds accepted heads. After
the join, issue an invitation from the accepting checkout. Peers can receive
it and use `catch-up`, or clone it separately to open the agreed files.
[Advanced reconciliation reference](implementation/REFERENCE_GOVERNED_RECONCILIATION_ADOPTION.md)

## Encrypted backup and recovery

Use an operator-controlled Ed25519 signer loaded into a local OpenSSH agent.
Use its OpenSSH `.pub` file or raw 32-byte public key as hex for `RECEIPT_KEY`.
Pass the absolute signer socket path as `SOCKET`. Keep `OFFLINE_KEY` in a
separate owner-only mode `0700` directory outside the project and the
archive. The first backup provisions this recovery key at mode `0600`.

```sh
yeokcham-v2 backup plan
yeokcham-v2 backup create ARCHIVE --key BACKUP_REQUEST \
  --signer-socket SOCKET --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --progress
```

`backup plan` reads your retained history and reports the Save range in each
Space, how many Saves lack a recorded verified backup, and the unique bytes
in the object closure. It creates no backup. `backup create` freezes its own
snapshot when you start a new request, so later Saves can change the scope
relative to the preview. Unsaved files need a Save before they can be archived.

If creation prints **Archived shared record**, keep a signed invitation to that
exact record with the archive. Export it with `invite --record RECORD` while
you still have the archive's authority and accepted history. Keep its trust
reference independently alongside the other recovery pins.

New archives keep one signed, encrypted catalog and bounded encrypted segments
in the destination directory. The current format supports up to 16,384 Saves,
262,144 unique objects, 4 GiB of unique canonical object bytes, and 64 MiB of
Store metadata. The preview reports a blocked plan if the closure exceeds its
work budget. Keep the entire archive directory for recovery. Previously
created archives can still be read using their original pins and key.
Use a release with segmented archive support to open these archives and any
Store whose archive catalog has grown past the earlier Save or object limit.

Check the remaining capacity in `backup plan` before a busy run of Saves or
large binary edits. The plan distinguishes the archive limits from free
filesystem space. In JSON, a successful plan command can report a blocked
archive. Check `result.blocked` before treating the plan as usable.
A new full base or an incremental archive still covers the
entire retained closure and has the same limits. At the limit, verify and
retain the last archive that fits. Use standalone Save ranges to continue
backing up later work. Check a previous receipt with
`backup status --save NUMBER`.

Whole-history installation also has a 16,384 Save-request limit. A no-change
request may use a slot without creating a new Save. When the plan or inventory
reports that limit, use selective recovery to open the archived Saves.

### Continue backing up with standalone Save ranges

Choose inclusive Save numbers in this checkout's Space. For example, if the
last verified archive covered through #16383, and #16500 is the latest Save
you want to protect, plan a range starting at #16384.

```sh
yeokcham-v2 backup plan --from-save 16384 --through-save 16500
yeokcham-v2 backup create ARCHIVE_2 --from-save 16384 --through-save 16500 \
  --key RANGE_2 --signer-socket SOCKET --receipt-key RECEIPT_KEY \
  --recovery-key OFFLINE_KEY --progress
yeokcham-v2 backup status --save 16500
```

If the range is blocked, use fewer Saves per archive. Each range is a signed,
encrypted archive with its own verified receipt. Keep earlier archives, their
pins, and the offline key. In a repository with several Spaces, run this from
each relevant checkout to protect its work. After interruption, repeat the
original command with the same paths, request key and Save bounds. Use a
fresh request key for a new range.

An archive range contains only those private Saves. Use a whole-Store
archive for shared history or interrupted restore operations. Run
`backup inventory` to find original exact references in a range. Use
`backup recover --save REFERENCE` for a selected Save or
`backup recover --current DIRECTORY` to open the last included Save. You can
recover exact Saves from several ranges into the same new Store. Each
recovered checkout starts its own local history. Older releases cannot open
the Save-range archive format.

### Back up changes against a verified full archive

After a small edit, Save your work and create a new archive referencing the
full segmented archive previously verified in this Store. Supply the manifest
ID you recorded when you verified that full backup. Use the same receipt key
and offline recovery key.

```sh
yeokcham-v2 backup create DELTA --key NEW_REQUEST \
  --base FULL_ARCHIVE --base-manifest FULL_MANIFEST \
  --signer-socket SOCKET --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --progress
```

The incremental archive stores the current metadata and any new objects. It
reuses encrypted objects from the pinned full archive and reads both archives
to verify current coverage before recording a receipt. Keep the full archive,
the new archive, the offline key, and the independently recorded receipt key
and latest manifest. Each incremental archive can refer directly to the same
full backup. Make a new full backup when you want to move the base forward.

Add `--base FULL_ARCHIVE` to `backup inventory`, `backup recover` or `backup
purge` for the incremental archive. The latest pinned manifest records which
full archive is required. On a fresh device, use the same pins and offline key
with both archive directories. If the full archive is disconnected, reconnect
it before retrying. An interrupted create still uses its original request key,
paths and base manifest.

### Check a backup or an interrupted restore

Run `backup status` from the checkout. It can read local receipts while
the backup destination is disconnected. A verified receipt covering this
Save records the last completed verification of that archive. Unsaved
working files are outside Save coverage. A prepared or uploaded request
still needs a verified receipt. When the original destination is back,
repeat `backup create` with the original paths and request key. Use
`--key-hex` to pass the exact key printed by status. A newer Save may need
a separate backup request because retries keep the first request's scope.
Keep the hidden `.yeokcham-backup-*` directory next to the destination after an
interruption. The retry verifies and reuses the encrypted data already staged
for this request. `--progress` reports the reused blobs. Coverage advances
after the final receipt and archive contents have been verified.
If the destination runs out of space, free space there and retry the
original request. After verifying it, run `backup status` again to see
whether your current Save needs a new archive.

Use `backup status --save NUMBER` to look up the verified manifest for an
older private Save. Add `--storage` to check free bytes on the private
Store filesystem. Archive coverage still comes from verified receipts.

Run `status` for the exact `restore-status` command if a restore was
interrupted. Compare its durable source and target with the separately
retained working snapshot. If an interrupted application notices later
working edits and pauses, read the `keep-current` preview before choosing
whether to continue. `restore-recovery-plan` only writes the recovery
preview into the Store. Inspect its result and confirm with
`restore-recover` using the same key, serial and printed confirmation.
When an application is still in progress, repeating the original exact
confirmation rechecks the preconditions and can report a pause.

### Recover on a fresh device

Record the returned manifest ID and receipt public key separately from the
archive. Retry with the original key and paths to complete and verify the
same backup. On a fresh qualified device, place the archive and offline key
in separate directories. Use the independently recorded pins to see which
private Saves are in the archive before creating a replacement Store.

```sh
yeokcham-v2 backup inventory ARCHIVE --manifest MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY
```

The inventory authenticates the receipt, manifest, and archived metadata
without writing a Store. It lists exact Save references by Space and marks
the Save that was current in each Space when the backup was taken. Use
`--space SPACE` to narrow the list, or `--after REFERENCE` with the printed
next-page reference to keep browsing. Recovery reads and verifies the
archive object data before installing it.

Choose a private workspace parent separate from `XDG_STATE_HOME`. This
example uses a new `state` directory and a sibling `checkouts` directory.
For an incremental archive, add `--base FULL_ARCHIVE` to the recovery command.
To get back to work immediately, open the archived current Save directly.

```sh
mkdir -p -m 700 "$HOME/yeokcham-recovery"
mkdir -m 700 "$HOME/yeokcham-recovery/state" "$HOME/yeokcham-recovery/checkouts"
export XDG_STATE_HOME="$HOME/yeokcham-recovery/state"
yeokcham-v2 backup recover ARCHIVE --manifest MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --progress \
  --current "$HOME/yeokcham-recovery/checkouts/project"
```

If the archive contains several current Saves, run `backup inventory` and
add `--space SPACE` to select one. `--current` uses that Space's cursor at
backup time, which may point to an earlier Save after a restore. The new
checkout starts a private Save 0. The output prints both the archived Save
reference and the new reference. Repeat the exact command with the same
pins, state directory, and checkout path to resume after an interruption.

For whole-history recovery, use fresh state. Select a separate state
directory if you already opened a Save with `--current` or `--save`.

```sh
yeokcham-v2 backup recover ARCHIVE --manifest MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --progress
# After recovery prints the reference:
yeokcham-v2 attach "$HOME/yeokcham-recovery/checkouts/project" --from RECOVERED_REFERENCE
```

If power loss or an interruption stops recovery, repeat the same command
with the same pins and local state directory. Yeokcham checks the archive
again, reuses completed requests from the private staging directory, and
makes the recovered history available after verification. `--progress`
prints progress to stderr, including reused requests or staged objects.

To recover one exact Save, copy its reference from the inventory and use
`backup recover --save REFERENCE` with the same archive and pins. Use the
reference printed under **Recovered Save** when running `attach`. The new
checkout starts at Save 0 in its own Space, regardless of the original Save
number. Check **Starting point** in the attach output against the recovered
reference. The two references end in the same State ID. For immediate
access while a whole-history install is unfinished, use a separate private
`XDG_STATE_HOME` for the selective recovery and the resulting checkout.

Whole-history recovery preserves the original Save references, parent history,
and current Save in each Space, including history created by a completed restore.
The receipt lists the Saves that were current at the time of backup. Use one of
those references with `attach` to continue in a new directory, or use the inventory
to choose an earlier Save. The recovery installs history in fresh state and creates
filesystem bindings only when you attach a checkout.
From an attached checkout, use `history --space SPACE` to inspect another recovered
Space in the same Store.

If the inventory lists a shared record, supply the exact incremental peer bundle
with `--peer-checkpoint` and its independently supplied clone trust reference
with `--trust-file` or `--trust`. Use `--root`, `--epoch`, `--record`, and
`--policy` if you hold the pins separately. Installation checks those
pins against the archived governed history. If the inventory says selective
recovery is required, use `backup recover --save` for each exact Save you need.
An archive taken during an active native restore is one such case. You can recover
Saves from different Spaces into one fresh Store and attach them in separate
checkouts. Use the original volume and the interrupted restore workflow to
resume a native operation.

#### Resume team review on a replacement device

Use the checkpoint matching the archive to recover accepted history. An
invitation to a newer accepted record is a separate update. After attaching a
recovered Save, ask a current teammate for the latest invitation and verify
its independently supplied trust reference. Run the following before signing
another decision.

```sh
yeokcham-v2 receive LATEST_INVITATION --trust-file LATEST_TRUST_FILE
yeokcham-v2 catch-up
```

Follow the printed catch-up command if the selected record is behind. If
there are multiple accepted heads, reconcile them before accepting another
proposal. An offline Store may be missing an acceptance that another reviewer
already signed.

Recovery reinstates verified accepted history. Pending offers, local approval
decisions and acceptance request receipts require separate handling. Ask
publishers to resend original signed offers by exact revision ID. For each
one, use `receive OFFER --record REVISION` and run `preview REVISION`. If
preview lists the record that already accepted it, leave that revision out of
the next selection. Re-review outstanding revisions against the current
accepted record and prepare a fresh intent. Keep the original acceptance
receipt if you need to prove that specific request completed on the lost
device.

After a Done restore, stop processes writing in the workspace and verify
that the exact stage is in a completed backup. The following command
authorizes permanent deletion of the displaced native bytes.

```sh
yeokcham-v2 backup purge ARCHIVE --manifest MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY \
  --archive-key BACKUP_REQUEST --key RESTORE_REQUEST --confirm-quiesced
```

Use the operation and retained State returned by that command to recover a
displaced working State as an ordinary Save. Pass `--operation OPERATION` and
`--state STATE` to `backup recover`, then use the returned exact reference
with `attach`.

### Check capacity and rotate a backup

Run `backup storage` from an attached checkout for available bytes, retained
Saves, pending Saves, unfinished restore stages and current backup receipts.
Pass `--destination DIRECTORY` to check the backup filesystem separately.
The report lists recorded base dependencies and marks older unknown ones.

```sh
yeokcham-v2 backup storage --destination BACKUP_DIRECTORY
yeokcham-v2 backup storage --scan
```

`--scan` verifies the complete retained closure before listing unreachable
objects. A large history can take time. A missing rooted object blocks the
scan and cleanup. Reported object sizes are logical sizes on disk before
compression and filesystem accounting. Copy exact object IDs from the report.

```sh
yeokcham-v2 backup storage --quarantine OBJECT
yeokcham-v2 backup storage --scan
yeokcham-v2 backup storage --purge-quarantined OBJECT
```

Cleanup rechecks the current roots at each step. Quarantine moves the
selected objects inside the Store and can be undone by publishing a Save
that needs them. Purge removes the selected quarantined objects. Repeating
the same command makes no additional changes. These operations preserve
private Saves and objects still required by pending work or restore stages.

To rotate a backup, first create a newer full archive or newer standalone
Save ranges. Run `backup track` and `backup retire` from a checkout in the
Store that recorded the original receipts. Use
`backup track ARCHIVE --manifest MANIFEST --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY`
to learn the base of older verified backups whose dependencies are unknown.
The original Store receipt authenticates the recorded manifest.

```sh
yeokcham-v2 backup retire NEW_FULL_ARCHIVE --manifest NEW_MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --retire-manifest OLD_MANIFEST
yeokcham-v2 backup retire RANGE_1 --manifest RANGE_1_MANIFEST \
  --also-replace-with RANGE_2 RANGE_2_MANIFEST \
  --receipt-key RECEIPT_KEY --recovery-key OFFLINE_KEY --retire-manifest OLD_MANIFEST
```

A single range uses the first command form. Repeat `--also-replace-with`
when several ranges are needed, including ranges from different Spaces.
Use the same receipt key and offline key for all replacements in the
command. Retirement reads back each replacement and checks that the set
covers every exact Save in the old archive. Retry with the original set.
Ranges provide selective Save recovery. Keep a full archive for shared
history, restore and copy-out operations, pending Saves, other recovery
roots outside completed Saves, or whole-Store installation.

Retirement refuses when an active request may still need the old archive.
Resolve unknown dependencies first and retire dependent incrementals before
their base. Retired manifests stop counting toward local coverage and can
still be used for recovery. Archive directories stay in place. Dependencies
held in other Stores remain with those operators.
