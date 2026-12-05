#!/usr/bin/env python3
"""Tests for scripts/flake_policy.py: shadow by default, enforce only after the graduation evidence."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flake_policy as fp  # noqa: E402

NOW = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def confirmed(n: int, start: dt.datetime, first_id: int = 100) -> list[dict[str, Any]]:
    return [{"run_id": first_id + i, "confirming_run_id": first_id + 1000 + i, "pr": 5, "head_sha": "b" * 40,
             "test": "vellum.framework.x", "decided_at": iso(start + dt.timedelta(hours=i + 1)),
             "confirmed_at": iso(start + dt.timedelta(hours=i + 2))} for i in range(n)]


def policy(mode: str = "enforce", days: float = 6, n: int = 8, **extra: Any) -> dict[str, Any]:
    since = NOW - dt.timedelta(days=days)
    return {"schema": fp.SCHEMA, "mode": mode, "shadow_since": iso(since),
            "confirmed": confirmed(n, since), "false_excusals": [], **extra}


class PolicyTests(unittest.TestCase):
    def test_the_checked_in_policy_is_shadow_and_passes_the_check(self) -> None:
        data = fp.load(fp.DEFAULT_PATH)
        self.assertEqual(data["mode"], fp.SHADOW)
        self.assertEqual(fp.check(data, NOW), (0, "flake policy: shadow"))

    def test_enforce_takes_effect_at_both_thresholds(self) -> None:
        self.assertEqual(fp.effective_mode(policy(), NOW), (fp.ENFORCE, []))
        self.assertEqual(fp.check(policy(), NOW)[0], 0)

    def test_enforce_is_refused_before_either_threshold(self) -> None:
        for name, data in {"4 days in shadow": policy(days=4), "7 confirmations": policy(n=7),
                           "no shadow start": dict(policy(), shadow_since=None)}.items():
            with self.subTest(name):
                mode, reasons = fp.effective_mode(data, NOW)
                self.assertEqual(mode, fp.SHADOW)
                self.assertTrue(reasons)
                self.assertEqual(fp.check(data, NOW)[0], 1)

    def test_confirmations_count_once_per_run_and_only_inside_shadow(self) -> None:
        data = policy(n=8)
        data["confirmed"][7] = dict(data["confirmed"][7], run_id=data["confirmed"][0]["run_id"])
        self.assertEqual(fp.effective_mode(data, NOW)[0], fp.SHADOW)
        before = policy(n=8)
        before["confirmed"][0]["decided_at"] = iso(NOW - dt.timedelta(days=30))
        before["confirmed"][0]["confirmed_at"] = iso(NOW - dt.timedelta(days=29))
        self.assertEqual(fp.effective_mode(before, NOW)[0], fp.SHADOW)
        future = policy(n=8)
        future["confirmed"][0]["confirmed_at"] = iso(NOW + dt.timedelta(days=1))
        self.assertEqual(fp.effective_mode(future, NOW)[0], fp.SHADOW)

    def test_a_false_excusal_resets_the_count(self) -> None:
        data = policy(n=8, false_excusals=[{"run_id": 9, "found_at": iso(NOW - dt.timedelta(hours=1)),
                                            "why": "the change broke the test"}])
        mode, reasons = fp.effective_mode(data, NOW)
        self.assertEqual(mode, fp.SHADOW)
        self.assertIn("reset", reasons[-1])
        reset_at = NOW - dt.timedelta(days=2)
        data["false_excusals"][0]["found_at"] = iso(reset_at)
        data["confirmed"] += confirmed(8, reset_at, first_id=500)
        self.assertEqual(fp.effective_mode(data, NOW)[0], fp.ENFORCE)

    def test_a_malformed_policy_reads_as_shadow_and_fails_the_check(self) -> None:
        bad = {
            "unreadable": None,
            "wrong schema": dict(policy(), schema="x"),
            "unknown mode": dict(policy(), mode="on"),
            "unknown key": dict(policy(), force=True),
            "naive time": dict(policy(), shadow_since="2026-12-01T00:00:00"),
            "confirmation before decision": dict(policy(), confirmed=[dict(confirmed(1, NOW)[0],
                                                 confirmed_at=iso(NOW - dt.timedelta(days=9)))]),
            "same run confirms itself": dict(policy(), confirmed=[dict(confirmed(1, NOW)[0], confirming_run_id=100)]),
            "short head": dict(policy(), confirmed=[dict(confirmed(1, NOW)[0], head_sha="abc")]),
            "false excusal without a reason": dict(policy(), false_excusals=[{"run_id": 1, "found_at": iso(NOW),
                                                                             "why": " "}]),
        }
        for name, data in bad.items():
            with self.subTest(name):
                self.assertEqual(fp.effective_mode(data, NOW)[0], fp.SHADOW)
                self.assertEqual(fp.check(data, NOW)[0], 1)
        shadow_bad = dict(policy(mode="shadow"), confirmed="none")
        self.assertEqual(fp.check(shadow_bad, NOW)[0], 1)

    def test_the_check_command_exits_nonzero_on_a_premature_flip(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "policy.json"
            path.write_text(json.dumps(policy(n=3)), encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(fp.main(["flake_policy.py", "check", "--policy", str(path)]), 1)
            self.assertIn("refused", err.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(fp.main(["flake_policy.py", "check", "--policy", str(fp.DEFAULT_PATH)]), 0)


class FakeApi:
    def __init__(self, runs: dict[int, dict], compares: dict[str, dict], log: str | None) -> None:
        self.runs, self.compares, self.log = runs, compares, log
        self.repo = "Generous-Corp/vellum"

    def json(self, path: str) -> Any:
        tail = path.split("/", 3)[3]
        if tail.startswith("actions/runs/") and tail.endswith("/jobs?per_page=100"):
            run = int(tail.split("/")[2])
            return {"jobs": [{"name": "gpu-macos-arm64", "id": run, "steps": []}]}
        if tail.startswith("actions/runs/"):
            return self.runs.get(int(tail.split("/")[2]))
        if tail.startswith("compare/"):
            return self.compares.get(tail.split("/", 1)[1])
        return None

    def job_log(self, _job: Any) -> str | None:
        return self.log


class VerifyTests(unittest.TestCase):
    REPO = "Generous-Corp/vellum"
    HEAD = "c" * 40

    def run_payload(self, run_id: int, conclusion: str, created: str, event: str = "merge_group") -> dict:
        sha = f"{run_id:040d}"
        return {"id": run_id, "conclusion": conclusion, "created_at": created, "event": event,
                "path": ".github/workflows/gpu-macos.yml", "head_sha": sha,
                "head_branch": f"gh-readonly-queue/main/pr-5-{'d' * 40}",
                "repository": {"full_name": self.REPO}, "head_repository": {"full_name": self.REPO}}

    def api(self, **overrides: Any) -> FakeApi:
        runs = {1: self.run_payload(1, "failure", "2026-12-10T00:00:00Z"),
                2: self.run_payload(2, "success", "2026-12-10T02:00:00Z")}
        runs.update(overrides.get("runs", {}))
        compare = {"total_commits": 1, "files": [],
                   "commits": [{"message": "Merge pull request #5 from x", "parents": ["d" * 40, self.HEAD]}]}
        compares = {f"{'d' * 40}...{runs[r]['head_sha']}": compare for r in runs}
        log = overrides.get("log", "300/300 Test #300: vellum.framework.x ....   Passed    1.00 sec\n"
                                   "100% tests passed, 0 tests failed out of 1\n")
        return FakeApi(runs, compares, log)

    ENTRY = {"run_id": 1, "confirming_run_id": 2, "pr": 5, "head_sha": "c" * 40, "test": "vellum.framework.x",
             "decided_at": "2026-12-10T01:00:00Z", "confirmed_at": "2026-12-10T03:00:00Z"}

    def test_a_real_pair_verifies(self) -> None:
        self.assertIsNone(fp.verify_pair(self.api(), self.ENTRY, self.REPO))

    def test_pairs_that_do_not_hold(self) -> None:
        cases = {
            "confirming run failed": self.api(runs={2: self.run_payload(2, "failure", "2026-12-10T02:00:00Z")}),
            "confirming run came first": self.api(runs={2: self.run_payload(2, "success", "2026-12-09T00:00:00Z")}),
            "a pull_request run": self.api(runs={2: self.run_payload(2, "success", "2026-12-10T02:00:00Z",
                                                                     event="pull_request")}),
            "test not in the log": self.api(log="100% tests passed, 0 tests failed out of 0\n"),
        }
        for name, api in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(fp.verify_pair(api, self.ENTRY, self.REPO))
        other_head = dict(self.ENTRY, head_sha="e" * 40)
        self.assertIsNotNone(fp.verify_pair(self.api(), other_head, self.REPO))


if __name__ == "__main__":
    unittest.main()
