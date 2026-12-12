"""Core tests: capsule format, shims, record/replay, divergence, WSGI."""

import base64
import hashlib
import io
import json
import unittest
import uuid

from replay import (
    Capsule,
    DivergenceError,
    Environment,
    IntegrityError,
    RecorderMiddleware,
    canonical_json,
    record_callable,
    replay_capsule,
)

CLOCK_BASE = 1_700_000_000.0


def downstream_calls():
    calls = []

    def charge(payload):
        calls.append(payload)
        return {"charged": payload["amount"], "receipt": "r-1"}

    return calls, charge


def rich_handler(charge):
    """Handler exercising clock, random, uuid, downstream and log."""

    def handler(request, env):
        started = env.now()
        env.log(f"start {request['method']} {request['path']}")
        roll = env.randint(1, 6)
        pick = env.choice(["red", "green", "blue"])
        token = env.uuid4()
        jitter = env.random()
        elapsed = env.monotonic()
        receipt = env.downstream(
            "payments.charge", {"amount": 42, "roll": roll}, charge
        )
        body = json.dumps(
            {
                "started": started,
                "roll": roll,
                "pick": pick,
                "token": token,
                "jitter": jitter,
                "elapsed": elapsed,
                "receipt": receipt,
                "echo": request["body"],
            },
            sort_keys=True,
        )
        return 200, {"Content-Type": "application/json"}, body

    return handler


REQUEST = {
    "method": "POST",
    "path": "/checkout",
    "headers": {"Content-Type": "application/json"},
    "body": '{"item": "book"}',
}


class CanonicalJsonTests(unittest.TestCase):
    def test_sort_keys_and_separators(self):
        self.assertEqual(canonical_json({"b": 1, "a": [2, 3]}), '{"a":[2,3],"b":1}')

    def test_ensure_ascii_false(self):
        self.assertEqual(canonical_json({"x": "café"}), '{"x":"café"}')


class RecordReplayIdentityTests(unittest.TestCase):
    def setUp(self):
        self.calls, charge = downstream_calls()
        self.handler = rich_handler(charge)
        self.capsule = record_callable(
            self.handler, REQUEST, seed=1234, clock_base=CLOCK_BASE, tick=0.5
        )

    def test_capsule_format_shape(self):
        data = self.capsule.to_dict()
        self.assertEqual(data["format"], "replay-capsule/1")
        self.assertTrue(data["id"].startswith("cap-"))
        self.assertEqual(data["created_at"], "2023-11-14T22:13:20+00:00")
        self.assertEqual(data["request"]["method"], "POST")
        self.assertEqual(data["request"]["path"], "/checkout")
        self.assertEqual(
            base64.b64decode(data["request"]["body_b64"]).decode(),
            REQUEST["body"],
        )
        self.assertEqual(data["response"]["status"], 200)
        kinds = [event["kind"] for event in data["events"]]
        self.assertEqual(
            kinds,
            ["clock", "log", "random", "random", "uuid", "random",
             "clock", "downstream", "response"],
        )
        self.assertEqual(
            [event["seq"] for event in data["events"]], list(range(len(kinds)))
        )
        self.assertEqual(data["integrity"]["event_count"], len(kinds))
        self.assertEqual(
            data["integrity"]["head_hash"], data["events"][-1]["hash"]
        )

    def test_hash_chain_matches_contract_formula(self):
        prev = ""
        for event in self.capsule.events:
            unsigned = {k: event[k] for k in ("seq", "kind", "name", "data")}
            expected = hashlib.sha256(
                (prev + canonical_json(unsigned)).encode("utf-8")
            ).hexdigest()
            self.assertEqual(event["hash"], expected)
            prev = event["hash"]

    def test_replay_identity_and_downstream_not_called(self):
        calls_before = len(self.calls)
        result = replay_capsule(self.capsule, self.handler)
        self.assertFalse(result.diverged)
        self.assertIsNone(result.divergence)
        self.assertEqual(result.events_checked, len(self.capsule.events))
        status, headers, body = result.response
        self.assertEqual(status, 200)
        self.assertEqual(headers, {"Content-Type": "application/json"})
        self.assertEqual(
            body, base64.b64decode(self.capsule.response["body_b64"])
        )
        # Replay must serve the recorded downstream result, not re-call.
        self.assertEqual(len(self.calls), calls_before)

    def test_record_is_reproducible_under_same_seed(self):
        _, charge = downstream_calls()
        again = record_callable(
            rich_handler(charge), REQUEST,
            seed=1234, clock_base=CLOCK_BASE, tick=0.5,
        )
        self.assertEqual(again.to_dict(), self.capsule.to_dict())

    def test_different_seed_changes_random_events(self):
        _, charge = downstream_calls()
        other = record_callable(
            rich_handler(charge), REQUEST,
            seed=99, clock_base=CLOCK_BASE, tick=0.5,
        )
        self.assertNotEqual(other.to_dict(), self.capsule.to_dict())

    def test_clock_and_uuid_values(self):
        events = self.capsule.events
        self.assertEqual(events[0]["data"]["value"], CLOCK_BASE)
        self.assertEqual(events[6]["name"], "monotonic")
        self.assertEqual(events[6]["data"]["value"], 0.0)
        token = uuid.UUID(events[4]["data"]["value"])
        self.assertEqual(token.version, 4)

    def test_json_round_trip(self):
        restored = Capsule.from_json(self.capsule.to_json())
        self.assertEqual(restored.to_dict(), self.capsule.to_dict())
        restored.verify_integrity()
        result = replay_capsule(restored, self.handler)
        self.assertFalse(result.diverged)

    def test_dict_round_trip_is_deep_copy(self):
        data = self.capsule.to_dict()
        data["events"][0]["data"]["value"] = -1
        self.capsule.verify_integrity()  # original untouched


