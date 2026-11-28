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
