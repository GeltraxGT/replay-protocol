# Replay Protocol Specification

```
Title:    Replay Protocol: deterministic request capsules for exact
          bug reproduction
Version:  replay-capsule/1
Status:   Experimental, project-internal specification
Author:   GeltraxGT (Replay Protocol project)
Date:     2026-12-12
```

> **This is not an IETF document.** It is not an RFC, has not been
> reviewed by the IETF or any standards body, and must not be cited as
> one. It borrows the *style* of an RFC (abstract, terminology,
> normative keywords, security considerations) because that style is
> good at pinning down a wire format, nothing more. The keywords MUST,
> MUST NOT, SHOULD, SHOULD NOT, and MAY are used in the sense of
> RFC 2119 for precision within this project.

## Abstract

The Replay Protocol records one execution of a request handler as a
single self-contained JSON document called a **capsule**. A capsule
captures the request, every nondeterministic input the handler
consumed while running (clock reads, random draws, UUID generation,
downstream service responses), and the response it produced. Events
are hash-chained so tampering or truncation is detectable. Later, a
**replayer** re-executes the handler, feeding it the recorded inputs
in the recorded order instead of live ones. If the handler is a pure
function of its recorded inputs, replay reproduces the original
response exactly — including the bug — on any machine, at any later
time. If it is not, replay reports the first **divergence**: the
earliest event where the replayed execution disagrees with the
recording.

The goal is time-travel debugging as a protocol: a failing production
request becomes a file you can attach to an issue, commit as a
regression test, and replay in CI.

## 1. Introduction

Most backend bugs are not reproducible from the request alone. The
handler also read the wall clock, drew a random number, generated an
ID, and called three downstream services whose answers have since
changed. Re-sending the same HTTP request a day later exercises a
different execution.

Existing approaches record pieces of this: request logs (inputs only),
distributed traces (timing and call graph, not payloads), database
snapshots (state, not the path taken). The Replay Protocol instead
records the *nondeterministic frontier* of one execution: everything
the handler observed that it did not itself compute. Deterministic
computation does not need recording; it re-derives itself on replay.

### 1.1. Scope

This specification defines:

- the capsule document format (`replay-capsule/1`),
- canonical JSON serialisation and the event hash chain,
- the event kinds and what each records,
- the record and replay protocols, including divergence detection,
- requirements for nondeterminism shims and downstream mocking,
- security and privacy considerations for storing capsules,
- the CLI exit-code contract for verification tools.

It does not define a network transport, a storage service, or a
language binding. The reference implementation is Python (WSGI-style
and plain-callable handlers), but the capsule format is
language-neutral JSON.

## 2. Terminology

- **Handler**: the unit of application code under record/replay. It
  consumes a request and produces a response. It may be a WSGI
  application or a plain callable.
- **Recorder**: middleware/wrapper around a handler that observes one
  execution and emits a capsule.
- **Replayer**: component that re-executes a handler against a
  capsule, substituting recorded inputs for live ones.
- **Capsule**: the JSON document defined in Section 5.
- **Event**: one recorded observation, in execution order.
- **Shim**: an interception point over a nondeterministic source
  (clock, RNG, UUID generator). During recording a shim passes the
  live value through and records it; during replay it returns the
  recorded value.
- **Downstream**: any external dependency the handler calls (HTTP
  service, database, cache, queue) whose response is not derivable
  from the request.
- **Divergence**: the first point where a replayed execution disagrees
  with the recorded event stream (Section 8).
- **Head hash**: the hash of the final event, stored in the capsule's
  integrity block; a commitment to the whole event list.

## 3. Design principles

1. **One request, one file.** A capsule is a single JSON document,
   diffable, emailable, committable. No sidecar database is required
   to verify or inspect it.
2. **Record observations, not computation.** Only nondeterministic
   inputs and the final response are stored.
3. **Integrity before execution.** A replayer MUST verify the hash
   chain before running any handler code against a capsule
   (Section 7.1). A tampered capsule is rejected, never replayed.
4. **Fail loud, fail first.** Divergence is reported at the earliest
   disagreeing event, with its sequence number — never silently
   papered over by falling back to live inputs.
5. **Honest limits.** Where determinism cannot be guaranteed, the
   protocol says so (Section 12) instead of pretending.

## 4. Overview of operation

