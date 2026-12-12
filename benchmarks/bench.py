#!/usr/bin/env python3
"""Benchmarks for the Replay Protocol core (slice A).

Measures, against the real ``replay`` core package:

1. **Recording overhead** -- median microseconds per request for a bare
   handler vs. the same handler wrapped by the recorder.
2. **Capsule size** -- canonical-JSON byte size of capsules for a few
   scenarios (trivial, seeded-bug, large body, many events).
3. **Replay fidelity** -- seeded bug scenarios are recorded, then
   replayed; fidelity is the fraction whose replayed response is
   byte-identical to the recorded response.  The headline scenario is
   a discount bug that depends on randomness, the wall clock, a UUID,
   and a downstream price that changes on every live call -- exactly
   the kind of failure that cannot be reproduced by re-sending the
   request, and that a capsule must reproduce exactly.

Results are written to ``benchmarks/results.json``.

The core is imported lazily (inside :func:`load_core`) so this file
can be read, linted, and run in a checkout where slice A has not
landed yet: in that case it prints a clear skip message and exits 2
without writing results.

Because slice A is developed in parallel, the exact recorder/replayer
API is discovered through a small adapter (:class:`CoreAdapter`) that
tries the plausible shapes -- plain callable ``handler(request) ->
response``, ``handler(method, path, headers, body) -> tuple``, and
WSGI -- and the plausible constructor/call patterns for
``Recorder``/``Replayer``.  Once slice A merges, the adapter path that
matches should be pinned and the others deleted.
"""

from __future__ import annotations

import argparse
import base64
import importlib
import io
import json
import random
import statistics
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

RESULTS_PATH = Path(__file__).resolve().parent / "results.json"

# Submodules that constitute the slice-A core.  ``replay.cli`` (slice B)
# deliberately does not count: its presence alone means "core absent".
_CORE_MODULES = ("capsule", "recorder", "replayer", "middleware",
                 "shims", "core", "downstream")


class CoreAbsent(Exception):
    """The slice-A core package is not present in this checkout."""


class CoreUnrecognised(Exception):
    """Core modules exist but no known recorder/replayer API matched."""


def canonical_json(obj: Any) -> str:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


# --------------------------------------------------------------------------
# Core discovery (lazy import)
# --------------------------------------------------------------------------

def load_core() -> dict[str, Any]:
    """Import the slice-A core lazily; raise CoreAbsent if not present."""
    namespace: dict[str, Any] = {}
    found_modules = []
    for name in _CORE_MODULES:
        try:
            module = importlib.import_module(f"replay.{name}")
        except ImportError:
            continue
        found_modules.append(name)
        for attr in dir(module):
            if not attr.startswith("_"):
                namespace.setdefault(attr, getattr(module, attr))
    try:
        package = importlib.import_module("replay")
    except ImportError as exc:  # pragma: no cover - package always exists
        raise CoreAbsent(str(exc)) from exc
    for attr in dir(package):
        if not attr.startswith("_"):
            namespace.setdefault(attr, getattr(package, attr))

    has_recorder = any(
        key in namespace
        for key in ("Recorder", "CapsuleRecorder", "RecordingMiddleware",
                    "record")
    )
    if not found_modules and not has_recorder:
        raise CoreAbsent(
            "replay core (slice A) not present: none of "
            + ", ".join(f"replay.{m}" for m in _CORE_MODULES)
            + " could be imported"
        )
    namespace["_modules"] = found_modules
    return namespace


# --------------------------------------------------------------------------
# Handler shapes
#
# Scenario logic is written once as ``logic() -> (status, payload_dict)``
# and adapted to whichever handler shape the core expects.
# --------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _body_bytes(payload: dict) -> bytes:
    return canonical_json(payload).encode("utf-8")


def shape_handler(logic: Callable[[], tuple[int, dict]], shape: str):
    """Adapt scenario logic to a handler of the given shape."""
    if shape == "dict":
        def handler(request: dict) -> dict:
            status, payload = logic()
            return {
                "status": status,
                "headers": {"content-type": "application/json"},
                "body_b64": _b64(_body_bytes(payload)),
            }
        return handler
    if shape == "tuple":
        def handler(method, path, headers, body):
            status, payload = logic()
            return status, {"content-type": "application/json"}, \
                _body_bytes(payload)
        return handler
    if shape == "wsgi":
        def handler(environ, start_response):
            status, payload = logic()
            body = _body_bytes(payload)
            start_response(
                f"{status} OK",
                [("Content-Type", "application/json"),
                 ("Content-Length", str(len(body)))],
            )
            return [body]
        return handler
    raise ValueError(f"unknown handler shape {shape!r}")