class ShimTests(unittest.TestCase):
    def test_now_and_monotonic_tick_independently(self):
        env = Environment.recording(seed=1, clock_base=100.0, tick=2.0)
        self.assertEqual(env.now(), 100.0)
        self.assertEqual(env.monotonic(), 0.0)
        self.assertEqual(env.now(), 102.0)
        self.assertEqual(env.monotonic(), 2.0)

    def test_seeded_random_stream_reproducible(self):
        def draw(env):
            return [env.random(), env.randint(1, 100), env.choice("abc"),
                    env.uuid4()]

        self.assertEqual(
            draw(Environment.recording(seed=7)),
            draw(Environment.recording(seed=7)),
        )

    def test_randint_bounds_validated(self):
        env = Environment.recording(seed=1)
        with self.assertRaises(ValueError):
            env.randint(5, 4)

    def test_choice_empty_raises(self):
        env = Environment.recording(seed=1)
        with self.assertRaises(IndexError):
            env.choice([])

    def test_downstream_requires_jsonable(self):
        env = Environment.recording(seed=1)
        with self.assertRaises(TypeError):
            env.downstream("svc", {"bad": object()}, lambda p: {})
        with self.assertRaises(TypeError):
            env.downstream("svc", {}, lambda p: {"bad": object()})

    def test_downstream_payload_isolated_from_mutation(self):
        payload = {"items": [1]}
        env = Environment.recording(seed=1)
        env.downstream("svc", payload, lambda p: {"ok": True})
        payload["items"].append(2)
        self.assertEqual(env.events[0]["data"]["payload"], {"items": [1]})