```
 record:   request ──▶ recorder ──▶ handler ──▶ response
                          │  ▲          │
                          │  └── shims (clock/random/uuid/downstream)
                          ▼
                       capsule.json

 replay:   capsule.json ──▶ verify ──▶ replayer ──▶ handler ──▶ response'
                                            ▲
                                            └── recorded values, in order
                          compare response' and event stream with capsule;
                          report exact reproduction or first divergence
```

## 5. Capsule format

A capsule is a JSON object with `format` exactly `"replay-capsule/1"`.
Unknown top-level fields MUST be preserved by tools that rewrite
capsules and MUST be ignored by readers (forward compatibility within
version 1). A reader that encounters any other `format` value MUST
reject the document rather than guess.

### 5.1. Fields

| Field         | Type   | Meaning |
|---------------|--------|---------|
| `format`      | string | Exactly `"replay-capsule/1"`. |
| `id`          | string | Unique identifier for this capsule (UUID recommended). |
| `created_at`  | string | Recording time, ISO 8601 (UTC, e.g. `2026-12-12T14:44:00Z`). Informational; not part of the hash chain. |
| `request`     | object | The request as received (Section 5.4). |
| `events`      | array  | Ordered recorded events (Section 5.5). |
| `response`    | object | The response as sent (Section 5.4). |
| `integrity`   | object | `{head_hash, event_count}` (Section 5.3). |

### 5.2. Canonical JSON

Hashing requires a byte-exact serialisation. Canonical JSON in this
specification is JSON serialised with:

- object keys sorted lexicographically (by Unicode code point),
- separators `,` and `:` with no surrounding whitespace,
- non-ASCII characters emitted literally, encoded as UTF-8
  (`ensure_ascii=False` in Python terms),
- no trailing newline.

Example: the object `{"b": 1, "a": "é"}` canonicalises to the UTF-8
bytes of `{"a":"é","b":1}`.

Numbers follow the host JSON serialiser. Recorders SHOULD avoid
recording values whose JSON rendering is implementation-defined
(NaN, infinities, integers beyond 2^53) in event `data`; if such a
value must be recorded, it SHOULD be encoded as a string.

### 5.3. Hash chain and integrity block

Each event carries a `hash` computed over the previous event's hash
and the event's own content:

```
hash(event_n) = sha256_hex( hash(event_{n-1})
                            + canonical_json(event_n without "hash") )
```

where `+` is string concatenation, the result is encoded as UTF-8,
and `sha256_hex` is the lowercase hex digest. For the first event
(`seq` 0), the previous hash is the **empty string** (the genesis
seed): `hash(event_0) = sha256_hex(canonical_json(event_0 without
"hash"))`.

The `integrity` block commits to the whole list:

- `event_count`: the number of events; MUST equal `len(events)`.
- `head_hash`: the `hash` of the last event, or the empty string if
  `events` is empty.

A verifier MUST recompute the chain from the genesis seed, MUST check
that `seq` values are `0..n-1` in order, and MUST check both integrity
fields. Any mismatch is an integrity failure.

Note what this does and does not provide: the chain detects
modification, reordering, insertion, and truncation of events
*relative to the recorded head hash*. It is not a signature — anyone
can recompute a fresh chain over forged events (Section 11.3).

Worked example. Given these three events (hashes shown as computed by
the rule above):

```json
[
  {"seq": 0, "kind": "clock", "name": "time.time",
   "data": {"value": 1765584000.0},
   "hash": "8e34cb2b3e629ec63ad7f1d07513396b0cf1785291a44e9eed8391b4e8f21459"},
  {"seq": 1, "kind": "random", "name": "random.random",
   "data": {"value": 0.42},
   "hash": "fc624b5fc9b4acfb0bfba430154947a389cf53d75e2d8a7276a2ae033d53bbe2"},
  {"seq": 2, "kind": "response", "name": "response",
   "data": {"status": 200},
   "hash": "e5135a73b9f1788fa0086b4582590d678141b35af0bacecd4de92ab7512fc62f"}
]
```

The canonical form of event 0 without its hash is
`{"data":{"value":1765584000.0},"kind":"clock","name":"time.time","seq":0}`,
whose SHA-256 is the recorded hash. The integrity block for this list
is `{"event_count": 3, "head_hash": "e5135a73...fc62f"}` (full hash as
above).

### 5.4. Request and response objects

`request`:

