#!/usr/bin/env python3
"""Replay the 2026-12-04 merge-queue history through scripts/flake_exoneration.py.

scripts/fixtures/flake/replay holds the untrimmed captures behind the small
unit fixture: the full-suite ctest output of all eight
vellum.framework.plugin-view-host-reentrant-paint ejections and of pull
request run 47426831457, the 13 pull_request runs that failed the same way,
the merge-group runs that proved main's tips, and the GitHub API answers
about each (changed files, ancestry, pull request numbers). The job logs keep
every result line; only timestamps, the renderer's [pulp:info] lines and
ctest's dot leaders are shortened. These tests run the parser and the
history checks of scripts/test_flake_exoneration.py over all of it.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_flake_exoneration as tfx  # noqa: E402

REPLAY = Path(__file__).resolve().parent / "fixtures/flake/replay"


def load() -> tuple[dict, dict]:
    evidence = json.loads((REPLAY / "evidence.json").read_text(encoding="utf-8"))
    logs: dict[str, str] = {}
    for path in sorted(REPLAY.glob("logs-*.json")):
        logs.update(json.loads(path.read_text(encoding="utf-8"))["logs"])
    return evidence, logs


SAVED = {}


def setUpModule() -> None:
    evidence, logs = load()
    for name in ("EVIDENCE", "LOGS", "WOULD_EXCUSE", "NOT_EXCUSED"):
        SAVED[name] = getattr(tfx, name)
    tfx.EVIDENCE, tfx.LOGS = evidence, logs
    # All eight ejections: six corroborated, the first before any corroboration
    # existed, and one where another test also failed.
    tfx.WOULD_EXCUSE = {"47309585773": [990, 997], "47318600741": [990, 997], "47332852224": [990, 997],
                        "47369395006": [990, 997], "47416266583": [990, 997], "47427265715": [997, 1014]}
    tfx.NOT_EXCUSED = {"47281471301": "failed on 0 other pull request", "47294219960": "2 failed CHECK lines"}


def tearDownModule() -> None:
    for name, value in SAVED.items():
        setattr(tfx, name, value)


class ReplayFixtureTests(unittest.TestCase):
    def test_the_replay_covers_every_ejection_and_each_file_stays_small(self) -> None:
        evidence, logs = load()
        self.assertEqual(sorted(evidence["groups"]), sorted({*tfx.WOULD_EXCUSE, *tfx.NOT_EXCUSED}))
        for run in evidence["groups"]:
            self.assertIn(f"{run}.suite", logs)
        for path in REPLAY.glob("*.json"):
            self.assertLess(path.stat().st_size, 200_000, path.name)

    def test_the_unit_fixture_is_a_subset_of_the_replay(self) -> None:
        unit = json.loads((Path(__file__).resolve().parent / "fixtures/flake/unit.json")
                          .read_text(encoding="utf-8"))["evidence"]
        evidence, _ = load()
        for key in ("groups", "pr_runs", "pr_files", "main_proofs"):
            for name, value in unit[key].items():
                self.assertEqual(evidence[key][name], value, f"{key}/{name}")


class ReplayParserTests(tfx.ParserTests):
    pass


class ReplayHistoryTests(tfx.RealHistoryTests):
    pass


if __name__ == "__main__":
    unittest.main()
