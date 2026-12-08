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
from unittest import mock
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

    def test_thresholds_cannot_authorize_untrusted_observations(self) -> None:
        self.assertEqual(fp.effective_mode(policy(), NOW),
                         (fp.SHADOW, [fp.AUTHENTICATED_EVIDENCE_REQUIRED]))
        self.assertEqual(fp.check(policy(), NOW)[0], 1)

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
        self.assertEqual(fp.graduation(data, NOW), [fp.AUTHENTICATED_EVIDENCE_REQUIRED])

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


HEAD = "c" * 40
OTHER = "e" * 40
MAIN = "d" * 40
REPO = "Generous-Corp/vellum"


def verdict_zip(rec: dict) -> bytes:
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("flake-verdict.json", json.dumps(rec))
    return buf.getvalue()


class FakeApi:
    """Run 1 failed and was judged; run 2 passed later on a tree carrying run 1's group."""

    def __init__(self, runs: dict[int, dict], record: dict | None, compare_heads: list[str], log: str | None) -> None:
        self.runs, self.record, self.compare_heads, self.log = runs, record, compare_heads, log
        self.repo = REPO

    def json(self, path: str) -> Any:
        tail = path.split("/", 3)[3]
        parts = tail.split("?")[0].split("/")
        if tail.startswith("actions/runs/") and len(parts) == 4 and parts[3] == "jobs":
            return {"jobs": [{"name": "gpu-macos-arm64", "id": int(parts[2]), "steps": [
                {"name": "Run native, capture, and sterile-consumer tests", "conclusion": "success"}]}]}
        if tail.startswith("actions/artifacts?name="):
            if self.record is None or tail.split("=", 1)[1].split("&")[0] != "vellum-flake-verdict-1":
                return {"artifacts": []}
            return {"artifacts": [{"id": 77, "name": "vellum-flake-verdict-1", "expired": False,
                                   "workflow_run": {"id": 3}}]}
        if tail == "actions/runs/3":
            return {"id": 3, "status": "completed", "conclusion": "success", "path": ".github/workflows/flake-shadow-judge.yml", "event": "workflow_run",
                    "head_branch": "main", "repository": {"full_name": REPO},
                    "head_repository": {"full_name": REPO}}
        if tail.startswith("actions/runs/"):
            return self.runs.get(int(parts[2]))
        if tail == f"compare/{MAIN}...{self.runs[2]['head_sha']}":
            return {"total_commits": len(self.compare_heads), "files": [],
                    "commits": [{"message": f"Merge pull request #{i + 5} from x", "parents": [MAIN, h]}
                                for i, h in enumerate(self.compare_heads)]}
        return None

    def raw_bytes(self, _path: str) -> bytes | None:
        return verdict_zip(self.record) if self.record else None

    def suite_log(self, _job: Any, conclusion: str) -> str | None:
        return self.log


class VerifyTests(unittest.TestCase):
    ENTRY = {"run_id": 1, "confirming_run_id": 2, "pr": 5, "head_sha": HEAD, "test": "vellum.framework.x",
             "decided_at": "2026-12-10T01:00:00Z", "confirmed_at": "2026-12-10T03:00:00Z"}

    def run_payload(self, run_id: int, conclusion: str, created: str, event: str = "merge_group") -> dict:
        return {"id": run_id, "conclusion": conclusion, "created_at": created, "event": event,
                "path": ".github/workflows/gpu-macos.yml", "head_sha": f"{run_id:040d}",
                "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}

    def record(self, **overrides: Any) -> dict:
        return {"schema": "vellum.flake-verdict.v1", "repository": REPO, "run_id": "1", "excused": True,
                "decided_at": "2026-12-10T01:00:00Z", "main_sha": MAIN, "group_prs": [5, 6],
                "evidence_authority": "authenticated-suite",
                "group_heads": [HEAD, OTHER],
                "tests": [{"test": "vellum.framework.x", "excused_by": "corroboration"}], **overrides}

    def api(self, runs: dict[int, dict] | None = None, record: Any = "default", heads: list[str] | None = None,
            log: str | None = None) -> FakeApi:
        base = {1: self.run_payload(1, "failure", "2026-12-10T00:00:00Z"),
                2: self.run_payload(2, "success", "2026-12-10T02:00:00Z")}
        base.update(runs or {})
        return FakeApi(base, self.record() if record == "default" else record,
                       [HEAD, OTHER] if heads is None else heads,
                       log or "300/300 Test #300: vellum.framework.x ....   Passed    1.00 sec\n"
                              "100% tests passed, 0 tests failed out of 1\n")

    def test_a_confirming_job_must_run_the_full_suite_successfully(self) -> None:
        import flake_exoneration as fx
        for conclusion in (None, "skipped", "failure", "cancelled"):
            with self.subTest(conclusion=conclusion):
                steps = [] if conclusion is None else [
                    {"name": fx.FULL_SUITE_STEP, "conclusion": conclusion}]
                with mock.patch.object(fx, "proof_job", return_value={"id": 2, "steps": steps}):
                    self.assertIsNotNone(fp.verify_pair(self.api(), self.ENTRY, REPO))

    def test_confirmation_ignores_a_matching_pass_outside_the_suite(self) -> None:
        api = self.api()
        api.job_log = lambda _job: api.log
        api.suite_log = lambda _job, _conclusion: None
        self.assertIsNotNone(fp.verify_pair(api, self.ENTRY, REPO))

    def test_a_real_pair_verifies(self) -> None:
        self.assertIsNone(fp.verify_pair(self.api(), self.ENTRY, REPO))

    def test_pairs_that_do_not_hold(self) -> None:
        cases = {
            "no verdict record": self.api(record=None),
            "the record did not excuse": self.api(record=self.record(excused=False)),
            "the record excused another test": self.api(record=self.record(
                tests=[{"test": "vellum.other", "excused_by": "corroboration"}])),
            "decided at another time": self.api(record=self.record(decided_at="2026-12-09T01:00:00Z")),
            "the group lacks the head": self.api(record=self.record(group_heads=[OTHER])),
            "a pull_request decision run": self.api(runs={1: self.run_payload(1, "failure", "2026-12-10T00:00:00Z",
                                                                             event="pull_request")}),
            "the decision run passed": self.api(runs={1: self.run_payload(1, "success", "2026-12-10T00:00:00Z")}),
            "confirming run failed": self.api(runs={2: self.run_payload(2, "failure", "2026-12-10T02:00:00Z")}),
            "confirming run came first": self.api(runs={2: self.run_payload(2, "success", "2026-12-09T00:00:00Z")}),
            "a pull_request confirming run": self.api(runs={2: self.run_payload(2, "success", "2026-12-10T02:00:00Z",
                                                                               event="pull_request")}),
            "the confirming tree drops a group head": self.api(heads=[HEAD]),
            "test not in the log": self.api(log="100% tests passed, 0 tests failed out of 0\n"),
        }
        for name, api in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(fp.verify_pair(api, self.ENTRY, REPO))

    def test_shadow_since_cannot_predate_the_policy_file(self) -> None:
        data = dict(policy(), confirmed=[])
        floor = fp._time(data["shadow_since"])
        self.assertEqual(fp.verify(self.api(), data, REPO, floor), [fp.AUTHENTICATED_EVIDENCE_REQUIRED])
        self.assertTrue(fp.verify(self.api(), data, REPO, floor + dt.timedelta(days=1)))
        self.assertTrue(fp.verify(self.api(), data, REPO, None))


if __name__ == "__main__":
    unittest.main()
