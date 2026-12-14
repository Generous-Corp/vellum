#!/usr/bin/env python3
"""Tests for scripts/flake_quarantine.py: who may quarantine what, for how long, and its effect on a verdict."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flake_exoneration as fx  # noqa: E402
import flake_policy  # noqa: E402
import flake_quarantine as fq  # noqa: E402
import test_flake_exoneration as tfx  # noqa: E402

SIG = tfx.REENTRANT
CREATED = fx.parse_time("2026-12-04T21:00:00Z")
# A real ejection whose group (#1008) changes nothing beside the test; the
# judge is given no corroborating runs, so only a quarantine can excuse it.
FIRST = "47427265715"


def issue(number: int = 7, *, sig: fx.Signature = SIG, start: dt.datetime = CREATED, days: int = 14,
          created: dt.datetime = CREATED, state: str = "open", labels: tuple[str, ...] = (fq.FLAKE_LABEL, fq.QUARANTINE_LABEL),
          author: str = fq.BOT_LOGIN, assignees: int = 1, body: str | None = None) -> dict[str, Any]:
    if body is None:
        body = fq.issue_body(sig, start, ["1", "2", "3"], tfx.REPO)
        if days != 14:
            data = json.loads(fq.MARKER_RE.search(body).group(1))
            data["expires_at"] = fx.iso(start + dt.timedelta(days=days))
            body = fq.MARKER_RE.sub(f"<!-- {fq.MARKER_SCHEMA} {json.dumps(data)} -->", body)
    return {"number": number, "body": body, "state": state, "created_at": fx.iso(created),
            "labels": [{"name": n} for n in labels], "user": {"login": author},
            "assignees": [{"login": f"owner{i}"} for i in range(assignees)]}


def active(issues: list[dict], now: dt.datetime, edited: bool | None = False,
           evidence: bool = True) -> list[fq.Quarantine]:
    return fq.active_quarantines(issues, lambda _n: edited, now, evidence=lambda _q: evidence)


def judge_first(quarantines: list[fq.Quarantine], run: str = FIRST) -> dict[str, Any]:
    return tfx.judge(run, quarantines=fq.quarantine_list(quarantines), api=tfx.FakeApi(pr_runs={}))


class ActiveTests(unittest.TestCase):
    NOW = CREATED + dt.timedelta(hours=1)

    def test_an_owned_bot_issue_quarantines_its_exact_signature(self) -> None:
        qs = active([issue()], self.NOW)
        self.assertEqual([q.signature for q in qs], [SIG])
        result = judge_first(qs)
        self.assertTrue(result["excused"], result)
        self.assertEqual(result["tests"][0]["excused_by"], "quarantine")
        self.assertFalse(result["acted"], "shadow mode must never act")

    def test_without_the_quarantine_the_first_ejection_blocks(self) -> None:
        self.assertFalse(judge_first([])["excused"])

    def test_issues_that_quarantine_nothing(self) -> None:
        later = self.NOW + dt.timedelta(days=14)
        cases = {
            "expired": ([issue()], later, False),
            "closed": ([issue(state="closed")], self.NOW, False),
            "label removed": ([issue(labels=(fq.FLAKE_LABEL,))], self.NOW, False),
            "no ci:flake label": ([issue(labels=(fq.QUARANTINE_LABEL,))], self.NOW, False),
            "opened by a person": ([issue(author="someone")], self.NOW, False),
            "no owner assigned": ([issue(assignees=0)], self.NOW, False),
            "body edited": ([issue()], self.NOW, True),
            "edit history unreadable": ([issue()], self.NOW, None),
            "span past 14 days": ([issue(days=15)], self.NOW, False),
            "start long after creation": ([issue(start=CREATED + dt.timedelta(days=3))], CREATED + dt.timedelta(days=4), False),
            "not started yet": ([issue(start=CREATED + dt.timedelta(minutes=5))], CREATED + dt.timedelta(minutes=1), False),
            "two markers": ([issue(body=fq.issue_body(SIG, CREATED, ["1"], tfx.REPO) * 2)], self.NOW, False),
            "no marker": ([issue(body="flaky")], self.NOW, False),
            "a pull request": ([dict(issue(), pull_request={})], self.NOW, False),
        }
        for name, (issues, now, edited) in cases.items():
            with self.subTest(name):
                qs = active(issues, now, edited)
                self.assertEqual(qs, [])
                self.assertFalse(judge_first(qs)["excused"])
        with self.subTest("its excusals do not hold"):
            qs = active([issue()], self.NOW, evidence=False)
            self.assertEqual(qs, [])

    def test_a_quarantine_of_another_line_or_assertion_excuses_nothing(self) -> None:
        for other in (fx.Signature(SIG.test, SIG.file, 115, SIG.assertion, SIG.case),
                      fx.Signature(SIG.test, SIG.file, SIG.line, "CHECK(max_depth <= 1)", SIG.case)):
            with self.subTest(other=other):
                result = judge_first(active([issue(sig=other)], self.NOW))
                self.assertFalse(result["excused"])

    def test_a_quarantine_never_covers_a_group_that_changes_files_beside_the_test(self) -> None:
        # Real: the 47416266583 group (#984) adds a test in tools/framework-tests.
        qs = active([issue(created=self.NOW - dt.timedelta(hours=1), start=self.NOW - dt.timedelta(hours=1))],
                    self.NOW)
        result = tfx.judge("47416266583", quarantines=fq.quarantine_list(qs), now=self.NOW,
                           api=tfx.FakeApi(pr_runs={}))
        self.assertEqual(qs[0].signature, SIG)
        self.assertFalse(result["excused"])
        self.assertIn("beside the test source", result["tests"][0]["reason"])

    def test_the_judge_drops_expired_or_malformed_list_entries(self) -> None:
        now = self.NOW
        good = fq.quarantine_list(active([issue()], now))
        self.assertEqual(fx.load_quarantines(self.write(good), now)[0], {SIG})
        self.assertEqual(fx.load_quarantines(self.write(good), now + dt.timedelta(days=15))[0], set())
        stretched = json.loads(json.dumps(good))
        stretched["quarantines"][0]["expires_at"] = fx.iso(CREATED + dt.timedelta(days=30))
        self.assertEqual(fx.load_quarantines(self.write(stretched), now)[0], set())
        broken = json.loads(json.dumps(good))
        broken["quarantines"][0]["signature"]["line"] = "114"
        self.assertEqual(fx.load_quarantines(self.write(broken), now), (set(), "quarantine list holds a malformed entry"))
        self.assertEqual(fx.load_quarantines(self.write({"schema": "other"}), now)[0], set())
        self.assertEqual(fx.load_quarantines("/nonexistent", now)[0], set())

    def write(self, data: Any) -> str:
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(data, f)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return f.name

    def test_active_writes_an_empty_list_in_shadow_or_on_unreadable_issues(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "q.json"
            a = argparse.Namespace(repo=tfx.REPO, out=str(out), policy=str(flake_policy.DEFAULT_PATH))
            with contextlib.redirect_stdout(io.StringIO()):
                fq.cmd_active(a, api=None, now=self.NOW)
            self.assertEqual(json.loads(out.read_text())["quarantines"], [])
            policy = Path(d) / "policy.json"
            policy.write_text(json.dumps(PolicyFixture.enforcing(self.NOW)))
            a.policy = str(policy)

            class Dead(tfx.FakeApi):
                def raw(self, path: str) -> str | None:
                    return None
            with contextlib.redirect_stdout(io.StringIO()):
                fq.cmd_active(a, api=Dead(), now=self.NOW)
            self.assertEqual(json.loads(out.read_text())["quarantines"], [])


class PolicyFixture:
    @staticmethod
    def enforcing(now: dt.datetime) -> dict[str, Any]:
        since = now - dt.timedelta(days=6)
        return {"schema": flake_policy.SCHEMA, "mode": "enforce", "shadow_since": fx.iso(since),
                "confirmed": [{"run_id": 100 + i, "confirming_run_id": 200 + i, "pr": 1, "head_sha": "a" * 40,
                               "test": SIG.test, "decided_at": fx.iso(since + dt.timedelta(hours=1 + i)),
                               "confirmed_at": fx.iso(since + dt.timedelta(hours=2 + i))} for i in range(8)],
                "false_excusals": []}


def record(run: str, at: dt.datetime, *, by: str = "corroboration", excused: bool = True, sig: fx.Signature = SIG,
           group: list[int] | None = None) -> dict:
    return {"schema": fx.RECORD_SCHEMA, "evidence_authority": "authenticated-suite", "repository": tfx.REPO, "run_id": run, "decided_at": fx.iso(at),
            "excused": excused, "group_prs": group or [1000 + int(run)],
            "tests": [{"test": sig.test, "signature": sig.as_dict(), "excused_by": by}]}


class SweepTests(unittest.TestCase):
    NOW = fx.parse_time("2026-12-05T12:00:00Z")

    def recs(self, n: int, **kw: Any) -> list[dict]:
        return [record(str(i), self.NOW - dt.timedelta(hours=i + 1), **kw) for i in range(n)]

    def test_three_corroborated_excusals_in_seven_days_open_a_quarantine(self) -> None:
        actions = fq.plan_sweep(self.recs(3), [], self.NOW)
        self.assertEqual([(a.kind, a.signature, a.issue) for a in actions], [("quarantine", SIG, None)])
        self.assertEqual(fq.plan_sweep(self.recs(2), [], self.NOW), [])

    def test_excusals_that_do_not_count(self) -> None:
        old = [record(str(i), self.NOW - dt.timedelta(days=8)) for i in range(3)]
        self.assertEqual(fq.plan_sweep(old, [], self.NOW), [])
        self.assertEqual(fq.plan_sweep(self.recs(3, by="quarantine"), [], self.NOW), [])
        self.assertEqual(fq.plan_sweep(self.recs(3, excused=False), [], self.NOW), [])
        duplicate = [record("1", self.NOW - dt.timedelta(hours=h)) for h in (1, 2, 3)]
        self.assertEqual(fq.plan_sweep(duplicate, [], self.NOW), [])
        # Three requeues of one entry are one group, not three.
        requeued = [record(str(i), self.NOW - dt.timedelta(hours=i + 1), group=[984]) for i in range(3)]
        self.assertEqual(fq.plan_sweep(requeued, [], self.NOW), [])
        mixed = [record(str(i), self.NOW - dt.timedelta(hours=i + 1), group=g)
                 for i, g in enumerate(([984], [983, 984], [983, 984, 992]))]
        self.assertEqual(len(fq.plan_sweep(mixed, [], self.NOW)), 1)
        self.assertEqual(fq.plan_sweep([dict(r, group_prs=[]) for r in self.recs(3)], [], self.NOW), [])
        # Excusals from before the latest quarantine began do not re-open it.
        expired = issue(created=self.NOW - dt.timedelta(days=15), start=self.NOW - dt.timedelta(days=15),
                        labels=(fq.FLAKE_LABEL,))
        self.assertEqual(fq.plan_sweep([record(str(i), self.NOW - dt.timedelta(days=15, hours=-i)) for i in range(3)],
                                       [expired], self.NOW), [])

    def test_an_open_quarantine_is_not_duplicated_and_expires_on_time(self) -> None:
        current = issue(created=self.NOW - dt.timedelta(days=1), start=self.NOW - dt.timedelta(days=1))
        self.assertEqual(fq.plan_sweep(self.recs(3), [current], self.NOW), [])
        expired = issue(created=self.NOW - dt.timedelta(days=15), start=self.NOW - dt.timedelta(days=15))
        actions = fq.plan_sweep([], [expired], self.NOW)
        self.assertEqual([(a.kind, a.issue) for a in actions], [("expire", 7)])

    def test_apply_writes_a_new_issue_and_expires_the_old(self) -> None:
        writes: list[tuple[str, str, dict]] = []
        acts = [fq.Action("quarantine", SIG, None, ("1", "2", "3")), fq.Action("expire", SIG, 7)]
        self.assertEqual(fq.apply(tfx.REPO, acts, self.NOW, lambda m, p, b: writes.append((m, p, b)) or True), 0)
        self.assertEqual([(m, p) for m, p, _ in writes],
                         [("POST", f"repos/{tfx.REPO}/issues"), ("POST", f"repos/{tfx.REPO}/issues/7/comments"),
                          ("DELETE", f"repos/{tfx.REPO}/issues/7/labels/{fq.QUARANTINE_LABEL}")])
        created = fq.parse_issue({"number": 9, "body": writes[0][2]["body"], "created_at": fx.iso(self.NOW),
                                  "state": "open", "labels": [], "user": {"login": fq.BOT_LOGIN}})
        self.assertEqual((created.signature, created.expires_at - created.quarantined_at),
                         (SIG, dt.timedelta(days=14)))

    def test_shadow_sweep_writes_nothing(self) -> None:
        # Three distinct groups make the plan actionable; read-only shadow mode
        # must still issue no GitHub writes.
        api = RecordApi({str(i): self.zip(record(str(i), self.NOW - dt.timedelta(hours=i)))
                         for i in range(1, 4)})
        a = argparse.Namespace(repo=tfx.REPO, dry_run=False, policy=str(flake_policy.DEFAULT_PATH))
        writes: list[Any] = []
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fq.cmd_sweep(a, api=api, now=self.NOW, write=lambda *w: writes.append(w) or True), 0)
        self.assertEqual(writes, [])

    @staticmethod
    def zip(rec: dict) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(fx.VERDICT_FILE, json.dumps(rec))
        return buf.getvalue()

    def test_only_records_from_trusted_merge_group_runs_count(self) -> None:
        good = record("1", self.NOW - dt.timedelta(hours=1))
        api = RecordApi({"1": self.zip(good), "2": self.zip(record("2", self.NOW)), "3": self.zip(record("99", self.NOW)),
                         "4": b"not a zip"},
                        runs={"2": {"event": "pull_request"}, "3": {}, "4": {}})
        records, refusals = fq.load_records(api, self.NOW)
        self.assertEqual([r["run_id"] for r in records], ["1"])
        self.assertEqual(len(refusals), 3)
        old = RecordApi({"1": self.zip(good)}, created="2026-11-20T00:00:00Z")
        self.assertEqual(fq.load_records(old, self.NOW), ([], []))
        with self.assertRaises(RuntimeError):
            fq.load_records(RecordApi({}, listing=None), self.NOW)


class RecordApi(fq.Api):
    """Failed merge-group runs, each with the verdict record its judge uploaded, and one issue body."""

    def __init__(self, blobs: dict[str, bytes], runs: dict[str, dict] | None = None, listing: Any = "default",
                 body: str = "", created: str = "2026-12-05T11:00:00Z") -> None:
        super().__init__(tfx.REPO, deadline_seconds=60)
        self.blobs, self.runs, self.listing, self.body, self.created = blobs, runs or {}, listing, body, created

    def raw(self, path: str) -> str | None:
        route = path.removeprefix(f"repos/{tfx.REPO}/")
        if route.startswith("issues?"):
            return "[]"
        if route.startswith("issues/"):
            return json.dumps({"body": self.body})
        if route.startswith("actions/workflows/gpu-macos.yml/runs?"):
            if self.listing is None:
                return None
            return json.dumps({"workflow_runs": [{"id": int(k), "created_at": self.created} for k in self.blobs]})
        if route.startswith("actions/artifacts?name="):
            run = route.split("=", 1)[1].split("&")[0].removeprefix(fx.VERDICT_ARTIFACT + "-")
            if run not in self.blobs:
                return json.dumps({"artifacts": []})
            return json.dumps({"artifacts": [{"id": int(run), "name": fx.verdict_artifact(run), "expired": False,
                                              "workflow_run": {"id": int(run) + 100000}}]})
        if route.startswith("actions/runs/"):
            run = route.split("/")[2]
            if int(run) >= 100000:
                return json.dumps({"id": int(run), "event": "workflow_run", "path": fx.SHADOW_JUDGE_PATH,
                                   "status": "completed", "conclusion": "success",
                                   "head_branch": "main", "repository": {"full_name": tfx.REPO},
                                   "head_repository": {"full_name": tfx.REPO}})
            base = {"id": int(run), "event": "merge_group", "path": fx.WORKFLOW_PATH,
                    "repository": {"full_name": tfx.REPO}, "head_repository": {"full_name": tfx.REPO}}
            return json.dumps({**base, **self.runs.get(run, {})})
        return None

    def raw_bytes(self, path: str) -> bytes | None:
        return self.blobs.get(path.split("/")[-2])


class EvidenceTests(unittest.TestCase):
    START = fx.parse_time("2026-12-05T00:00:00Z")

    def holds(self, records: dict[str, dict], cited: list[str] | None = None, **kw: Any) -> bool:
        body = fq.issue_body(SIG, self.START, cited or sorted(records), tfx.REPO)
        q = fq.parse_issue({"number": 7, "body": body, "created_at": fx.iso(self.START), "state": "open",
                            "labels": [], "user": {"login": fq.BOT_LOGIN}})
        events = kw.pop("events", {})
        return fq.excusals_hold(RecordApi({k: SweepTests.zip(v) for k, v in records.items()},
                                          runs={k: {"event": e} for k, e in events.items()}, body=body), q)

    def recs(self, groups: list[list[int]], **kw: Any) -> dict[str, dict]:
        return {str(i + 1): record(str(i + 1), self.START - dt.timedelta(hours=i + 1), group=g, **kw)
                for i, g in enumerate(groups)}

    def test_three_trusted_excusals_from_distinct_groups_hold(self) -> None:
        self.assertTrue(self.holds(self.recs([[984], [983, 984], [1008]])))

    def test_evidence_that_does_not_hold(self) -> None:
        good = self.recs([[984], [983, 984], [1008]])
        late = dict(good, **{"3": record("3", self.START + dt.timedelta(hours=1), group=[1008])})
        old = dict(good, **{"3": record("3", self.START - dt.timedelta(days=8), group=[1008])})
        cases = {
            "one group requeued": (self.recs([[984], [984], [984]]), None, {}),
            "a quarantine excusal": (self.recs([[1], [2], [3]], by="quarantine"), None, {}),
            "another signature": (self.recs([[1], [2], [3]], sig=fx.Signature(SIG.test, SIG.file, 115,
                                                                               SIG.assertion, SIG.case)), None, {}),
            "decided after the quarantine began": (late, None, {}),
            "outside the window": (old, None, {}),
            "two runs cited": (good, ["1", "2"], {}),
            "a cited run without a record": (good, ["1", "2", "9"], {}),
            "a pull_request run": (good, None, {"events": {"2": "pull_request"}}),
        }
        for name, (records, cited, kw) in cases.items():
            with self.subTest(name):
                self.assertFalse(self.holds(records, cited, **kw))


if __name__ == "__main__":
    unittest.main()