def make_request(shape: str, body: bytes = b"") -> tuple:
    """Positional arguments to invoke a handler of the given shape."""
    if shape == "dict":
        return ({
            "method": "POST",
            "path": "/checkout",
            "headers": {"content-type": "application/json"},
            "body_b64": _b64(body),
        },)
    if shape == "tuple":
        return ("POST", "/checkout",
                {"content-type": "application/json"}, body)
    if shape == "wsgi":
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/checkout",
            "QUERY_STRING": "",
            "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
            "wsgi.errors": io.StringIO(),
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http",
            "wsgi.multithread": False,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
            "SERVER_NAME": "bench",
            "SERVER_PORT": "80",
        }
        captured: dict[str, Any] = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = headers

        return (environ, start_response)
    raise ValueError(f"unknown handler shape {shape!r}")


def normalise_response(result: Any) -> tuple[int, bytes] | None:
    """Extract (status, body_bytes) from any plausible response shape."""
    if result is None or isinstance(result, bool):
        return None
    # (response, capsule) or (capsule, response) pairs are unwrapped by
    # the caller before this point; a 3-tuple is a tuple-handler reply.
    if isinstance(result, dict):
        status = result.get("status")
        if status is None:
            return None
        if "body_b64" in result:
            return int(status), base64.b64decode(result["body_b64"])
        body = result.get("body", b"")
        if isinstance(body, str):
            body = body.encode("utf-8")
        return int(status), body
    if isinstance(result, (list, tuple)):
        if len(result) == 3 and isinstance(result[0], int):
            body = result[2]
            if isinstance(body, str):
                body = body.encode("utf-8")
            return int(result[0]), body
        # WSGI body iterable.
        try:
            body = b"".join(
                chunk if isinstance(chunk, bytes)
                else str(chunk).encode("utf-8")
                for chunk in result
            )
        except TypeError:
            return None
        return 200, body
    status = getattr(result, "status", None)
    if status is not None:
        body = getattr(result, "body", b"") or b""
        if isinstance(body, str):
            body = body.encode("utf-8")
        return int(status), body
    return None


def extract_capsule(result: Any, wrapper: Any) -> dict | None:
    """Find a capsule dict in a recorder return value or on the wrapper."""
    candidates = []
    if isinstance(result, (list, tuple)):
        candidates.extend(result)
    candidates.append(result)
    for attr in ("capsule", "last_capsule", "capsules"):
        value = getattr(wrapper, attr, None)
        if isinstance(value, list) and value:
            candidates.append(value[-1])
        elif value is not None:
            candidates.append(value)
    for candidate in candidates:
        if isinstance(candidate, dict) and \
                candidate.get("format") == "replay-capsule/1":
            return candidate
        # Capsule objects with a serialisation method.
        for method in ("to_dict", "as_dict", "dict"):
            fn = getattr(candidate, method, None)
            if callable(fn):
                try:
                    as_dict = fn()
                except Exception:
                    continue
                if isinstance(as_dict, dict) and \
                        as_dict.get("format") == "replay-capsule/1":
                    return as_dict
    return None


# --------------------------------------------------------------------------
# Adapter over the slice-A recorder/replayer API
# --------------------------------------------------------------------------

