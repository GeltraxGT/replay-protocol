"""Nondeterminism shims: the :class:`Environment` handlers talk to.

A handler never touches the wall clock, the global RNG, ``uuid4`` or a
downstream service directly; it asks the environment instead.  In record
mode the environment answers from deterministic seeded sources and appends
an event for every answer.  In replay mode it answers from the recorded
events, in order, and raises :class:`~replay.capsule.DivergenceError` at
the first call whose kind/name/parameters differ from the recording
(including a call made after the recording ran out).

Record-mode sources are fully deterministic given ``seed``/``clock_base``:

- ``now()`` returns ``clock_base``, then advances by ``tick`` per call.
- ``monotonic()`` returns ``0.0``, then advances by ``tick`` per call
  (its own counter, independent of ``now()``).
- ``random()`` / ``randint(a, b)`` / ``choice(seq)`` draw from one
  ``random.Random(seed)`` stream, in call order.
- ``uuid4()`` derives a version-4 UUID from the same seeded stream.

Event ``data`` schemas:

- clock/now, clock/monotonic: ``{"value": float}``
- random/random: ``{"value": float}``
- random/randint: ``{"a": int, "b": int, "value": int}``
- random/choice: ``{"options": [...], "index": int, "value": <json>}``
- uuid/uuid4: ``{"value": "<uuid string>"}``
- downstream/<name>: ``{"payload": <json>, "result": <json>}``
- log/log: ``{"message": str}``
- response/response: ``{"status": int, "headers": {...}, "body_b64": str}``
  (appended by the middleware layer, never consumed by a shim)
"""

from __future__ import annotations

import copy
import random as _random
import uuid as _uuid
from typing import Any, Callable, Mapping, Optional, Sequence

from .capsule import DivergenceError, canonical_json

DEFAULT_TICK = 0.001


