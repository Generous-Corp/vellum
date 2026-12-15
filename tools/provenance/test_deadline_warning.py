#!/usr/bin/env python3
"""Window and issue lifecycle tests for the observatory deadline warning."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parent))
import deadline_warning  # noqa: E402
import observatory  # noqa: E402
import overdue_events  # noqa: E402

LOOKUP = lambda repository, commit: "pr-author"  # noqa: E731
DEADLINE = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
EVENT_ID = "pulp-" + "c" * 40
BUDGETS = """observatory:
  security_or_p0_classification_hours: 24
  ordinary_framework_classification_business_days: 3
  other_classification_days: 7
  maximum_pending_events: 20
  maximum_overdue_events: 0
  maximum_pending_event_age_days: 70
  maximum_repeated_generic_fixes: 2
  maximum_framework_effort_percent: 15
"""


def summary_at(hours_before_deadline: float, event_class: str = "documentation",
               api_deltas: list[str] | None = None, rationale: str = "r") -> dict[str, object]:
    """overdue_events output for one pending event whose deadline is DEADLINE."""
    discovered = DEADLINE - timedelta(days=7 if event_class == "documentation" else 3)
    now = DEADLINE - timedelta(hours=hours_before_deadline)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / observatory.BUDGETS_PATH).parent.mkdir(parents=True, exist_ok=True)
        (root / observatory.BUDGETS_PATH).write_text(BUDGETS)
        events = root / observatory.EVENTS_PATH
        events.mkdir(parents=True, exist_ok=True)
        event = {
            "class": event_class, "contract_keys": [], "contract_tests": [], "direction": "Pulp-to-framework",
            "discovered_at": observatory.utc_text(discovered), "disposition": "pending",
            "effort_minutes": 0, "event_id": EVENT_ID, "include_dependency_deltas": [], "kind": "observation",
            "linked_commits": [], "linked_pull_requests": [], "mapped_contracts": [], "mapped_paths": [],
            "owner": "@danielraffel", "patch_id": None, "rationale": rationale, "rename_candidates": [],
            "scan_cursor": {"from_commit": "a" * 40, "to_commit": "b" * 40}, "schema_api_deltas": api_deltas or [],
            "schema_version": 1, "severity": None, "shared_contract_release_blocker": False,
            "source_commit": "c" * 40, "source_repository": "Generous-Corp/pulp", "transitive_paths": [],
        }
        (events / f"{EVENT_ID}.yaml").write_text(json.dumps(event) + "\n")
        return overdue_events.overdue(root, now)


class WindowTests(unittest.TestCase):
    def test_no_warning_at_25_hours(self) -> None:
        self.assertEqual(summary_at(25)["due_soon"], [])

    def test_warning_at_23_hours(self) -> None:
        (row,) = summary_at(23)["due_soon"]
        self.assertEqual((row["event_id"], row["source_commit"], row["urgent"]), (EVENT_ID, "c" * 40, False))

    def test_urgent_at_3_hours(self) -> None:
        (row,) = summary_at(3)["due_soon"]
        self.assertTrue(row["urgent"])

    def test_overdue_event_is_not_due_soon(self) -> None:
        summary = summary_at(-1)
        self.assertEqual(summary["due_soon"], [])
        self.assertEqual(len(summary["overdue"]), 1)


class RoutingTests(unittest.TestCase):
    def test_routine_event_never_mentions_the_owner(self) -> None:
        for hours in (23, 3):
            body = deadline_warning.render(summary_at(hours)["due_soon"], LOOKUP)
            self.assertNotIn("@danielraffel", body)
            self.assertIn("`pr-author`", body)

    def test_schema_event_mentions_the_owner_at_24h_only(self) -> None:
        early = summary_at(23, "schema")["due_soon"]
        late = summary_at(3, "schema")["due_soon"]
        self.assertTrue(early[0]["needs_ruling"])
        self.assertIn("@danielraffel", deadline_warning.render(early, LOOKUP))
        self.assertNotIn("@danielraffel", deadline_warning.render(late, LOOKUP))
        for action in deadline_warning.plan(late, [{"number": 7, "title": deadline_warning.TITLE,
                                                    "body": deadline_warning.render(early, LOOKUP)}], LOOKUP):
            self.assertNotIn("@danielraffel", str(action))

    def test_api_change_mentions_the_owner_at_24h_only(self) -> None:
        early = summary_at(23, "correctness", ["Widget::draw"])["due_soon"]
        late = summary_at(3, "correctness", ["Widget::draw"])["due_soon"]
        self.assertTrue(early[0]["needs_ruling"])
        self.assertIn("@danielraffel", deadline_warning.render(early, LOOKUP))
        self.assertNotIn("@danielraffel", deadline_warning.render(late, LOOKUP))

    def test_api_class_needs_a_ruling_even_without_deltas(self) -> None:
        # The loader accepts no "api" class today; this pins the predicate
        # for the day one is added.
        import observatory_common  # noqa: PLC0415
        self.assertNotIn("api", observatory_common.CLASSES)
        source = Path(overdue_events.__file__).read_text()
        self.assertIn('{"schema", "security", "api"}', source)

    def test_issue_is_labelled_for_the_escalation_ladder(self) -> None:
        calls: list[tuple[str, ...]] = []
        deadline_warning.apply([{"op": "create", "body": "b"}], "o/r",
                               run=lambda *a, stdin=None: calls.append(a) or "")
        self.assertIn("shipyard:needs-agent", calls[0])


class IssueTests(unittest.TestCase):
    def test_open_issues_reads_every_api_page(self) -> None:
        pages = [[{"number": 7, "title": "other"}],
                 [{"number": 301, "title": deadline_warning.TITLE, "body": "b"}]]
        with patch.object(deadline_warning, "gh", return_value=json.dumps(pages)) as mocked:
            issues = deadline_warning.open_issues("o/r")
        self.assertEqual(issues, pages[0] + pages[1])
        mocked.assert_called_once_with("api", "--paginate", "--slurp",
                                       "repos/o/r/issues?state=open&per_page=100")

    def test_failed_issue_read_creates_nothing(self) -> None:
        failure = subprocess.CalledProcessError(1, "gh")
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(deadline_warning, "gh", side_effect=failure), \
                patch.object(deadline_warning, "apply") as apply, \
                patch("sys.stderr"):
            path = Path(temporary) / "s.json"
            path.write_text(json.dumps({"due_soon": summary_at(23)["due_soon"]}))
            self.assertEqual(deadline_warning.main(["--summary", str(path), "--repo", "o/r"]), 1)
        apply.assert_not_called()

    def issue(self, number: int, due_soon: list[dict[str, object]]) -> dict[str, object]:
        return {"number": number, "title": deadline_warning.TITLE, "body": deadline_warning.render(due_soon, LOOKUP)}

    def test_creates_one_issue_then_nothing_on_rerun(self) -> None:
        soon = summary_at(23)["due_soon"]
        (create,) = deadline_warning.plan(soon, [], LOOKUP)
        self.assertEqual(create["op"], "create")
        self.assertIn("pr-author", create["body"])
        self.assertNotIn("@danielraffel", create["body"])
        self.assertEqual(deadline_warning.plan(soon, [self.issue(7, soon)], LOOKUP), [])

    def test_nothing_to_do_without_warning(self) -> None:
        self.assertEqual(deadline_warning.plan([], []), [])

    def test_escalation_edits_once_and_mentions_owner(self) -> None:
        early, late = summary_at(23)["due_soon"], summary_at(3)["due_soon"]
        edit, comment = deadline_warning.plan(late, [self.issue(7, early)], LOOKUP)
        self.assertEqual((edit["op"], comment["op"]), ("edit", "comment"))
        self.assertIn("pr-author", comment["body"])
        self.assertNotIn("@danielraffel", comment["body"])
        self.assertEqual(deadline_warning.plan(late, [self.issue(7, late)], LOOKUP), [])

    def test_closes_when_event_resolves_or_goes_overdue(self) -> None:
        soon = summary_at(23)["due_soon"]
        (close,) = deadline_warning.plan([], [self.issue(7, soon)])
        self.assertEqual((close["op"], close["number"]), ("close", 7))

    def test_duplicates_are_closed(self) -> None:
        soon = summary_at(23)["due_soon"]
        actions = deadline_warning.plan(soon, [self.issue(9, soon), self.issue(7, soon)], LOOKUP)
        self.assertEqual([(a["op"], a["number"]) for a in actions], [("close", 9)])

    def test_apply_issues_gh_calls(self) -> None:
        calls: list[tuple[str, ...]] = []
        deadline_warning.apply([{"op": "create", "body": "b"}, {"op": "close", "number": 3, "comment": "c"}],
                               "o/r", run=lambda *a, stdin=None: calls.append(a) or "")
        self.assertEqual([c[:2] for c in calls], [("issue", "create"), ("issue", "close")])


class TrackingIssueTests(unittest.TestCase):
    SUBJECT = lambda self, repository, commit: "Add the thing"  # noqa: E731

    def test_a_near_deadline_event_names_its_commit_due_date_and_action(self) -> None:
        soon = summary_at(23)["due_soon"]
        (create,) = deadline_warning.plan(soon, [], LOOKUP, self.SUBJECT)
        body = create["body"]
        self.assertIn("`" + "c" * 9 + "` Add the thing", body)
        self.assertIn("2026-11-20T12:00:00Z", body)
        self.assertIn("a disposition", body)

    def test_a_subject_cannot_break_the_table(self) -> None:
        soon = summary_at(23)["due_soon"]
        for subject in ("Handle A | B", "Fix `code` here", "two\nlines | and `ticks`"):
            body = deadline_warning.render(soon, LOOKUP, lambda repository, commit, s=subject: s)
            row = [line for line in body.splitlines() if line.startswith("| " + EVENT_ID)]
            with self.subTest(subject=subject):
                self.assertEqual(len(row), 1)
                cells = row[0].replace("\\|", "").split("|")
                self.assertEqual(len(cells), 9)  # 7 columns between 8 bars, plus the empty ends
        self.assertIn("Handle A \\| B", deadline_warning.render(soon, LOOKUP, lambda r, c: "Handle A | B"))

    def test_nothing_pending_closes_the_open_issue_and_otherwise_does_nothing(self) -> None:
        issue = {"number": 7, "title": deadline_warning.TITLE, "body": "old"}
        (close,) = deadline_warning.plan([], [issue], None, None, [], None)
        self.assertEqual((close["op"], close["number"]), ("close", 7))
        self.assertEqual(deadline_warning.plan([], [], None, None, [], None), [])

    def test_a_pending_count_at_the_warning_level_opens_the_issue_with_every_event(self) -> None:
        row = summary_at(60)["pending"][0]
        pressure = {"count": 15, "warning": 15, "limit": 20}
        (create,) = deadline_warning.plan([], [], LOOKUP, self.SUBJECT, [row], pressure)
        self.assertIn("15 observations are pending", create["body"])
        self.assertIn("limit 20", create["body"])
        self.assertIn(EVENT_ID, create["body"])
        self.assertIn("a disposition", create["body"])

    def test_a_pending_count_below_the_warning_level_opens_nothing(self) -> None:
        self.assertEqual(deadline_warning.plan([], [], None, None, summary_at(60)["pending"], None), [])

    def test_the_summary_reports_the_count_and_the_policy_levels(self) -> None:
        summary = summary_at(60)
        self.assertEqual((summary["pending_count"], summary["pending_limit"]), (1, 20))
        self.assertIn("pending_warning", summary)




class OwnerEscalationTests(unittest.TestCase):
    UNREVIEWED = "Human classification required; discovery is not a port decision."

    def escalation(self, hours_before_deadline: float, rationale: str = UNREVIEWED) -> list[dict[str, object]]:
        return summary_at(hours_before_deadline, "rendering", rationale=rationale)["owner_escalation"]

    # A rendering event has a 72 hour window (3 days before the deadline); 75% of it has passed at 18 hours left.
    def test_an_unclassified_event_is_escalated_once_75_percent_of_its_window_has_passed(self) -> None:
        self.assertEqual([row["event_id"] for row in self.escalation(17)], [EVENT_ID])

    def test_an_event_early_in_its_window_is_not_escalated(self) -> None:
        self.assertEqual(self.escalation(40), [])

    def test_an_event_a_person_already_reviewed_is_not_escalated(self) -> None:
        self.assertEqual(self.escalation(17, "Vellum-native build plumbing, reviewed."), [])

    def test_an_overdue_event_is_left_to_the_overdue_issue(self) -> None:
        self.assertEqual(self.escalation(-1), [])

    def test_the_owner_issue_names_each_event_and_the_one_line_ruling(self) -> None:
        rows = self.escalation(17)
        actions = deadline_warning.plan_owner(rows, [])
        self.assertEqual([a["op"] for a in actions], ["create"])
        self.assertEqual(actions[0]["label"], "owner-decision")
        self.assertIn(EVENT_ID, actions[0]["body"])
        self.assertIn(f"`classify {EVENT_ID} <disposition>`", actions[0]["body"])
        self.assertNotIn("framework-only`", actions[0]["body"].split("|")[-2])
        self.assertIn("@danielraffel", actions[0]["body"])

    def test_a_rerun_changes_nothing_and_an_empty_list_closes_the_issue(self) -> None:
        rows = self.escalation(17)
        body = deadline_warning.plan_owner(rows, [])[0]["body"]
        issue = {"number": 7, "title": deadline_warning.OWNER_TITLE, "body": body}
        self.assertEqual(deadline_warning.plan_owner(rows, [issue]), [])
        closing = deadline_warning.plan_owner([], [issue])
        self.assertEqual([(a["op"], a["number"]) for a in closing], [("close", 7)])

    def test_the_owner_issue_is_created_with_its_own_title_and_label(self) -> None:
        calls: list[tuple[str, ...]] = []
        deadline_warning.apply(deadline_warning.plan_owner(self.escalation(17), []), "o/r",
                               run=lambda *a, stdin=None: calls.append(a) or "")
        self.assertIn(deadline_warning.OWNER_TITLE, calls[0])
        self.assertIn("owner-decision", calls[0])
        self.assertNotIn("shipyard:needs-agent", calls[0])


if __name__ == "__main__":
    unittest.main()
