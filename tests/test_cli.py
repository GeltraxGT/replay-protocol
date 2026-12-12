"""Tests for replay.cli / bin/replay (slice B).

Capsules are built manually here -- with the hash chain computed from
first principles per SPEC.md 5.3 -- so the tests do not depend on the
slice-A core (``replay.capsule``) landing first.
"""

import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_REPLAY = REPO_ROOT / "bin" / "replay"
sys.path.insert(0, str(REPO_ROOT))

from replay.cli import main  # noqa: E402


def canonical_json(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def build_capsule(events_spec=None):
    """Build a valid capsule dict with a correct hash chain.

    ``events_spec`` is a list of (kind, name, data) tuples.
    """
    if events_spec is None:
        events_spec = [
            ("clock", "time.time", {"value": 1765584000.0}),
            ("random", "random.random", {"value": 0.42}),
            ("uuid", "uuid.uuid4",
             {"value": "12345678-1234-5678-1234-567812345678"}),
            ("downstream", "pricing",
             {"request": {"path": "/price"},
              "response": {"status": 200, "price": 107}}),
            ("log", "app", {"level": "info", "message": "checkout"}),
            ("response", "response", {"status": 201}),
        ]
    events = []
    prev_hash = ""  # genesis seed, SPEC.md 5.3
    for seq, (kind, name, data) in enumerate(events_spec):
        event = {"seq": seq, "kind": kind, "name": name, "data": data}
        digest = hashlib.sha256(
            (prev_hash + canonical_json(event)).encode("utf-8")
        ).hexdigest()
        event["hash"] = digest
        events.append(event)
        prev_hash = digest
    return {
        "format": "replay-capsule/1",
        "id": "capsule-test-0001",
        "created_at": "2026-12-12T14:44:00Z",
        "request": {
            "method": "POST",
            "path": "/checkout",
            "headers": {"content-type": "application/json"},
            "body_b64": base64.b64encode(b'{"item": 1}').decode("ascii"),
        },
        "events": events,
        "response": {
            "status": 201,
            "headers": {"content-type": "application/json"},
            "body_b64": base64.b64encode(b'{"total": 53.5}').decode("ascii"),
        },
        "integrity": {
            "head_hash": events[-1]["hash"] if events else "",
            "event_count": len(events),
        },
    }


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write_capsule(self, capsule, name="capsule.json"):
        path = self.dir / name
        path.write_text(json.dumps(capsule), encoding="utf-8")
        return str(path)

    def run_cli(self, *argv):
        """Run bin/replay as a subprocess; return (exit, stdout, stderr)."""
        proc = subprocess.run(
            [sys.executable, str(BIN_REPLAY), *argv],
            capture_output=True, text=True, timeout=30,
        )
        return proc.returncode, proc.stdout, proc.stderr


class TestVerify(CliTestCase):
    def test_valid_capsule_exits_0(self):
        path = self.write_capsule(build_capsule())
        code, out, _err = self.run_cli("verify", path)
        self.assertEqual(code, 0)
        self.assertIn("OK", out)
        self.assertIn("capsule-test-0001", out)

    def test_tampered_event_data_exits_2(self):
        capsule = build_capsule()
        capsule["events"][1]["data"]["value"] = 0.99  # flip the roll
        path = self.write_capsule(capsule)
        code, _out, err = self.run_cli("verify", path)
        self.assertEqual(code, 2)
        self.assertIn("seq 1", err)

    def test_tampered_head_hash_exits_2(self):
        capsule = build_capsule()
        capsule["integrity"]["head_hash"] = "f" * 64
        path = self.write_capsule(capsule)
        code, _out, err = self.run_cli("verify", path)
        self.assertEqual(code, 2)
        self.assertIn("head_hash", err)

    def test_wrong_event_count_exits_2(self):
        capsule = build_capsule()
        capsule["integrity"]["event_count"] = 99
        path = self.write_capsule(capsule)
        code, _out, err = self.run_cli("verify", path)
        self.assertEqual(code, 2)
        self.assertIn("event_count", err)

    def test_truncated_events_exit_2(self):
        capsule = build_capsule()
        capsule["events"] = capsule["events"][:-1]
        path = self.write_capsule(capsule)
        code, _out, _err = self.run_cli("verify", path)
        self.assertEqual(code, 2)

    def test_reordered_events_exit_2(self):
        capsule = build_capsule()
        capsule["events"][0], capsule["events"][1] = (
            capsule["events"][1], capsule["events"][0],
        )
        path = self.write_capsule(capsule)
        code, _out, _err = self.run_cli("verify", path)
        self.assertEqual(code, 2)

    def test_empty_event_list_is_valid(self):
        path = self.write_capsule(build_capsule(events_spec=[]))
        code, out, _err = self.run_cli("verify", path)
        self.assertEqual(code, 0)
        self.assertIn("0 events", out)

    def test_missing_file_exits_1(self):
        code, _out, err = self.run_cli(
            "verify", str(self.dir / "nope.json")
        )
        self.assertEqual(code, 1)
        self.assertIn("error", err)

    def test_invalid_json_exits_1(self):
        path = self.dir / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        code, _out, err = self.run_cli("verify", str(path))
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON", err)

    def test_wrong_format_exits_1(self):
        capsule = build_capsule()
        capsule["format"] = "something-else/9"
        path = self.write_capsule(capsule)
        code, _out, err = self.run_cli("verify", path)
        self.assertEqual(code, 1)
        self.assertIn("format", err)

    def test_missing_field_exits_1(self):
        capsule = build_capsule()
        del capsule["events"]
        path = self.write_capsule(capsule)
        code, _out, _err = self.run_cli("verify", path)
        self.assertEqual(code, 1)


class TestInspect(CliTestCase):
    def test_inspect_summary(self):
        path = self.write_capsule(build_capsule())
        code, out, _err = self.run_cli("inspect", path)
        self.assertEqual(code, 0)
        self.assertIn("id: capsule-test-0001", out)
        self.assertIn("request: POST /checkout", out)
        self.assertIn("events: 6", out)
        for kind in ("clock", "random", "uuid", "downstream", "log",
                     "response"):
            self.assertIn(f"{kind}: 1", out)
        self.assertIn("response_status: 201", out)
        self.assertIn("integrity: ok", out)

    def test_inspect_counts_by_kind(self):
        capsule = build_capsule(events_spec=[
            ("clock", "time.time", {"value": 1.0}),
            ("clock", "time.time", {"value": 2.0}),
            ("random", "random.random", {"value": 0.5}),
            ("response", "response", {"status": 200}),
        ])
        path = self.write_capsule(capsule)
        code, out, _err = self.run_cli("inspect", path)
        self.assertEqual(code, 0)
        self.assertIn("events: 4", out)
        self.assertIn("clock: 2", out)
        self.assertIn("random: 1", out)

    def test_inspect_tampered_reports_failed_but_exits_0(self):
        capsule = build_capsule()
        capsule["events"][0]["data"]["value"] = 0.0
        path = self.write_capsule(capsule)
        code, out, _err = self.run_cli("inspect", path)
        self.assertEqual(code, 0)
        self.assertIn("integrity: FAILED", out)

    def test_inspect_missing_file_exits_1(self):
        code, _out, _err = self.run_cli(
            "inspect", str(self.dir / "nope.json")
        )
        self.assertEqual(code, 1)


class TestTimeline(CliTestCase):
    def test_timeline_lists_events_in_order(self):
        path = self.write_capsule(build_capsule())
        code, out, _err = self.run_cli("timeline", path)
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertEqual(lines, [
            "0\tclock\ttime.time",
            "1\trandom\trandom.random",
            "2\tuuid\tuuid.uuid4",
            "3\tdownstream\tpricing",
            "4\tlog\tapp",
            "5\tresponse\tresponse",
        ])

    def test_timeline_empty_capsule_prints_nothing(self):
        path = self.write_capsule(build_capsule(events_spec=[]))
        code, out, _err = self.run_cli("timeline", path)
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_timeline_missing_file_exits_1(self):
        code, _out, _err = self.run_cli(
            "timeline", str(self.dir / "nope.json")
        )
        self.assertEqual(code, 1)


class TestUsage(CliTestCase):
    def test_no_subcommand_exits_1(self):
        code, _out, _err = self.run_cli()
        self.assertEqual(code, 1)

    def test_unknown_subcommand_exits_1_not_2(self):
        # Exit 2 is reserved for integrity failures (SPEC.md section 14).
        code, _out, _err = self.run_cli("frobnicate", "x.json")
        self.assertEqual(code, 1)

    def test_missing_argument_exits_1(self):
        code, _out, _err = self.run_cli("verify")
        self.assertEqual(code, 1)

    def test_main_function_returns_codes(self):
        path = self.write_capsule(build_capsule())
        self.assertEqual(main(["verify", path]), 0)
        capsule = build_capsule()
        capsule["events"][2]["data"]["value"] = "tampered"
        bad = self.write_capsule(capsule, name="bad.json")
        self.assertEqual(main(["verify", bad]), 2)
        self.assertEqual(main(["verify", str(self.dir / "nope")]), 1)
        self.assertEqual(main([]), 1)


if __name__ == "__main__":
    unittest.main()
