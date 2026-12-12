# Replay Protocol — binding build contract

Series: Crazy Concepts, out-of-box connections. Owner: GeltraxGT only.
Never touch Geltrax69. No backdating, no farming. Real PRs/issues only.

## Idea
Deterministic backend: every request recorded as a replayable capsule
(inputs, clock, randomness seeds, downstream responses). Bugs reproduced
exactly by replay; time-travel debugging as a protocol.

## Slices
- A (core): `replay/` package — capsule format, recorder/replayer
  middleware (WSGI-style + plain callable), nondeterminism shims
  (time/random/uuid), divergence detection, integrity hash chain.
- B (spec+bench): `SPEC.md` RFC-style (capsule format, divergence
  detection, security), `benchmarks/` (recording overhead, capsule
  size, replay fidelity on seeded bug scenarios), CLI `bin/replay`.
- C (demo): `web/` timeline scrub demo through a recorded failure,
  loading state first, no external resources, accessible.

## Capsule contract (binding)
JSON document, `format: "replay-capsule/1"`:
- `id`, `created_at` (ISO), `request` {method,path,headers,body_b64}
- `events`: ordered list; each {seq, kind, name, data, hash}
  kinds: clock, random, uuid, downstream, log, response
  hash = sha256(prev_hash + canonical_json(event without hash))
- `response` {status, headers, body_b64}
- `integrity` {head_hash, event_count}
Canonical JSON: sort_keys, separators (",",":"), ensure_ascii=False.
Replay must verify integrity before executing; divergence = first event
where replayed kind/name/data differs from recorded, reported with seq.

## Verification bar
unittest 3.10+3.12 CI green before merge; fresh-clone tests; Pages 200;
benchmark reproducible; honest limits in README.
