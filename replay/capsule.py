"""Capsule format for the Replay Protocol (``replay-capsule/1``).

A capsule is a JSON document recording one request/response exchange plus
every nondeterministic event the handler consumed while producing it:

.. code-block:: json

    {
      "format": "replay-capsule/1",
      "id": "cap-<16 hex chars>",
      "created_at": "2023-11-14T22:13:20+00:00",
      "request":  {"method": "GET", "path": "/x", "headers": {},
                   "body_b64": ""},
      "events":   [{"seq": 0, "kind": "clock", "name": "now",
                    "data": {"value": 1700000000.0}, "hash": "<sha256>"}],
      "response": {"status": 200, "headers": {}, "body_b64": "b2s="},
      "integrity": {"head_hash": "<sha256 of last event>",
                    "event_count": 1}
    }

Event kinds: ``clock``, ``random``, ``uuid``, ``downstream``, ``log`` and
``response`` (the final event, mirroring the top-level ``response``).

Integrity is a hash chain: each event's ``hash`` is
``sha256(prev_hash + canonical_json(event_without_hash))`` encoded as UTF-8,
where ``prev_hash`` for the first event is the empty string
(:data:`GENESIS_HASH`).  ``integrity.head_hash`` is the last event's hash
(or :data:`GENESIS_HASH` when there are no events) and
``integrity.event_count`` is ``len(events)``.

Canonical JSON is ``json.dumps`` with ``sort_keys=True``,
``separators=(",", ":")`` and ``ensure_ascii=False`` (per CONTRACT.md).
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

FORMAT = "replay-capsule/1"
GENESIS_HASH = ""
EVENT_KINDS = frozenset(
    {"clock", "random", "uuid", "downstream", "log", "response"}
)


class IntegrityError(ValueError):
    """A capsule failed structural or hash-chain verification."""


class DivergenceError(Exception):
    """Replay diverged from the recorded capsule at ``seq``.

    ``expected`` is the recorded event (or ``None`` when the handler made
    a call beyond the end of the recording) and ``actual`` is a descriptor
    of what the handler actually did (``{"seq", "kind", "name", "data"}``,
    or ``None`` when a recorded call was never made).
    """

    def __init__(
        self,
        seq: int,
        expected: Optional[Mapping[str, Any]],
        actual: Optional[Mapping[str, Any]],
        message: Optional[str] = None,
    ) -> None:
        self.seq = seq
        self.expected = copy.deepcopy(dict(expected)) if expected else None
        self.actual = copy.deepcopy(dict(actual)) if actual else None
        if message is None:
            message = self._describe()
        super().__init__(message)

    def _describe(self) -> str:
        def label(event: Optional[Mapping[str, Any]]) -> str:
            if event is None:
                return "<none>"
            return f"{event.get('kind')}/{event.get('name')} {event.get('data')!r}"

        return (
            f"replay diverged at seq {self.seq}: "
            f"expected {label(self.expected)}, got {label(self.actual)}"
        )


def canonical_json(value: Any) -> str:
    """Serialize ``value`` as canonical JSON (see module docstring).

    Raises ``TypeError``/``ValueError`` if ``value`` is not JSON-able.
    """
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def compute_event_hash(prev_hash: str, event_without_hash: Mapping[str, Any]) -> str:
    """Hash one event into the chain: sha256(prev_hash + canonical_json)."""
    payload = prev_hash + canonical_json(dict(event_without_hash))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def seal_events(raw_events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Assign seq numbers and hash-chain ``raw_events`` (kind/name/data)."""
    sealed: list[dict[str, Any]] = []
    prev_hash = GENESIS_HASH
    for seq, raw in enumerate(raw_events):
        event = {
            "seq": seq,
            "kind": raw["kind"],
            "name": raw["name"],
            "data": copy.deepcopy(raw["data"]),
        }
        event["hash"] = compute_event_hash(prev_hash, event)
        prev_hash = event["hash"]
        sealed.append(event)
    return sealed


def body_to_b64(body: bytes) -> str:
    return base64.b64encode(body).decode("ascii")


def body_from_b64(body_b64: str) -> bytes:
    return base64.b64decode(body_b64.encode("ascii"), validate=True)


