"""Replay Protocol reference implementation.

Deterministic backend: every request recorded as a replayable capsule
(inputs, clock, randomness, downstream responses); bugs reproduced
exactly by replay.  See CONTRACT.md for the capsule format.
"""

from .capsule import (
    EVENT_KINDS,
    FORMAT,
    GENESIS_HASH,
    Capsule,
    DivergenceError,
    IntegrityError,
    canonical_json,
    compute_event_hash,
)
from .middleware import RecorderMiddleware, ReplayResult, record_callable, replay_capsule
from .shims import Environment

__version__ = "0.1.0"

__all__ = [
    "EVENT_KINDS",
    "FORMAT",
    "GENESIS_HASH",
    "Capsule",
    "DivergenceError",
    "Environment",
    "IntegrityError",
    "RecorderMiddleware",
    "ReplayResult",
    "canonical_json",
    "compute_event_hash",
    "record_callable",
    "replay_capsule",
    "__version__",
]