class CoreAdapter:
    """Wraps the discovered core API in record/replay operations."""

    def __init__(self, core: dict[str, Any]):
        self.core = core
        self.shape: str | None = None
        self._wrap_factory: Callable | None = None
        self._replay_fn: Callable | None = None

    # -- downstream hook -------------------------------------------------
    def downstream(self, name: str, fetch: Callable[[], Any]) -> Any:
        """Call a downstream dependency through the core hook if present.

        Falls back to calling ``fetch`` directly (the call is then
        invisible to the capsule, and fidelity results will show it).
        """
        helper = None
        for key in ("downstream", "call_downstream", "record_downstream"):
            candidate = self.core.get(key)
            if callable(candidate):
                helper = candidate
                break
        if helper is None:
            return fetch()
        try:
            return helper(name, fetch)
        except TypeError:
            return helper(name, fetch())

    # -- recording -------------------------------------------------------
    def _wrap_candidates(self, handler):
        core = self.core
        recorder_cls = next(
            (core[k] for k in ("Recorder", "CapsuleRecorder",
                               "RecordingMiddleware") if k in core),
            None,
        )
        if recorder_cls is not None:
            yield lambda: recorder_cls(handler)
            yield lambda: recorder_cls().wrap(handler)
            yield lambda: recorder_cls().middleware(handler)
        if callable(core.get("record")):
            yield lambda: core["record"](handler)

    def record(self, logic, body: bytes = b""):
        """Record one execution; return (capsule, (status, body_bytes))."""
        if self.shape is not None:
            return self._record_with(self.shape, self._wrap_factory,
                                     logic, body)
        errors = []
        for shape in ("dict", "tuple", "wsgi"):
            handler = shape_handler(logic, shape)
            for factory in self._wrap_candidates(handler):
                try:
                    wrapper = factory()
                except Exception as exc:  # wrong constructor shape
                    errors.append(f"{shape}: wrap: {exc!r}")
                    continue
                try:
                    result = wrapper(*make_request(shape, body))
                except Exception as exc:
                    errors.append(f"{shape}: call: {exc!r}")
                    continue
                capsule = extract_capsule(result, wrapper)
                response = normalise_response(
                    result[0] if isinstance(result, tuple)
                    and len(result) == 2 else result
                )
                if capsule is not None and response is not None:
                    self.shape = shape
                    # Remember how to wrap future handlers the same way.
                    self._wrap_factory = factory
                    return capsule, response
                errors.append(
                    f"{shape}: no capsule/response in result {result!r:.120}"
                )
        raise CoreUnrecognised(
            "could not record through any known API shape; attempts: "
            + "; ".join(errors[:8])
        )

    def _record_with(self, shape, factory, logic, body):
        handler = shape_handler(logic, shape)
        # The remembered factory closes over the *probe* handler, so
        # rebuild an equivalent wrapper around this handler instead.
        wrapper = self._rewrap(handler)
        result = wrapper(*make_request(shape, body))
        capsule = extract_capsule(result, wrapper)
        response = normalise_response(
            result[0] if isinstance(result, tuple) and len(result) == 2
            else result
        )
        if capsule is None or response is None:
            raise CoreUnrecognised(
                f"recording via shape {shape!r} stopped yielding a "
                f"capsule/response: {result!r:.200}"
            )
        return capsule, response

    def _rewrap(self, handler):
        core = self.core
        recorder_cls = next(
            (core[k] for k in ("Recorder", "CapsuleRecorder",
                               "RecordingMiddleware") if k in core),
            None,
        )
        if recorder_cls is not None:
            for make in (lambda: recorder_cls(handler),
                         lambda: recorder_cls().wrap(handler),
                         lambda: recorder_cls().middleware(handler)):
                try:
                    wrapper = make()
                except Exception:
                    continue
                if callable(wrapper):
                    return wrapper
        if callable(core.get("record")):
            return core["record"](handler)
        raise CoreUnrecognised("no recorder constructor available")

    def wrapped_handler(self, logic):
        """A recorder-wrapped handler for overhead measurement."""
        if self.shape is None:
            # Probe once with the trivial scenario to lock the shape.
            self.record(lambda: (200, {"ok": True}))
        return self._rewrap(shape_handler(logic, self.shape))

    # -- replay ----------------------------------------------------------
    def replay(self, capsule: dict, logic) -> tuple[int, bytes]:
        """Replay *capsule* against fresh scenario logic."""
        handler = shape_handler(logic, self.shape or "dict")
        core = self.core
        replayer_cls = next(
            (core[k] for k in ("Replayer", "CapsuleReplayer",
                               "ReplayMiddleware") if k in core),
            None,
        )
        attempts: list[Callable[[], Any]] = []
        if replayer_cls is not None:
            attempts += [
                lambda: replayer_cls(capsule).replay(handler),
                lambda: replayer_cls(capsule)(handler),
                lambda: replayer_cls(handler, capsule)(),
                lambda: replayer_cls(handler, capsule).replay(),
                lambda: replayer_cls().replay(capsule, handler),
                lambda: replayer_cls(capsule, handler)(),
            ]
        for key in ("replay_capsule", "replay"):
            fn = core.get(key)
            if callable(fn):
                attempts += [
                    lambda fn=fn: fn(capsule, handler),
                    lambda fn=fn: fn(handler, capsule),
                ]
        errors = []
        for attempt in attempts:
            try:
                result = attempt()
            except TypeError as exc:
                errors.append(repr(exc))
                continue
            # A divergence report object/dict is a real answer, not a
            # signature mismatch: surface it as a failed reproduction.
            response = normalise_response(
                result[0] if isinstance(result, tuple)
                and len(result) == 2 else result
            )
            if response is not None:
                return response
            if isinstance(result, dict) and (
                "divergence" in result or "diverged" in result
            ):
                raise DivergenceError(str(result))
            errors.append(f"unrecognised replay result {result!r:.120}")
        raise CoreUnrecognised(
            "could not replay through any known API shape; attempts: "
            + "; ".join(errors[:8])
        )


