"""Command-line interface for inspecting Replay Protocol capsules.

This module is deliberately self-contained: it implements canonical JSON
and hash-chain verification itself and does not import ``replay.capsule``
(which is developed in parallel).  A capsule can therefore be verified
with nothing but this file and the standard library.

Exit codes (see SPEC.md, section 10):

* ``0`` -- success (for ``verify``: the capsule is intact)
* ``2`` -- integrity failure (hash chain, event count, or head hash
  does not match the recorded events)
* ``1`` -- usage, I/O, JSON parse, or capsule-format error
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

FORMAT = "replay-capsule/1"

EVENT_KINDS = ("clock", "random", "uuid", "downstream", "log", "response")

# The hash chain starts from the empty string: the first event's hash is
# sha256("" + canonical_json(event_without_hash)).  See SPEC.md 5.3.
GENESIS_HASH = ""

# Lenient-reader tolerance: some early recorders seeded the chain with a
# 64-zero hash instead of the empty string.  Verification accepts that
# seed too, so capsules from either recorder verify; SPEC.md defines the
# empty string as the canonical seed for new recorders.
_ALTERNATE_GENESIS_HASHES = ("0" * 64,)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INTEGRITY = 2


def canonical_json(obj: Any) -> str:
    """Serialise *obj* as canonical JSON per SPEC.md section 5.2."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def event_hash(prev_hash: str, event: dict) -> str:
    """Hash of one event chained to *prev_hash* (SPEC.md section 5.3).

    ``event`` may include its ``hash`` field; it is excluded from the
    hashed material.
    """
    material = {k: v for k, v in event.items() if k != "hash"}
    payload = prev_hash + canonical_json(material)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CapsuleFormatError(ValueError):
    """The document is not a well-formed replay-capsule/1 document."""