| Field      | Type   | Meaning |
|------------|--------|---------|
| `method`   | string | HTTP method, e.g. `"POST"`. |
| `path`     | string | Request path (including query string if the handler sees it). |
| `headers`  | object | Header name → value. Names SHOULD be lowercased. |
| `body_b64` | string | Request body, base64-encoded (empty string if none). |

`response` has the same shape minus `method`/`path`:
`{status, headers, body_b64}`, where `status` is the integer HTTP
status code.

Bodies are base64 so arbitrary bytes survive JSON. Headers are plain
strings; a recorder that sees repeated headers SHOULD join them or
record the last value, and MUST do so consistently between record and
replay.

### 5.5. Events

Each event is an object:

| Field  | Type    | Meaning |
|--------|---------|---------|
| `seq`  | integer | Position in the stream, starting at 0, no gaps. |
| `kind` | string  | One of the kinds in Section 6. |
| `name` | string  | Specific source, e.g. `"time.time"`, `"random.randint"`, or a downstream service name. |
| `data` | any     | Kind-specific payload (Section 6). MUST be JSON-serialisable. |
| `hash` | string  | Chain hash per Section 5.3. |

Readers MUST tolerate unknown `kind` values (hash verification still
applies); a replayer that cannot reproduce an unknown kind MUST report
divergence at that event rather than skip it.

## 6. Event kinds

| Kind         | Recorded when | `data` convention |
|--------------|---------------|-------------------|
| `clock`      | Handler reads the time. | `{"value": <number or ISO string>}` — the value returned to the handler. `name` identifies the clock API (`time.time`, `datetime.now`, …). |
| `random`     | Handler draws randomness. | `{"value": <drawn value>}` plus draw parameters where relevant, e.g. `{"a": 1, "b": 6, "value": 4}` for `randint`. |
| `uuid`       | Handler generates a UUID. | `{"value": "<uuid string>"}`. |
| `downstream` | Handler calls an external dependency. | `{"request": {...}, "response": {...}}` — enough to answer the same call on replay and to detect a different call (Section 9). |
| `log`        | Handler emits a log record the recorder captures. | `{"level": "...", "message": "..."}`. Informational; replay does not need to reproduce logs (Section 8.3). |
| `response`   | Handler finishes. | `{"status": <int>}` at minimum; the full response is in the top-level `response` field. Exactly one, and it SHOULD be the last event. |

Recorders MUST record events in the order the handler observes them.
That order is part of the protocol: replay consumes events strictly
in `seq` order.

## 7. Record protocol

1. The recorder assigns the capsule `id` and `created_at`, and
   captures the request before invoking the handler.
2. Shims are installed for the duration of the handler call only.
   Each shimmed call appends an event (without `hash`; the chain is
   computed as events are appended or at finalisation — the result
   MUST be identical).
3. Downstream calls made through the recorder's downstream hook
   (Section 9) append `downstream` events with request and response.
4. When the handler returns, the recorder captures the response,
   appends the terminal `response` event, computes the integrity
   block, and emits the capsule.
5. If the handler raises, the recorder SHOULD still emit a capsule
   (with the error response the framework would send, or status 500)
   — a crashing request is exactly the one worth replaying. The
   exception type/message MAY be recorded in a `log` event.

Recording MUST NOT change handler-visible behaviour: shims return the
live values, downstream calls really happen, and the response sent to
the client is the handler's response. The only costs are overhead
(measured in `benchmarks/`) and capsule storage.

## 8. Replay protocol and divergence detection

### 8.1. Verification before execution

A replayer MUST verify capsule integrity (Section 5.3) before
executing handler code. On integrity failure it MUST refuse to replay
and report the failure. Rationale: a capsule is untrusted input (it
may come from an issue attachment); executing against forged events
wastes the one guarantee the format provides.

### 8.2. Replay execution

1. The replayer reconstructs the request from the capsule and invokes
   the handler with shims installed in replay mode.
2. Each shimmed call consumes the next recorded event. The replayer
   checks that the event's `kind` and `name` match the call being
   made, then returns the recorded value. It MUST NOT fall back to a
   live clock/RNG/UUID/downstream answer.
3. Downstream calls are answered from the recorded `downstream`
   event (Section 9); no real network/database call is made.
4. When the handler returns, the replayer compares the produced
   response with the recorded `response` (status, headers, body).

### 8.3. Divergence