class DivergenceTests(unittest.TestCase):
    def setUp(self):
        _, charge = downstream_calls()
        self.handler = rich_handler(charge)
        self.capsule = record_callable(
            self.handler, REQUEST, seed=1234, clock_base=CLOCK_BASE, tick=0.5
        )
        self.downstream_seq = next(
            e["seq"] for e in self.capsule.events if e["kind"] == "downstream"
        )

    def test_changed_downstream_payload_diverges(self):
        def changed(request, env):
            env.now()
            env.log(f"start {request['method']} {request['path']}")
            roll = env.randint(1, 6)
            env.choice(["red", "green", "blue"])
            env.uuid4()
            env.random()
            env.monotonic()
            env.downstream(
                "payments.charge", {"amount": 43, "roll": roll},
                lambda p: {"charged": 43},
            )
            return 200, {}, "unreachable"

        result = replay_capsule(self.capsule, changed)
        self.assertTrue(result.diverged)
        self.assertIsNone(result.response)
        self.assertEqual(result.divergence.seq, self.downstream_seq)
        self.assertEqual(result.events_checked, self.downstream_seq)
        self.assertEqual(
            result.divergence.expected["data"]["payload"]["amount"], 42
        )
        self.assertEqual(
            result.divergence.actual["data"]["payload"]["amount"], 43
        )

    def test_downstream_out_of_order_diverges(self):
        def swapped(request, env):
            env.downstream("payments.charge", {"amount": 42, "roll": 1},
                           lambda p: {})
            return 200, {}, "unreachable"

        result = replay_capsule(self.capsule, swapped)
        self.assertTrue(result.diverged)
        self.assertEqual(result.divergence.seq, 0)
        self.assertEqual(result.divergence.expected["kind"], "clock")
        self.assertEqual(result.divergence.actual["kind"], "downstream")

    def test_extra_call_diverges(self):
        def extra(request, env):
            status, headers, body = self.handler(request, env)
            env.random()  # one call too many
            return status, headers, body

        result = replay_capsule(self.capsule, extra)
        self.assertTrue(result.diverged)
        # The extra call lands where the response event was recorded.
        self.assertEqual(result.divergence.seq, len(self.capsule.events) - 1)
        self.assertEqual(result.divergence.expected["kind"], "response")
        self.assertEqual(result.divergence.actual["name"], "random")

    def test_missing_call_diverges(self):
        def missing(request, env):
            env.now()
            return 200, {}, "short-circuit"

        result = replay_capsule(self.capsule, missing)
        self.assertTrue(result.diverged)
        self.assertEqual(result.divergence.seq, 1)
        self.assertEqual(result.divergence.expected["kind"], "log")
        self.assertIsNone(result.divergence.actual)
        self.assertIsNotNone(result.response)

    def test_changed_randint_bounds_diverge(self):
        def changed(request, env):
            env.now()
            env.log(f"start {request['method']} {request['path']}")
            env.randint(1, 20)
            return 200, {}, "unreachable"

        result = replay_capsule(self.capsule, changed)
        self.assertTrue(result.diverged)
        self.assertEqual(result.divergence.seq, 2)
        self.assertEqual(result.divergence.actual["data"], {"a": 1, "b": 20})

    def test_response_mismatch_diverges(self):
        def changed(request, env):
            status, headers, _body = self.handler(request, env)
            return status, headers, "different body"

        result = replay_capsule(self.capsule, changed)
        self.assertTrue(result.diverged)
        self.assertEqual(result.divergence.seq, len(self.capsule.events) - 1)
        self.assertEqual(result.divergence.expected["kind"], "response")
        self.assertEqual(result.divergence.actual["kind"], "response")
        self.assertEqual(result.response[2], b"different body")
        self.assertEqual(
            result.events_checked, len(self.capsule.events) - 1
        )

    def test_divergence_error_carries_seq_expected_actual(self):
        err = DivergenceError(3, {"kind": "clock", "name": "now", "data": {}},
                              None)
        self.assertEqual(err.seq, 3)
        self.assertEqual(err.expected["kind"], "clock")
        self.assertIsNone(err.actual)
        self.assertIn("seq 3", str(err))


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        _, charge = downstream_calls()
        self.handler = rich_handler(charge)
        self.capsule = record_callable(
            self.handler, REQUEST, seed=1234, clock_base=CLOCK_BASE, tick=0.5
        )

    def tampered(self, mutate):
        data = json.loads(self.capsule.to_json())
        mutate(data)
        return Capsule.from_dict(data)

    def test_tampered_event_data_detected(self):
        capsule = self.tampered(
            lambda d: d["events"][2]["data"].update(value=6)
        )
        with self.assertRaises(IntegrityError):
            capsule.verify_integrity()

    def test_tampered_response_detected_via_response_event(self):
        # Editing only the top-level response leaves the chain valid but
        # replay must still diverge against the recorded response event.
        capsule = self.tampered(
            lambda d: d["response"].update(
                body_b64=base64.b64encode(b"forged").decode()
            )
        )
        capsule.verify_integrity()
        result = replay_capsule(capsule, self.handler)
        self.assertTrue(result.diverged)
        self.assertEqual(result.divergence.expected["kind"], "response")

    def test_removed_event_detected(self):
        capsule = self.tampered(lambda d: d["events"].pop(0))
        with self.assertRaises(IntegrityError):
            capsule.verify_integrity()

    def test_reordered_events_detected(self):
        def swap(data):
            data["events"][0], data["events"][1] = (
                data["events"][1], data["events"][0],
            )

        with self.assertRaises(IntegrityError):
            self.tampered(swap).verify_integrity()

    def test_forged_head_hash_detected(self):
        capsule = self.tampered(
            lambda d: d["integrity"].update(head_hash="0" * 64)
        )
        with self.assertRaises(IntegrityError):
            capsule.verify_integrity()

    def test_wrong_event_count_detected(self):
        capsule = self.tampered(
            lambda d: d["integrity"].update(event_count=999)
        )
        with self.assertRaises(IntegrityError):
            capsule.verify_integrity()

    def test_replay_verifies_before_executing_handler(self):
        capsule = self.tampered(
            lambda d: d["events"][0]["data"].update(value=0.0)
        )
        ran = []

        def handler(request, env):
            ran.append(True)
            return 200, {}, "ok"

        with self.assertRaises(IntegrityError):
            replay_capsule(capsule, handler)
        self.assertEqual(ran, [])

    def test_bad_format_rejected(self):
        with self.assertRaises(IntegrityError):
            Capsule.from_dict({"format": "replay-capsule/2"})
        with self.assertRaises(IntegrityError):
            Capsule.from_json("not json")


