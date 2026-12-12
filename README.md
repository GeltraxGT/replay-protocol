# Replay Protocol

**Deterministic backend: every request recorded as a replayable capsule.**
Inputs, clock, randomness, UUIDs and downstream responses are captured in a
hash-chained capsule; replaying it reproduces the exact response — including
the bug. Time-travel debugging as a protocol.

![Timeline demo](docs/screenshots/demo.png)
![Scrubbing the failure](docs/screenshots/timeline.gif)

**Live demo:** https://geltraxgt.github.io/replay-protocol/ — scrub a recorded
checkout failure, then compare a replay with fixed code and watch it diverge
at seq 6. **Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF document).

## How it works

Handlers receive an `env` shim instead of touching nondeterminism directly:

```python
from replay import record_callable, replay_capsule

def checkout(req, env):
    ts = env.now(); rid = env.uuid4(); roll = env.random()
    price = env.downstream("pricing.quote", {"sku": "book"},
                           lambda payload: {"price": 120.0})
    total = round(price["price"] - price["price"] * 10, 2)  # BUG: meant 0.10
    return (500 if total < 0 else 200), {}, f'{{"id":"{rid}","total":{total}}}'

capsule = record_callable(checkout, {"method":"POST","path":"/checkout",
                                     "headers":{},"body":"{}"}, seed=42)
result = replay_capsule(capsule, checkout)
assert not result.diverged  # exact reproduction, downstream never re-called
```

- **Capsule** `replay-capsule/1`: request, ordered events
  (clock/random/uuid/downstream/log/response), response, SHA-256 hash chain
  integrity. Tampering is detected before replay executes.
- **Divergence detection:** replay compares every shim call against the
  recorded event stream; the first mismatch is reported with its `seq`,
  expected and actual — fix the bug and the divergence point *is* the fix.
- **WSGI middleware** (`RecorderMiddleware`) records real apps, env at
  `environ['replay.env']`.
- **CLI:** `bin/replay verify|inspect|timeline capsule.json`
  (exit 0 intact / 2 integrity failure / 1 usage-IO).

## Benchmark (real run, `python3 benchmarks/bench.py`)

Localhost, Python stdlib, median of 15 batches × 200:

| Measure | Result |
|---|---:|
| Bare handler | 70.2 µs/req |
| Recorded (incl. capsule sealing) | 285.7 µs/req |
| **Recording overhead** | **+215 µs/req (4.1×)** |
| Capsule size, discount-bug scenario | 1,773 B / 6 events |
| Capsule size, 201 events | 33,807 B |
| **Replay fidelity** | **8/8 exact** (5 seeded discount-bug runs with drifting downstream price + 3 others) |

Honest reading: recording is not free — ~215 µs and a few KB per request in
pure Python. What it buys is exact reproduction of failures that re-sending
the request can never recreate. Sampled recording (only failures / 1-in-N)
is the production shape; see SPEC.md.

## Honest limits

- Shim coverage bounds determinism: code that reads the clock/random/UUID or
  calls downstream *outside* `env` is invisible to the capsule and will
  diverge (detected, not prevented).
- External side effects are mocked on replay, never re-executed — replay
  proves what the code *decided*, not what the world did.
- Capsules contain inputs and downstream payloads: treat them as sensitive
  (redaction guidance in SPEC.md). Integrity ≠ authenticity; no signing yet.
- Handler exceptions propagate; no capsule is produced for a crashed handler.
- Reference implementation, Python stdlib only.

## What it could become

Signed capsules + redaction policies, sampled/production recording with
object-store capsules, replay in CI as a regression gate (every production
failure becomes a test), multi-request session capsules, divergence
bisection across code versions.

Crazy Concepts · out-of-box connections series. MIT licence.