**Divergence** is the first event at which replay disagrees with the
recording. A replayer MUST detect and report, with the `seq` number:

- **Kind/name mismatch**: the handler's next shimmed call does not
  match the next recorded event's `kind`/`name` (e.g. code changed
  since recording, or an unrecorded nondeterministic input leaked in
  earlier).
- **Data mismatch**: for `downstream` events, the handler issues a
  call whose recorded-request fingerprint differs from the actual
  call; for other kinds, any parameter mismatch (e.g. `randint(1, 6)`
  replayed as `randint(1, 100)`).
- **Exhaustion**: the handler makes more shimmed calls than were
  recorded.
- **Leftover events**: the handler finishes with recorded events
  unconsumed (excluding `log` events, which are informational and MAY
  be skipped on replay).
- **Response mismatch**: all events consumed, but the final response
  differs from the recorded response. This is divergence at the
  terminal `response` event.

A replay that consumes all events and reproduces the response exactly
is an **exact reproduction**. Anything else MUST be reported as
divergence at a specific `seq`, with recorded vs. replayed values —
never as a bare "failed".

Divergence is a feature, not just an error: replaying a capsule
against *fixed* code should diverge (or reproduce a now-correct
response), which is how a capsule becomes a regression test.

## 9. Downstream mocking

Downstream dependencies are the largest nondeterministic surface, and
the protocol cannot intercept arbitrary sockets portably. Therefore:

- The recorder provides an explicit downstream hook (a wrapper/callable
  the application routes external calls through, named per dependency,
  e.g. `downstream("pricing", lambda: http_get(...))`). Calls through
  the hook are recorded; calls that bypass it are invisible to the
  protocol and will cause divergence or nondeterminism on replay.
- A `downstream` event's `data.request` SHOULD contain a stable
  fingerprint of the call (method, URL/path, relevant parameters or
  body hash) and `data.response` the full answer the handler consumed
  (status and body, base64 if binary).
- On replay, the hook MUST verify the actual call matches the recorded
  fingerprint before returning the recorded response; a mismatch is
  divergence (Section 8.3), because answering a different question
  with a recorded answer would silently corrupt the replay.
- Side-effecting downstream calls (writes, payments, emails) MUST NOT
  be re-executed on replay; the recorded response is returned instead.
  This is a safety property: replaying a capsule can never re-charge
  a card.

## 10. Nondeterminism shim coverage

A recorder SHOULD shim, at minimum:

| Source | Examples | Notes |
|--------|----------|-------|
| Wall clock | `time.time`, `time.time_ns`, `datetime.now`, `datetime.utcnow`, `date.today` | Record the value returned, in the form returned. |
| Monotonic clock | `time.monotonic`, `time.perf_counter` | Record if the handler's behaviour can depend on it (timeouts, deadlines). |
| Randomness | `random.random`, `randint`, `choice`, `shuffle`, `getrandbits`, seeded `Random` instances the app owns | Record drawn values, not seeds: replay must not depend on RNG algorithm stability across versions. |
| UUIDs | `uuid.uuid4` (and `uuid1` where used) | Record the generated string. |
| Environment | `os.environ` reads, feature flags | Out of scope for v1 shims; see Section 12. |

Shims MUST be scoped to the handler call (installed before, removed
after, including on exception) and MUST be safe under the
concurrency model of the host framework — or the recorder MUST
document that it is single-threaded. Thread-local or context-local
event buffers are the expected implementation; a global patch with a
global buffer will interleave events from concurrent requests and
produce capsules that diverge on replay.

Known coverage gaps (honest list): randomness from `os.urandom` /
`secrets`, time read inside C extensions or downstream libraries,
hash-randomisation (`PYTHONHASHSEED`) affecting set/dict iteration
order, floating-point differences across architectures, and anything
read from the filesystem or environment. A capsule records what the
shims saw; it cannot record what bypassed them.

## 11. Security and privacy considerations

### 11.1. Capsules contain inputs — treat them as sensitive

A capsule contains the full request (headers and body), every
downstream request/response, and the response. That routinely includes
credentials (`Authorization` headers, cookies, API keys in downstream
calls), personal data, and business-sensitive payloads. Therefore:

- Capsules MUST be stored with at least the access controls applied
  to production request logs — usually stricter, because capsules are
  complete and replayable.