class DivergenceError(Exception):
    """Replay reported divergence instead of reproducing the response."""


# --------------------------------------------------------------------------
# Scenarios
# --------------------------------------------------------------------------

def scenario_simple(adapter: CoreAdapter):
    def logic():
        return 200, {"ok": True}
    return logic


def scenario_discount_bug(adapter: CoreAdapter):
    """Seeded bug: discount depends on random + clock + downstream price.

    The downstream price changes on every live call, the roll and the
    timestamp change constantly, and the handler double-applies the
    discount on a lucky roll during an even second.  Re-sending the
    request essentially never reproduces the same response; replaying
    the capsule must.
    """
    state = {"downstream_calls": 0}

    def fetch_price() -> int:
        state["downstream_calls"] += 1
        return 100 + 7 * state["downstream_calls"]

    def logic():
        price = adapter.downstream("pricing", fetch_price)
        if isinstance(price, dict):  # downstream returned a payload
            price = price.get("price", price)
        roll = random.random()
        now = time.time()
        request_id = str(uuid.uuid4())
        total = float(price)
        if roll < 0.5:
            total *= 0.5
            if int(now) % 2 == 0:
                total *= 0.5  # the bug: discount applied twice
        else:
            total *= 0.9
        return 200, {
            "price": price,
            "roll": roll,
            "now": now,
            "request_id": request_id,
            "total": round(total, 2),
        }

    return logic


def scenario_large_body(adapter: CoreAdapter):
    def logic():
        return 200, {"blob": "x" * 10_000}
    return logic


def scenario_many_events(adapter: CoreAdapter):
    def logic():
        draws = [random.random() for _ in range(100)]
        stamps = [time.time() for _ in range(10)]
        return 200, {"draws": draws, "stamps": stamps,
                     "id": str(uuid.uuid4())}
    return logic


SCENARIOS = {
    "simple": scenario_simple,
    "discount_bug": scenario_discount_bug,
    "large_body": scenario_large_body,
    "many_events": scenario_many_events,
}


# --------------------------------------------------------------------------
# Measurements
# --------------------------------------------------------------------------

def measure_overhead(adapter: CoreAdapter, batches: int = 11,
                     calls_per_batch: int = 200) -> dict:
    logic = scenario_simple(adapter)
    # Lock the handler shape before timing anything.
    adapter.record(logic)
    bare = shape_handler(logic, adapter.shape)
    wrapped = adapter.wrapped_handler(logic)
    args = make_request(adapter.shape)

    def median_us_per_req(fn) -> float:
        for _ in range(50):  # warmup
            fn(*args)
        samples = []
        for _ in range(batches):
            start = time.perf_counter_ns()
            for _ in range(calls_per_batch):
                fn(*args)
            elapsed_ns = time.perf_counter_ns() - start
            samples.append(elapsed_ns / calls_per_batch / 1_000.0)
        return statistics.median(samples)

    bare_us = median_us_per_req(bare)
    recorded_us = median_us_per_req(wrapped)
    return {
        "handler_shape": adapter.shape,
        "batches": batches,
        "calls_per_batch": calls_per_batch,
        "bare_us_per_req": round(bare_us, 3),
        "recorded_us_per_req": round(recorded_us, 3),
        "overhead_us_per_req": round(recorded_us - bare_us, 3),
        "overhead_ratio": round(recorded_us / bare_us, 3)
        if bare_us > 0 else None,
    }