class Environment:
    """Recording or replaying source of nondeterminism for one request."""

    def __init__(
        self,
        mode: str,
        *,
        seed: Any = 0,
        clock_base: float = 0.0,
        tick: float = DEFAULT_TICK,
        recorded_events: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> None:
        if mode not in ("record", "replay"):
            raise ValueError(f"unknown environment mode: {mode!r}")
        self.mode = mode
        self.seed = seed
        self.clock_base = float(clock_base)
        self.tick = float(tick)
        self._rng = _random.Random(seed)
        self._now_calls = 0
        self._monotonic_calls = 0
        # Record mode: events appended as they happen (unhashed).
        # Replay mode: the recorded events being consumed.
        self._recorded: list[dict[str, Any]] = [
            copy.deepcopy(dict(event)) for event in (recorded_events or [])
        ]
        self._events: list[dict[str, Any]] = []
        self._pointer = 0
        self.divergence: Optional[DivergenceError] = None

    # -- constructors -------------------------------------------------------

    @classmethod
    def recording(
        cls, *, seed: Any = 0, clock_base: float = 0.0, tick: float = DEFAULT_TICK
    ) -> "Environment":
        return cls("record", seed=seed, clock_base=clock_base, tick=tick)

    @classmethod
    def replaying(cls, recorded_events: Sequence[Mapping[str, Any]]) -> "Environment":
        return cls("replay", recorded_events=recorded_events)

    # -- introspection --------------------------------------------------------

    @property
    def events(self) -> list[dict[str, Any]]:
        """Events recorded so far (record mode; unhashed, no ``seq`` yet)."""
        return copy.deepcopy(self._events)

    @property
    def events_checked(self) -> int:
        """Recorded events matched so far (replay mode)."""
        return self._pointer

    @property
    def next_recorded(self) -> Optional[dict[str, Any]]:
        """Next unconsumed recorded event, or ``None`` at end of recording."""
        if self._pointer < len(self._recorded):
            return copy.deepcopy(self._recorded[self._pointer])
        return None

    # -- clock ----------------------------------------------------------------

    def now(self) -> float:
        """Wall-clock seconds (epoch), recorded/replayed."""
        if self.mode == "record":
            value = self.clock_base + self._now_calls * self.tick
            self._now_calls += 1
            self._append("clock", "now", {"value": value})
            return value
        event = self._consume("clock", "now", {})
        return float(event["data"]["value"])

    def monotonic(self) -> float:
        """Monotonic seconds from an arbitrary origin, recorded/replayed."""
        if self.mode == "record":
            value = self._monotonic_calls * self.tick
            self._monotonic_calls += 1
            self._append("clock", "monotonic", {"value": value})
            return value
        event = self._consume("clock", "monotonic", {})
        return float(event["data"]["value"])

    # -- randomness -------------------------------------------------------------

    def random(self) -> float:
        """Float in [0.0, 1.0) from the seeded stream, recorded/replayed."""
        if self.mode == "record":
            value = self._rng.random()
            self._append("random", "random", {"value": value})
            return value
        event = self._consume("random", "random", {})
        return float(event["data"]["value"])

    def randint(self, a: int, b: int) -> int:
        """Int in [a, b] inclusive, recorded/replayed.

        Replaying with different bounds than recorded is a divergence.
        """
        if a > b:
            raise ValueError(f"empty range for randint({a!r}, {b!r})")
        if self.mode == "record":
            value = self._rng.randint(a, b)
            self._append("random", "randint", {"a": a, "b": b, "value": value})
            return value
        event = self._consume("random", "randint", {"a": a, "b": b})
        return int(event["data"]["value"])

    def choice(self, seq: Sequence[Any]) -> Any:
        """Pick one element of ``seq``; options must be JSON-able.

        Replaying with different options than recorded is a divergence.
        """
        options = list(seq)
        if not options:
            raise IndexError("Cannot choose from an empty sequence")
        _require_jsonable(options, "choice options")
        if self.mode == "record":
            index = self._rng.randrange(len(options))
            value = options[index]
            self._append(
                "random",
                "choice",
                {"options": copy.deepcopy(options), "index": index, "value": copy.deepcopy(value)},
            )
            return value
        event = self._consume("random", "choice", {"options": options})
        return copy.deepcopy(event["data"]["value"])

    def uuid4(self) -> str:
        """A version-4 UUID as a string, recorded/replayed."""
        if self.mode == "record":
            raw = bytearray(self._rng.getrandbits(128).to_bytes(16, "big"))
            raw[6] = (raw[6] & 0x0F) | 0x40  # version 4
            raw[8] = (raw[8] & 0x3F) | 0x80  # variant 10xx
            value = str(_uuid.UUID(bytes=bytes(raw)))
            self._append("uuid", "uuid4", {"value": value})
            return value
        event = self._consume("uuid", "uuid4", {})
        return str(event["data"]["value"])

    # -- downstream + log -------------------------------------------------------

    def downstream(
        self, name: str, payload: Any, fn: Callable[[Any], Any]
    ) -> Any:
        """Call a downstream service through the capsule.

        Record mode: ``fn(payload)`` runs; ``payload`` and its JSON-able
        result are recorded.  Replay mode: ``fn`` is *not* called; the
        recorded result is returned.  A different ``name`` or ``payload``
        than recorded (or calling out of order) is a divergence.
        """
        _require_jsonable(payload, f"downstream {name!r} payload")
        if self.mode == "record":
            result = fn(copy.deepcopy(payload))
            _require_jsonable(result, f"downstream {name!r} result")
            self._append(
                "downstream",
                name,
                {"payload": copy.deepcopy(payload), "result": copy.deepcopy(result)},
            )
            return result
        event = self._consume("downstream", name, {"payload": payload})
        return copy.deepcopy(event["data"]["result"])

    def log(self, message: Any) -> None:
        """Record a log line as an event (replay must log identically)."""
        text = str(message)
        if self.mode == "record":
            self._append("log", "log", {"message": text})
            return
        self._consume("log", "log", {"message": text})

    # -- internals ----------------------------------------------------------------

    def _append(self, kind: str, name: str, data: Mapping[str, Any]) -> None:
        self._events.append(
            {"kind": kind, "name": name, "data": copy.deepcopy(dict(data))}
        )

    def _consume(
        self, kind: str, name: str, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Match one replay call against the next recorded event.

        ``params`` are the call parameters that must equal the recorded
        ``data`` subset (e.g. randint bounds, downstream payload); the
        recorded value fields are returned to the caller.
        """
        if self.divergence is not None:
            raise self.divergence
        seq = self._pointer
        actual = {"seq": seq, "kind": kind, "name": name, "data": copy.deepcopy(dict(params))}
        expected = self.next_recorded
        if expected is None or expected["kind"] == "response":
            # Extra call: recording ended (the response event is terminal
            # and never consumed by a shim).
            self.divergence = DivergenceError(
                seq,
                expected,
                actual,
                message=(
                    f"replay diverged at seq {seq}: extra {kind}/{name} call "
                    f"with no recorded event"
                ),
            )
            raise self.divergence
        recorded_params = {
            key: expected["data"].get(key) for key in params
        }
        if (
            expected["kind"] != kind
            or expected["name"] != name
            or canonical_json(recorded_params) != canonical_json(dict(params))
        ):
            self.divergence = DivergenceError(seq, expected, actual)
            raise self.divergence
        self._pointer += 1
        return expected


def _require_jsonable(value: Any, label: str) -> None:
    try:
        canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{label} must be JSON-able: {exc}") from exc
