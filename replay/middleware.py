"""Record/replay entry points: plain callables and a WSGI wrapper.

Handler signature::

    handler(request: dict, env: Environment) -> (status, headers, body)

``request`` is ``{"method": str, "path": str, "headers": dict,
"body": str}``; the handler returns ``(status: int, headers: dict,
body: bytes | str)``.  All nondeterminism must go through ``env``
(see :mod:`replay.shims`) for replay to be faithful.

Replay semantics: integrity is verified before the handler runs
(:class:`~replay.capsule.IntegrityError` propagates).  The first event
where replay differs from the recording is the divergence — a mismatched
call, an extra call after the recording ended, a recorded call the
handler no longer makes (missing call, detected when the handler
returns), or a response that differs from the recorded one
(kind ``response``).  Divergence is reported in the
:class:`ReplayResult`, not raised; a handler exception that is not a
divergence propagates unchanged.
"""

from __future__ import annotations

import io
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, MutableSequence, Optional, Union

from .capsule import (
    Capsule,
    DivergenceError,
    body_from_b64,
    body_to_b64,
    canonical_json,
)
from .shims import DEFAULT_TICK, Environment

Handler = Callable[[dict, Environment], tuple]
Sink = Union[MutableSequence, Callable[[Capsule], Any]]


@dataclass
class ReplayResult:
    """Outcome of :func:`replay_capsule`.

    ``response`` is ``(status, headers, body_bytes)`` as returned by the
    handler, or ``None`` when a divergence aborted the handler before it
    could return.  ``diverged`` is the boolean verdict; ``divergence``
    carries the :class:`DivergenceError` detail (seq/expected/actual)
    when diverged.  ``events_checked`` counts recorded events matched
    (on success, every event including the terminal response event).
    """

    response: Optional[tuple]
    diverged: bool
    events_checked: int
    divergence: Optional[DivergenceError] = None


# -- normalization helpers ----------------------------------------------------