def measure_capsule_sizes(adapter: CoreAdapter) -> dict:
    sizes = {}
    for name, factory in SCENARIOS.items():
        capsule, _response = adapter.record(factory(adapter))
        encoded = canonical_json(capsule).encode("utf-8")
        sizes[name] = {
            "bytes": len(encoded),
            "event_count": len(capsule.get("events", [])),
        }
    return sizes


def measure_fidelity(adapter: CoreAdapter, discount_runs: int = 5) -> dict:
    plan = [("simple", 1), ("discount_bug", discount_runs),
            ("large_body", 1), ("many_events", 1)]
    details = []
    reproduced = 0
    total = 0
    for name, runs in plan:
        for run in range(runs):
            total += 1
            capsule, recorded = adapter.record(SCENARIOS[name](adapter))
            entry = {"scenario": name, "run": run}
            try:
                replayed = adapter.replay(
                    capsule, SCENARIOS[name](adapter)
                )
            except Exception as exc:  # divergence or replay failure
                entry["reproduced"] = False
                entry["error"] = f"{type(exc).__name__}: {exc}"
            else:
                entry["reproduced"] = replayed == recorded
                if not entry["reproduced"]:
                    entry["error"] = (
                        f"recorded status/body {recorded[0]}/"
                        f"{len(recorded[1])}B, replayed {replayed[0]}/"
                        f"{len(replayed[1])}B"
                    )
            reproduced += int(entry["reproduced"])
            details.append(entry)
    return {
        "scenarios_run": total,
        "reproduced": reproduced,
        "fidelity_rate": reproduced / total if total else None,
        "details": details,
    }


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay Protocol benchmarks (see module docstring)."
    )
    parser.add_argument(
        "--output", default=str(RESULTS_PATH),
        help="where to write results JSON (default benchmarks/results.json)",
    )
    parser.add_argument("--batches", type=int, default=11)
    parser.add_argument("--calls-per-batch", type=int, default=200)
    parser.add_argument("--discount-runs", type=int, default=5)
    args = parser.parse_args(argv)

    try:
        core = load_core()
    except CoreAbsent as exc:
        print(f"SKIP: {exc}. Benchmarks need the slice-A core; "
              f"no results written.", file=sys.stderr)
        return 2

    adapter = CoreAdapter(core)
    try:
        overhead = measure_overhead(
            adapter, batches=args.batches,
            calls_per_batch=args.calls_per_batch,
        )
        sizes = measure_capsule_sizes(adapter)
        fidelity = measure_fidelity(
            adapter, discount_runs=args.discount_runs
        )
    except CoreUnrecognised as exc:
        print(f"SKIP: {exc}. Pin CoreAdapter to the merged slice-A API; "
              f"no results written.", file=sys.stderr)
        return 2

    results = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": sys.version.split()[0],
        "core_modules": core.get("_modules", []),
        "overhead": overhead,
        "capsule_sizes": sizes,
        "fidelity": fidelity,
    }
    output = Path(args.output)
    output.write_text(
        json.dumps(results, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    print(f"handler shape: {overhead['handler_shape']}")
    print(f"bare:     {overhead['bare_us_per_req']:.1f} us/req (median)")
    print(f"recorded: {overhead['recorded_us_per_req']:.1f} us/req "
          f"(median, overhead {overhead['overhead_us_per_req']:.1f} us, "
          f"{overhead['overhead_ratio']}x)")
    for name, info in sizes.items():
        print(f"capsule {name}: {info['bytes']} bytes, "
              f"{info['event_count']} events")
    print(f"replay fidelity: {fidelity['reproduced']}/"
          f"{fidelity['scenarios_run']} exact "
          f"({fidelity['fidelity_rate']:.0%})")
    print(f"results written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