- Capsules MUST NOT be committed to public repositories, attached to
  public issues, or pasted into chats without redaction (11.2).
- Retention SHOULD be bounded; a capsule kept forever is a credential
  kept forever. Rotating a credential does not remove it from old
  capsules.
- Transport of capsules SHOULD use encrypted channels, as with any
  credential-bearing artifact.

### 11.2. Redaction

Redaction guidance for sharing a capsule (e.g. as a regression test):

- Redact at record time where possible: configure the recorder to
  drop or mask known-sensitive headers (`authorization`, `cookie`,
  `x-api-key`, …) and body fields before the capsule is written.
  Record-time redaction keeps the hash chain valid over the redacted
  content.
- Post-hoc redaction of an existing capsule invalidates the hash
  chain. A tool that redacts after the fact MUST recompute the chain
  and integrity block, and SHOULD mark the capsule as redacted (an
  extra top-level field, e.g. `"redacted": ["request.headers.authorization"]`),
  so nobody mistakes it for a pristine recording.
- A redacted capsule may no longer replay exactly (the handler may
  have branched on the redacted value). That trade-off is inherent:
  redaction protects secrets, exactness may be the price. Divergence
  reporting (Section 8.3) will show where.
- Prefer synthetic reproduction: if a bug can be triggered with fake
  data, record that capsule and share it instead of redacting a real
  one.

### 11.3. Integrity is not authenticity

The hash chain detects accidental corruption and naive tampering. It
does not authenticate the recorder: anyone can fabricate a capsule
with a valid chain. Consumers MUST NOT treat a capsule as proof that
an execution happened. If authenticity is required, sign the capsule
(or its head hash) with a key the verifier trusts; signing is future
work (Section 13), not part of `replay-capsule/1`.

### 11.4. Replay safety

Replaying a capsule executes application code. Replayers SHOULD run
in an environment without production credentials or network access to
production systems, precisely because downstream calls are mocked —
any call that bypasses the mock hook (Section 9) would otherwise hit
a real system with recorded (possibly credential-bearing) inputs.

## 12. Honest limits

- **Unshimmed nondeterminism breaks exactness.** Anything in
  Section 10's gap list can make replay diverge or, worse, silently
  produce a different response. Divergence detection catches the
  former; the latter is bounded by shim coverage, not eliminated.
- **Code drift.** Replay runs today's handler against yesterday's
  capsule. Refactors that change shim-call order cause divergence
  even when behaviour is equivalent. Capsules are regression tests
  with a shelf life.
- **State outside the capsule.** Database contents, cache state, and
  feature flags are captured only insofar as downstream events record
  the answers the handler saw. Replay does not restore the database.
- **Concurrency.** Interleavings between concurrent requests are not
  recorded; each capsule is one request's view.
- **Performance and size.** Recording adds per-event overhead and
  capsules grow with downstream payloads. `benchmarks/` measures both;
  sampling (record 1-in-N, or only on error) is the expected
  production posture, not record-everything-forever.
- **Not a time machine for the whole system.** This protocol
  reproduces one handler execution. It does not reproduce the client,
  the network, or other services' internal state.

## 13. Future work

- Optional capsule signing (authenticity, Section 11.3).
- Environment/flag capture as a first-class event kind.
- Streaming/chunked responses and WebSocket frames as event sequences.
- Capsule diffing: first-divergence comparison between two capsules
  of the same endpoint.
- Cross-language replayers (the format is already language-neutral).
- Compression guidance for large downstream payloads.

## 14. CLI contract

Verification/inspection tools for this format (reference:
`bin/replay`) provide `verify`, `inspect`, and `timeline`
subcommands and use exit codes:

| Code | Meaning |
|------|---------|
| 0 | Success; for `verify`, the capsule is intact. |
| 2 | Integrity failure (hash chain, event count, or head hash mismatch). |
| 1 | Usage, I/O, JSON parse, or capsule-format error. |

Exit code 2 is reserved for integrity failure so scripts can
distinguish "tampered/corrupt capsule" from "tool could not run".

## 15. References

- RFC 2119 — Key words for use in RFCs (terminology only; see the
  disclaimer at the top of this document).
- FIPS 180-4 — Secure Hash Algorithm (SHA-256).
- RFC 8259 — The JavaScript Object Notation (JSON) Data Interchange
  Format.
- RFC 4648 — Base64 data encoding.