def load_capsule(path: str) -> dict:
    """Read and minimally validate a capsule file.

    Raises ``OSError`` for I/O problems and ``CapsuleFormatError`` for
    JSON or structural problems.  Integrity (hash chain) is *not*
    checked here; see :func:`check_integrity`.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        capsule = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CapsuleFormatError(f"invalid JSON: {exc}") from exc
    validate_structure(capsule)
    return capsule


def validate_structure(capsule: Any) -> None:
    """Raise :class:`CapsuleFormatError` if *capsule* is malformed."""
    if not isinstance(capsule, dict):
        raise CapsuleFormatError("capsule is not a JSON object")
    fmt = capsule.get("format")
    if fmt != FORMAT:
        raise CapsuleFormatError(
            f"unsupported format {fmt!r}; expected {FORMAT!r}"
        )
    for field in ("id", "created_at", "request", "events", "response",
                  "integrity"):
        if field not in capsule:
            raise CapsuleFormatError(f"missing required field {field!r}")
    if not isinstance(capsule["request"], dict):
        raise CapsuleFormatError("'request' is not an object")
    if not isinstance(capsule["response"], dict):
        raise CapsuleFormatError("'response' is not an object")
    if not isinstance(capsule["integrity"], dict):
        raise CapsuleFormatError("'integrity' is not an object")
    for field in ("head_hash", "event_count"):
        if field not in capsule["integrity"]:
            raise CapsuleFormatError(f"missing integrity field {field!r}")
    events = capsule["events"]
    if not isinstance(events, list):
        raise CapsuleFormatError("'events' is not a list")
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise CapsuleFormatError(f"event {index} is not an object")
        for field in ("seq", "kind", "name", "data", "hash"):
            if field not in event:
                raise CapsuleFormatError(
                    f"event {index} is missing field {field!r}"
                )
        if not isinstance(event["seq"], int) or isinstance(
            event["seq"], bool
        ):
            raise CapsuleFormatError(f"event {index} has non-integer 'seq'")
        if not isinstance(event["kind"], str):
            raise CapsuleFormatError(f"event {index} has non-string 'kind'")
        if not isinstance(event["name"], str):
            raise CapsuleFormatError(f"event {index} has non-string 'name'")
        if not isinstance(event["hash"], str):
            raise CapsuleFormatError(f"event {index} has non-string 'hash'")


def check_integrity(capsule: dict) -> list[str]:
    """Return a list of integrity problems; empty means intact.

    Checks, in order: sequence numbers are 0..n-1 in order, every
    event hash matches the chain, ``integrity.event_count`` matches,
    and ``integrity.head_hash`` equals the last event's hash (or the
    genesis hash for an empty event list).
    """
    events = capsule["events"]
    problems: list[str] = []

    for index, event in enumerate(events):
        if event["seq"] != index:
            problems.append(
                f"event at position {index} has seq {event['seq']}, "
                f"expected {index}"
            )
            break

    # Find a genesis seed that reproduces the first event's hash, then
    # walk the whole chain with it.  If none matches, the first event
    # itself is the point of failure.
    seeds = (GENESIS_HASH,) + _ALTERNATE_GENESIS_HASHES
    prev_hash = None
    if events:
        for seed in seeds:
            if event_hash(seed, events[0]) == events[0]["hash"]:
                prev_hash = seed
                break
        if prev_hash is None:
            problems.append(
                f"hash mismatch at seq {events[0]['seq']}: recorded "
                f"{events[0]['hash']}, recomputed "
                f"{event_hash(GENESIS_HASH, events[0])}"
            )
            prev_hash = events[0]["hash"]
            remaining = events[1:]
        else:
            remaining = events
        for event in remaining:
            recomputed = event_hash(prev_hash, event)
            if recomputed != event["hash"]:
                problems.append(
                    f"hash mismatch at seq {event['seq']}: recorded "
                    f"{event['hash']}, recomputed {recomputed}"
                )
                break
            prev_hash = event["hash"]
    else:
        prev_hash = GENESIS_HASH

    integrity = capsule["integrity"]
    if integrity["event_count"] != len(events):
        problems.append(
            f"event_count mismatch: integrity says "
            f"{integrity['event_count']}, capsule has {len(events)} events"
        )
    expected_head = events[-1]["hash"] if events else GENESIS_HASH
    if integrity["head_hash"] != expected_head:
        problems.append(
            f"head_hash mismatch: integrity says "
            f"{integrity['head_hash']}, last event hash is {expected_head}"
        )
    return problems


def _cmd_verify(path: str) -> int:
    capsule = load_capsule(path)
    problems = check_integrity(capsule)
    if problems:
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        return EXIT_INTEGRITY
    print(
        f"OK: capsule {capsule['id']} intact "
        f"({len(capsule['events'])} events, "
        f"head {capsule['integrity']['head_hash'][:12]}...)"
    )
    return EXIT_OK


def _cmd_inspect(path: str) -> int:
    capsule = load_capsule(path)
    request = capsule["request"]
    response = capsule["response"]
    counts = Counter(event["kind"] for event in capsule["events"])
    problems = check_integrity(capsule)

    print(f"id: {capsule['id']}")
    print(f"format: {capsule['format']}")
    print(f"created_at: {capsule['created_at']}")
    method = request.get("method", "?")
    req_path = request.get("path", "?")
    print(f"request: {method} {req_path}")
    print(f"events: {len(capsule['events'])}")
    for kind in sorted(counts):
        print(f"  {kind}: {counts[kind]}")
    print(f"response_status: {response.get('status', '?')}")
    if problems:
        print("integrity: FAILED")
        for problem in problems:
            print(f"  {problem}")
    else:
        print("integrity: ok")
    return EXIT_OK


def _cmd_timeline(path: str) -> int:
    capsule = load_capsule(path)
    for event in capsule["events"]:
        print(f"{event['seq']}\t{event['kind']}\t{event['name']}")
    return EXIT_OK


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that exits 1 (not argparse's default 2) on error.

    Exit code 2 is reserved for integrity failures.
    """

    def error(self, message: str) -> None:  # noqa: D102 - argparse hook
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_ERROR)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="replay",
        description="Verify and inspect Replay Protocol capsules.",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="command")

    verify = subparsers.add_parser(
        "verify", help="check capsule integrity (exit 0 intact, 2 tampered)"
    )
    verify.add_argument("capsule", help="path to a capsule JSON file")

    inspect = subparsers.add_parser(
        "inspect", help="print a summary of a capsule"
    )
    inspect.add_argument("capsule", help="path to a capsule JSON file")

    timeline = subparsers.add_parser(
        "timeline", help="print events as seq/kind/name, one per line"
    )
    timeline.add_argument("capsule", help="path to a capsule JSON file")

    return parser


_COMMANDS = {
    "verify": _cmd_verify,
    "inspect": _cmd_inspect,
    "timeline": _cmd_timeline,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_usage(sys.stderr)
        print("replay: error: a subcommand is required", file=sys.stderr)
        return EXIT_ERROR
    try:
        return _COMMANDS[args.command](args.capsule)
    except CapsuleFormatError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: cannot read {args.capsule}: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