class WsgiMiddlewareTests(unittest.TestCase):
    def make_app(self):
        def app(environ, start_response):
            env = environ["replay.env"]
            body_in = environ["wsgi.input"].read().decode()
            token = env.uuid4()
            env.log("wsgi hit")
            payload = json.dumps(
                {"token": token, "echo": body_in, "at": env.now()},
                sort_keys=True,
            ).encode()
            start_response(
                "201 Created",
                [("Content-Type", "application/json"),
                 ("Content-Length", str(len(payload)))],
            )
            return [payload]

        return app

    def call(self, middleware, body=b'{"a": 1}', path="/things", query="x=1"):
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(body)),
            "HTTP_X_TRACE": "abc",
            "wsgi.input": io.BytesIO(body),
        }
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = headers

        chunks = middleware(environ, start_response)
        return captured, b"".join(chunks)

    def test_records_capsule_to_list_sink(self):
        sink = []
        middleware = RecorderMiddleware(
            self.make_app(), sink, seed=5, clock_base=CLOCK_BASE
        )
        captured, body = self.call(middleware)
        self.assertEqual(captured["status"], "201 Created")
        self.assertEqual(len(sink), 1)
        capsule = sink[0]
        capsule.verify_integrity()
        self.assertEqual(capsule.request["method"], "POST")
        self.assertEqual(capsule.request["path"], "/things?x=1")
        self.assertEqual(capsule.request["headers"]["X-Trace"], "abc")
        self.assertEqual(capsule.response["status"], 201)
        self.assertEqual(base64.b64decode(capsule.response["body_b64"]), body)
        kinds = [e["kind"] for e in capsule.events]
        self.assertEqual(kinds, ["uuid", "log", "clock", "response"])

    def test_callable_sink_and_replay_of_wsgi_capsule(self):
        sink = []
        middleware = RecorderMiddleware(
            self.make_app(), sink.append, seed=5, clock_base=CLOCK_BASE
        )
        self.call(middleware)
        capsule = sink[0]

        def handler(request, env):
            token = env.uuid4()
            env.log("wsgi hit")
            payload = json.dumps(
                {"token": token, "echo": request["body"], "at": env.now()},
                sort_keys=True,
            )
            return 201, {
                "Content-Type": "application/json",
                "Content-Length": str(len(payload.encode())),
            }, payload

        result = replay_capsule(capsule, handler)
        self.assertFalse(result.diverged)
        self.assertEqual(result.response[0], 201)

    def test_live_defaults_give_distinct_capsules(self):
        sink = []
        middleware = RecorderMiddleware(self.make_app(), sink)
        self.call(middleware)
        self.call(middleware)
        self.assertEqual(len(sink), 2)
        self.assertNotEqual(sink[0].id, sink[1].id)
        for capsule in sink:
            capsule.verify_integrity()

    def test_bad_sink_rejected(self):
        with self.assertRaises(TypeError):
            RecorderMiddleware(self.make_app(), object())


class HandlerContractTests(unittest.TestCase):
    def test_bytes_body_and_defaults(self):
        capsule = record_callable(
            lambda request, env: (204, {}, b""),
            {"method": "GET", "path": "/"},
            seed=1, clock_base=CLOCK_BASE,
        )
        self.assertEqual(capsule.request["headers"], {})
        self.assertEqual(capsule.request["body_b64"], "")
        result = replay_capsule(
            capsule, lambda request, env: (204, {}, b"")
        )
        self.assertFalse(result.diverged)
        self.assertEqual(result.events_checked, 1)  # response event only

    def test_handler_exception_propagates_in_record_and_replay(self):
        def boom(request, env):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            record_callable(boom, REQUEST)
        capsule = record_callable(
            lambda r, e: (200, {}, "ok"), REQUEST, clock_base=CLOCK_BASE
        )
        with self.assertRaises(RuntimeError):
            replay_capsule(capsule, boom)

    def test_bad_handler_return_rejected(self):
        with self.assertRaises(TypeError):
            record_callable(lambda r, e: "nope", REQUEST)
        with self.assertRaises(TypeError):
            record_callable(lambda r, e: (200, {}, 42), REQUEST)


if __name__ == "__main__":
    unittest.main()