@dataclass
class Capsule:
    """One recorded request/response exchange (``replay-capsule/1``)."""

    id: str
    created_at: str
    request: dict[str, Any]
    events: list[dict[str, Any]]
    response: dict[str, Any]
    integrity: dict[str, Any]
    format: str = field(default=FORMAT)

    # -- construction -----------------------------------------------------

    @classmethod
    def build(
        cls,
        *,
        capsule_id: str,
        created_at: str,
        request: Mapping[str, Any],
        raw_events: Iterable[Mapping[str, Any]],
        response: Mapping[str, Any],
    ) -> "Capsule":
        """Build a sealed capsule from unhashed ``raw_events``."""
        events = seal_events(raw_events)
        head_hash = events[-1]["hash"] if events else GENESIS_HASH
        return cls(
            id=capsule_id,
            created_at=created_at,
            request=copy.deepcopy(dict(request)),
            events=events,
            response=copy.deepcopy(dict(response)),
            integrity={"head_hash": head_hash, "event_count": len(events)},
        )

    # -- serialization ----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "id": self.id,
            "created_at": self.created_at,
            "request": copy.deepcopy(self.request),
            "events": copy.deepcopy(self.events),
            "response": copy.deepcopy(self.response),
            "integrity": copy.deepcopy(self.integrity),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Capsule":
        if not isinstance(data, Mapping):
            raise IntegrityError(f"capsule must be an object, got {type(data).__name__}")
        fmt = data.get("format")
        if fmt != FORMAT:
            raise IntegrityError(f"unsupported capsule format: {fmt!r}")
        missing = [
            key
            for key in ("id", "created_at", "request", "events", "response", "integrity")
            if key not in data
        ]
        if missing:
            raise IntegrityError(f"capsule missing fields: {', '.join(missing)}")
        if not isinstance(data["events"], list):
            raise IntegrityError("capsule events must be a list")
        for key in ("request", "response", "integrity"):
            if not isinstance(data[key], Mapping):
                raise IntegrityError(f"capsule {key} must be an object")
        return cls(
            id=data["id"],
            created_at=data["created_at"],
            request=copy.deepcopy(dict(data["request"])),
            events=copy.deepcopy(list(data["events"])),
            response=copy.deepcopy(dict(data["response"])),
            integrity=copy.deepcopy(dict(data["integrity"])),
            format=fmt,
        )

    def to_json(self) -> str:
        """Canonical JSON serialization of the capsule."""
        return canonical_json(self.to_dict())

    @classmethod
    def from_json(cls, text: str) -> "Capsule":
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise IntegrityError(f"capsule is not valid JSON: {exc}") from exc
        return cls.from_dict(data)

    # -- integrity ----------------------------------------------------------

    def verify_integrity(self) -> None:
        """Verify structure and the hash chain; raise :class:`IntegrityError`.

        Checks: format, request/response shape, contiguous ``seq`` from 0,
        known event kinds, every event hash, and the ``integrity`` block
        (head hash + event count).  Returns ``None`` on success.
        """
        if self.format != FORMAT:
            raise IntegrityError(f"unsupported capsule format: {self.format!r}")
        self._verify_message_shape("request", self.request, ("method", "path", "headers", "body_b64"))
        self._verify_message_shape("response", self.response, ("status", "headers", "body_b64"))
        if not isinstance(self.events, list):
            raise IntegrityError("capsule events must be a list")

        prev_hash = GENESIS_HASH
        for seq, event in enumerate(self.events):
            if not isinstance(event, Mapping):
                raise IntegrityError(f"event {seq} must be an object")
            for key in ("seq", "kind", "name", "data", "hash"):
                if key not in event:
                    raise IntegrityError(f"event {seq} missing {key!r}")
            if event["seq"] != seq:
                raise IntegrityError(
                    f"event seq out of order: expected {seq}, got {event['seq']!r}"
                )
            if event["kind"] not in EVENT_KINDS:
                raise IntegrityError(f"event {seq} has unknown kind {event['kind']!r}")
            if not isinstance(event["name"], str):
                raise IntegrityError(f"event {seq} name must be a string")
            if not isinstance(event["data"], Mapping):
                raise IntegrityError(f"event {seq} data must be an object")
            unsigned = {k: event[k] for k in ("seq", "kind", "name", "data")}
            try:
                expected_hash = compute_event_hash(prev_hash, unsigned)
            except (TypeError, ValueError) as exc:
                raise IntegrityError(f"event {seq} is not JSON-able: {exc}") from exc
            if event["hash"] != expected_hash:
                raise IntegrityError(
                    f"event {seq} hash mismatch: recorded {event['hash']!r}, "
                    f"computed {expected_hash!r}"
                )
            prev_hash = event["hash"]

        if not isinstance(self.integrity, Mapping):
            raise IntegrityError("capsule integrity must be an object")
        if self.integrity.get("event_count") != len(self.events):
            raise IntegrityError(
                f"integrity event_count mismatch: recorded "
                f"{self.integrity.get('event_count')!r}, actual {len(self.events)}"
            )
        if self.integrity.get("head_hash") != prev_hash:
            raise IntegrityError(
                f"integrity head_hash mismatch: recorded "
                f"{self.integrity.get('head_hash')!r}, computed {prev_hash!r}"
            )

    @staticmethod
    def _verify_message_shape(
        label: str, message: Any, required: tuple[str, ...]
    ) -> None:
        if not isinstance(message, Mapping):
            raise IntegrityError(f"capsule {label} must be an object")
        for key in required:
            if key not in message:
                raise IntegrityError(f"capsule {label} missing {key!r}")
        if not isinstance(message["headers"], Mapping):
            raise IntegrityError(f"capsule {label} headers must be an object")
        body_b64 = message["body_b64"]
        if not isinstance(body_b64, str):
            raise IntegrityError(f"capsule {label} body_b64 must be a string")
        try:
            body_from_b64(body_b64)
        except (ValueError, TypeError) as exc:
            raise IntegrityError(f"capsule {label} body_b64 is not base64") from exc