def _normalize_request(request: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise TypeError("request must be a dict {method, path, headers, body}")
    body = request.get("body", "")
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode("utf-8", "surrogateescape")
    if not isinstance(body, str):
        raise TypeError("request body must be str")
    headers = request.get("headers") or {}
    if not isinstance(headers, Mapping):
        raise TypeError("request headers must be a dict")
    return {
        "method": str(request.get("method", "GET")),
        "path": str(request.get("path", "/")),
        "headers": {str(k): str(v) for k, v in headers.items()},
        "body": body,
    }


def _capsule_request(request: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "method": request["method"],
        "path": request["path"],
        "headers": dict(request["headers"]),
        "body_b64": body_to_b64(
            request["body"].encode("utf-8", "surrogateescape")
        ),
    }


def _request_from_capsule(capsule: Capsule) -> dict[str, Any]:
    recorded = capsule.request
    return {
        "method": recorded["method"],
        "path": recorded["path"],
        "headers": dict(recorded["headers"]),
        "body": body_from_b64(recorded["body_b64"]).decode(
            "utf-8", "surrogateescape"
        ),
    }


def _normalize_response(result: Any) -> tuple[int, dict[str, str], bytes]:
    try:
        status, headers, body = result
    except (TypeError, ValueError) as exc:
        raise TypeError(
            "handler must return (status: int, headers: dict, body: bytes | str)"
        ) from exc
    if isinstance(body, str):
        body_bytes = body.encode("utf-8", "surrogateescape")
    elif isinstance(body, (bytes, bytearray)):
        body_bytes = bytes(body)
    else:
        raise TypeError("handler body must be bytes or str")
    if not isinstance(headers, Mapping):
        raise TypeError("handler headers must be a dict")
    return (
        int(status),
        {str(k): str(v) for k, v in headers.items()},
        body_bytes,
    )


def _capsule_response(status: int, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
    return {
        "status": status,
        "headers": dict(headers),
        "body_b64": body_to_b64(body),
    }


def _iso_from_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _build_capsule(
    *,
    request: dict[str, Any],
    env: Environment,
    status: int,
    headers: Mapping[str, str],
    body: bytes,
    capsule_id: Optional[str],
    created_at: Optional[str],
    clock_base: float,
) -> Capsule:
    response = _capsule_response(status, headers, body)
    raw_events = env.events + [
        {"kind": "response", "name": "response", "data": response}
    ]
    capsule = Capsule.build(
        capsule_id=capsule_id or "",
        created_at=created_at or _iso_from_epoch(clock_base),
        request=_capsule_request(request),
        raw_events=raw_events,
        response=response,
    )
    if not capsule_id:
        # Content-addressed id: identical recordings get identical ids,
        # which keeps record mode fully reproducible under a fixed seed.
        capsule.id = "cap-" + capsule.integrity["head_hash"][:16]
    return capsule


# -- plain callable record / replay ---------------------------------------------


def record_callable(
    handler: Handler,
    request: Mapping[str, Any],
    *,
    seed: Any = 0,
    clock_base: float = 0.0,
    tick: float = DEFAULT_TICK,
    capsule_id: Optional[str] = None,
    created_at: Optional[str] = None,
) -> Capsule:
    """Run ``handler`` in record mode and return its sealed capsule.

    Defaults are deterministic (``seed=0``, ``clock_base=0.0``) so the
    same handler + request + seed reproduce the identical capsule,
    including its content-addressed id and ``created_at`` (derived from
    ``clock_base``).  Handler exceptions propagate; no capsule is made.
    """
    normalized = _normalize_request(request)
    env = Environment.recording(seed=seed, clock_base=clock_base, tick=tick)
    status, headers, body = _normalize_response(handler(normalized, env))
    return _build_capsule(
        request=normalized,
        env=env,
        status=status,
        headers=headers,
        body=body,
        capsule_id=capsule_id,
        created_at=created_at,
        clock_base=float(clock_base),
    )


def replay_capsule(capsule: Capsule, handler: Handler) -> ReplayResult:
    """Replay ``capsule`` against ``handler`` and report any divergence.

    Integrity is verified first; a tampered capsule raises
    :class:`~replay.capsule.IntegrityError` before the handler runs.
    """
    capsule.verify_integrity()
    request = _request_from_capsule(capsule)
    env = Environment.replaying(capsule.events)
    try:
        status, headers, body = _normalize_response(handler(request, env))
    except DivergenceError as divergence:
        return ReplayResult(
            response=None,
            diverged=True,
            events_checked=env.events_checked,
            divergence=divergence,
        )
    response = (status, headers, body)

    # Missing call: recorded shim events the handler never consumed.
    pending = env.next_recorded
    if pending is not None and pending["kind"] != "response":
        divergence = DivergenceError(
            pending["seq"],
            pending,
            None,
            message=(
                f"replay diverged at seq {pending['seq']}: recorded "
                f"{pending['kind']}/{pending['name']} call was never made"
            ),
        )
        return ReplayResult(response, True, env.events_checked, divergence)

    # Response must match both the response event and the top-level field.
    actual_data = _capsule_response(status, headers, body)
    response_event = (
        capsule.events[-1]
        if capsule.events and capsule.events[-1]["kind"] == "response"
        else None
    )
    expected_data = (
        response_event["data"] if response_event is not None else capsule.response
    )
    if canonical_json(actual_data) != canonical_json(expected_data) or (
        response_event is not None
        and canonical_json(capsule.response) != canonical_json(expected_data)
    ):
        seq = response_event["seq"] if response_event is not None else len(capsule.events)
        expected = response_event or {
            "seq": seq,
            "kind": "response",
            "name": "response",
            "data": capsule.response,
        }
        actual = {"seq": seq, "kind": "response", "name": "response", "data": actual_data}
        divergence = DivergenceError(seq, expected, actual)
        return ReplayResult(response, True, env.events_checked, divergence)

    return ReplayResult(
        response=response,
        diverged=False,
        events_checked=len(capsule.events),
        divergence=None,
    )


# -- WSGI middleware --------------------------------------------------------------


class RecorderMiddleware:
    """WSGI wrapper recording every exchange as a capsule to ``sink``.

    ``sink`` is a list (capsules are appended) or a callable taking the
    capsule.  The wrapped app receives the recording environment as
    ``environ["replay.env"]`` and must route nondeterminism through it.
    The response is buffered so it can be recorded before being sent;
    duplicate response headers collapse to the last value in the capsule.

    Unlike :func:`record_callable`, defaults here are live: each request
    gets a fresh random ``seed`` and ``clock_base=time.time()`` unless
    fixed values are configured (useful in tests).
    """

    def __init__(
        self,
        app: Callable,
        sink: Sink,
        *,
        seed: Any = None,
        clock_base: Optional[float] = None,
        tick: float = DEFAULT_TICK,
    ) -> None:
        if not (callable(sink) or isinstance(sink, MutableSequence)):
            raise TypeError("sink must be a list-like or a callable")
        self.app = app
        self.sink = sink
        self.seed = seed
        self.clock_base = clock_base
        self.tick = tick

    def __call__(self, environ: dict, start_response: Callable) -> list[bytes]:
        body_bytes = self._read_body(environ)
        # Let the wrapped app re-read the body we consumed.
        environ["wsgi.input"] = io.BytesIO(body_bytes)
        request = {
            "method": environ.get("REQUEST_METHOD", "GET"),
            "path": self._path(environ),
            "headers": self._headers(environ),
            "body": body_bytes.decode("utf-8", "surrogateescape"),
        }
        seed = self.seed if self.seed is not None else secrets.randbits(64)
        clock_base = (
            self.clock_base if self.clock_base is not None else time.time()
        )
        env = Environment.recording(seed=seed, clock_base=clock_base, tick=self.tick)
        environ["replay.env"] = env
        environ["replay.request"] = request

        captured: dict[str, Any] = {}

        def capture_start_response(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = list(headers)
            captured["exc_info"] = exc_info
            return lambda _data: None  # write() callable; body is buffered

        result = self.app(environ, capture_start_response)
        try:
            response_body = b"".join(
                chunk if isinstance(chunk, bytes) else bytes(chunk)
                for chunk in result
            )
        finally:
            close = getattr(result, "close", None)
            if callable(close):
                close()
        if "status" not in captured:
            raise RuntimeError("WSGI app never called start_response")

        status_code = int(str(captured["status"]).split(" ", 1)[0])
        headers = {str(k): str(v) for k, v in captured["headers"]}
        capsule = _build_capsule(
            request=request,
            env=env,
            status=status_code,
            headers=headers,
            body=response_body,
            capsule_id=None,
            created_at=None,
            clock_base=float(clock_base),
        )
        if callable(self.sink):
            self.sink(capsule)
        else:
            self.sink.append(capsule)

        start_response(
            captured["status"], captured["headers"], captured.get("exc_info")
        )
        return [response_body]

    @staticmethod
    def _read_body(environ: Mapping[str, Any]) -> bytes:
        stream = environ.get("wsgi.input")
        if stream is None:
            return b""
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return b""
        return stream.read(length) or b""

    @staticmethod
    def _path(environ: Mapping[str, Any]) -> str:
        path = environ.get("PATH_INFO") or "/"
        query = environ.get("QUERY_STRING")
        return f"{path}?{query}" if query else path

    @staticmethod
    def _headers(environ: Mapping[str, Any]) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                name = key[5:].replace("_", "-").title()
                headers[name] = str(value)
        if environ.get("CONTENT_TYPE"):
            headers["Content-Type"] = str(environ["CONTENT_TYPE"])
        if environ.get("CONTENT_LENGTH"):
            headers["Content-Length"] = str(environ["CONTENT_LENGTH"])
        return headers
