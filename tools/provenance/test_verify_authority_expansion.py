#!/usr/bin/env python3
"""Negative controls for the non-authoritative expansion proposal."""

from __future__ import annotations

import builtins
import copy
import functools
import importlib.util
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from .scratch_dir import scratch_dir
except ImportError:  # Direct script execution.
    import sys
    sys.path.append(str(Path(__file__).resolve().parent))  # -I drops the script dir; append keeps the standard library first
    from scratch_dir import scratch_dir

try:
    from .git_test_environment import disable_auto_maintenance
except ImportError:  # Direct script execution.
    import sys
    sys.path.append(str(Path(__file__).resolve().parent))  # -I drops the script dir; append keeps the standard library first
    from git_test_environment import disable_auto_maintenance

disable_auto_maintenance()


SCRIPT = Path(__file__).with_name("verify_authority_expansion.py")
SPEC = importlib.util.spec_from_file_location("verify_authority_expansion", SCRIPT)
assert SPEC and SPEC.loader
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)
ROOT = Path(__file__).resolve().parents[2]


def _is_partial_clone(root: Path) -> bool:
    configured = False
    for key in ("extensions.partialclone", "remote.origin.promisor"):
        done = subprocess.run(
            ["git", "-C", str(root), "config", "--get", key],
            check=False,
            capture_output=True,
            text=True,
        )
        if done.returncode == 0 and done.stdout.strip() not in ("", "false"):
            configured = True
            break
    if not configured:
        return False

    objects = subprocess.run(
        ["git", "-C", str(root), "rev-list", "--objects", "--all", "--missing=print"],
        check=False,
        capture_output=True,
        text=True,
    )
    return objects.returncode != 0 or any(
        line.startswith("?") for line in objects.stdout.splitlines()
    )


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Several tests clone this checkout and walk commit trees. In a
        # partial (blob-filtered) clone those trees are missing, so the
        # verifier reports "cannot resolve commit tree" and the assertions
        # fail with a misleading message. Fail once, with the cause.
        if _is_partial_clone(ROOT):
            raise AssertionError(
                f"{ROOT} is a partial (filtered) clone; these tests need every "
                "tree and blob. Use a full clone, or run "
                "'git fetch --refetch --no-filter origin' first so missing "
                "objects are restored."
            )

    def _partial_clone_fixture(self) -> Path:
        temporary_directory = scratch_dir(
            prefix="authority-partial-clone-", dir=ROOT.parent
        )
        self.addCleanup(temporary_directory.cleanup)
        temporary = Path(temporary_directory.name)
        origin = temporary / "origin.git"
        root = temporary / "checkout"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "tests@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "authority tests"], check=True)
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", str(origin)], check=True)
        payload = root / "payload.txt"
        payload.write_text("payload\n")
        subprocess.run(["git", "-C", str(root), "add", "payload.txt"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(root), "push", "origin", "HEAD:main"], check=True, capture_output=True)
        blob = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD:payload.txt"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        object_path = root / ".git" / "objects" / blob[:2] / blob[2:]
        object_path.unlink()
        subprocess.run(
            ["git", "-C", str(root), "config", "extensions.partialclone", "origin"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(root), "config", "remote.origin.promisor", "true"],
            check=True,
        )
        return root

    def test_full_clone_is_not_partial(self) -> None:
        with scratch_dir(
            prefix="authority-full-clone-", dir=ROOT.parent
        ) as directory:
            root = Path(directory)
            subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
            self.assertFalse(_is_partial_clone(root))

    def test_partial_clone_with_missing_object_is_partial(self) -> None:
        root = self._partial_clone_fixture()
        self.assertTrue(_is_partial_clone(root))

    def test_refetch_remedy_clears_partial_clone_predicate(self) -> None:
        root = self._partial_clone_fixture()
        subprocess.run(
            ["git", "-C", str(root), "fetch", "--refetch", "--no-filter", "origin"],
            check=True,
            capture_output=True,
        )
        self.assertFalse(_is_partial_clone(root))

    def test_set_up_class_reports_partial_clone_diagnostic(self) -> None:
        root = self._partial_clone_fixture()
        with mock.patch(__name__ + ".ROOT", root):
            with self.assertRaisesRegex(
                AssertionError,
                r"partial \(filtered\) clone.*git fetch --refetch --no-filter origin",
            ):
                type(self).setUpClass()

    def exact_boundary_acknowledgement(
        self,
        *,
        pulp_commit: str = "4" * 40,
        pulp_digest: str = "5" * 64,
        amendment_commit: str = "6" * 40,
    ) -> dict:
        return {
            "schema_version": 1,
            "kind": "full-design-import-render-exact-boundary-acknowledgement",
            "acknowledgement_id": "full-design-import-render-v1-exact-boundary-acknowledgement-1",
            "amendment_id": "full-design-import-render-v1-exact-boundary-amendment-1",
            "state": "acknowledged",
            "acknowledged_at": "2026-11-30T00:00:00Z",
            "acknowledged_by": "@danielraffel",
            "authority_effect": "exact-path-implementation-authority-activated",
            "implementation_authority": "authorized-for-matrix-exact-routes",
            "coordinates": {
                "pulp_repository": "Generous-Corp/pulp",
                "pulp_acceptance_merge_commit": pulp_commit,
                "pulp_acceptance_path": ".github/vellum-expansion-watch/full-design-import-render-v1/exact-boundary-acceptance-1.json",
                "pulp_acceptance_sha256": pulp_digest,
                "vellum_delivery_repository": "danielraffel/vellum",
                "vellum_amendment_merge_commit": amendment_commit,
                "amendment_path": verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
                "amendment_sha256": verifier.EXPECTED_BOUNDARY_AMENDMENT_SHA256,
                "matrix_merge_commit": "bbe187d581f3f021a25b3ebd01332f89bbde142e",
                "matrix_path": verifier.MATRIX_PATH.as_posix(),
                "matrix_sha256": verifier.EXPECTED_MATRIX_SHA256,
            },
            "repository_roles": {
                "authority_repository": "Generous-Corp/vellum",
                "temporary_private_delivery_repository": "danielraffel/vellum",
                "delivery_repository_is_authority": False,
            },
            "gates": {
                "only_matrix_exact_routes_authorized": True,
                "unlisted_pulp_paths_remain_pulp_owned": True,
                "retained_boundary_cells_remain_pulp_owned": True,
                "promotion_attestation_required_before_parity_release": True,
                "pulp_consumption_authorized": False,
            },
        }

    def promotion_attestation(
        self, acknowledgement_sha256: str, *, commit: str = "1" * 40,
        tree: str = "2" * 40, completion_sha256: str = "4" * 64,
    ) -> dict:
        snapshot = {"schema_version": 3, "kind": "github-open-pull-request-snapshot", "repositories": []}
        return {
            "schema_version": 1,
            "kind": "vellum-authority-promotion-attestation",
            "attestation_id": "full-design-import-render-v1-authority-promotion-1",
            "state": "attested",
            "attested_at": "2026-12-01T00:00:00Z",
            "attested_by": "@danielraffel",
            "authority_repository": "Generous-Corp/vellum",
            "delivery_repository": "danielraffel/vellum",
            "promotion_mode": "exact-mirror",
            "authority_commit": commit,
            "delivery_commit": commit,
            "authority_tree": tree,
            "delivery_tree": tree,
            "exact_boundary_amendment_id": "full-design-import-render-v1-exact-boundary-amendment-1",
            "exact_boundary_amendment_sha256": verifier.EXPECTED_BOUNDARY_AMENDMENT_SHA256,
            "exact_boundary_acknowledgement_id": "full-design-import-render-v1-exact-boundary-acknowledgement-1",
            "exact_boundary_acknowledgement_sha256": acknowledgement_sha256,
            "parity_completion_id": "full-design-import-render-v1-parity-completion-1",
            "parity_completion_sha256": completion_sha256,
            "parity_release_source_commit": commit,
        }

    def pulp_exact_boundary_acceptance(
        self, acknowledgement: dict, *, pulp_main_commit: str = "7" * 40,
        projection_sha256: str = "9" * 64,
        router_sha256: str = "a" * 64,
        router_test_sha256: str = "b" * 64,
        router_dependency_sha256: str = "c" * 64,
    ) -> dict:
        coordinates = acknowledgement["coordinates"]
        return {
            "schema_version": 1,
            "kind": "full-design-import-render-exact-boundary-acceptance",
            "acceptance_id": "full-design-import-render-v1-exact-boundary-acceptance-1",
            "state": "accepted",
            "accepted_at": "2026-11-29T00:00:00Z",
            "accepted_by": "@danielraffel",
            "pulp_repository": "Generous-Corp/pulp",
            "counterpart": {
                "repository": "danielraffel/vellum",
                "amendment_id": "full-design-import-render-v1-exact-boundary-amendment-1",
                "amendment_merge_commit": coordinates["vellum_amendment_merge_commit"],
                "amendment_path": verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
                "amendment_sha256": verifier.EXPECTED_BOUNDARY_AMENDMENT_SHA256,
                "matrix_merge_commit": "bbe187d581f3f021a25b3ebd01332f89bbde142e",
                "matrix_path": verifier.MATRIX_PATH.as_posix(),
                "matrix_sha256": verifier.EXPECTED_MATRIX_SHA256,
            },
            "refresh": {
                "audited_at": "2026-11-29T00:00:00Z",
                "pulp_main_commit": pulp_main_commit,
                "open_pr_audit_complete": True,
                "open_pr_rows": [],
                "open_vellum_overlap_count": 0,
            },
            "routing_projection": {
                "path": verifier.PULP_OWNERSHIP_PATH,
                "sha256": projection_sha256,
                "schema_version": 3,
                "expansion_id": "full-design-import-render-v1",
                "route_set_sha256": verifier.canonical_sha256(
                    verifier.exact_route_rows(
                        json.loads((ROOT / verifier.MATRIX_PATH).read_text()),
                        json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text()),
                    )
                ),
                "router_path": ".agents/skills/pulp-vellum-change-routing/scripts/route_change.py",
                "router_sha256": router_sha256,
                "router_contract_test_path": ".agents/skills/pulp-vellum-change-routing/scripts/test_route_change.py",
                "router_contract_test_sha256": router_test_sha256,
                "router_dependency_path": ".agents/skills/pulp-vellum-change-routing/scripts/routing_evidence.py",
                "router_dependency_sha256": router_dependency_sha256,
                "router_contract_check": {
                    "name": "vellum-routing-contract",
                    "app_id": 15368,
                    "workflow_path": ".github/workflows/vellum-routing-contract.yml",
                    "event": "push",
                    "branch": "main",
                    "contract_scope": "full-bound-router-contract-suite",
                    "required_case_ids": verifier.REQUIRED_PULP_ROUTER_CASES,
                },
            },
            "authority_effect": "none",
            "implementation_authority": (
                "forbidden-until-vellum-exact-boundary-acknowledged"
            ),
            "gates": {
                "exact_matrix_routes_accepted": True,
                "refreshed_open_pr_audit_complete": True,
                "vellum_acknowledgement_required": True,
                "source_work_authorized": False,
                "pulp_consumption_authorized": False,
            },
        }

    @staticmethod
    def open_pr_snapshot(*pulls: dict, retired: bool = False) -> dict:
        grouped = {
            "Generous-Corp/pulp": [],
            "Generous-Corp/vellum": [],
        }
        if not retired:
            grouped["danielraffel/vellum"] = []
        for pull in pulls:
            grouped[pull["repository"]].append({
                "number": pull["number"],
                "base_commit": pull.get("base_commit", "f" * 40),
                "merge_base_commit": pull.get("merge_base_commit", "e" * 40),
                "head_commit": pull["head_commit"],
                "paths": sorted(pull["paths"]),
                "diff_path_count": pull.get("diff_path_count", len(pull["paths"])),
                "landability": pull.get("landability", "landable"),
                "landability_reason": pull.get("landability_reason", "in the merge queue"),
            })
        return {
            "schema_version": 3,
            "kind": "github-open-pull-request-snapshot",
            "repositories": [
                {"repository": repository, "pulls": sorted(rows, key=lambda row: row["number"])}
                for repository, rows in sorted(grouped.items())
            ],
        }

    def pulp_ownership_projection(self) -> dict:
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        routes = verifier.exact_route_rows(matrix, amendment)
        return {
            "schema_version": 3,
            "framework_repository": "Generous-Corp/vellum",
            "slices": [],
            "expansions": [{
                "id": "full-design-import-render-v1",
                "state": "accepted-pending-vellum-acknowledgement",
                "accepted_at": "2026-11-29T00:00:00Z",
                "accepted_by": "@danielraffel",
                "amendment_id": "full-design-import-render-v1-exact-boundary-amendment-1",
                "matrix_id": "full-design-import-render-v1-compatibility-matrix",
                "matrix_sha256": verifier.EXPECTED_MATRIX_SHA256,
                "route_set_sha256": verifier.canonical_sha256(routes),
                "routes": routes,
            }],
        }

    def parity_completion(self, root: Path) -> dict:
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        routes = verifier.exact_route_rows(matrix, amendment)
        rows = []
        for cell in matrix["cells"]:
            if cell["status"] == cell["target_status"]:
                continue
            cell_id = cell["id"]
            paths = {}
            for role, key in (
                ("vellum_future_implementation", "implementation_paths"),
                ("vellum_future_proof", "proof_paths"),
            ):
                paths[key] = sorted(
                    row["path"] for row in routes
                    if row["repository"] == "Generous-Corp/vellum"
                    and {"cell_id": cell_id, "role": role} in row["cell_roles"]
                )
                for path in paths[key]:
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("completion fixture\n")
            rows.append({
                "cell_id": cell_id,
                "achieved_status": cell["target_status"],
                **paths,
                "required_checks": [
                    item["name"] for item in verifier.REQUIRED_PARITY_CHECKS
                ],
                "proof_executions": [
                    {
                        "path": path,
                        "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest(),
                        "check": "gpu-macos-arm64",
                        "test_id": (
                            verifier.CPP_PROOF_TEST_IDS.get(path)
                            or verifier.ARGUMENT_DRIVEN_PROOF_TEST_IDS.get(path)
                            or verifier.FIXTURE_PROOF_CONSUMERS.get(path)
                            or path
                        ),
                        "runner": (
                            "ctest-case"
                            if path in verifier.ARGUMENT_DRIVEN_PROOF_TEST_IDS
                            else {
                            ".py": "python-file", ".js": "node-test-file",
                            ".mjs": "node-test-file", ".cpp": "ctest-case",
                            ".zip": "fixture-consumer",
                            }[Path(path).suffix]
                        ),
                    }
                    for path in paths["proof_paths"]
                ],
            })
        return {
            "schema_version": 1,
            "kind": "full-design-import-render-parity-completion",
            "completion_id": "full-design-import-render-v1-parity-completion-1",
            "state": "complete",
            "completed_at": "2026-12-01T00:00:00Z",
            "completed_by": "@danielraffel",
            "matrix_id": "full-design-import-render-v1-compatibility-matrix",
            "matrix_merge_commit": "bbe187d581f3f021a25b3ebd01332f89bbde142e",
            "matrix_sha256": verifier.EXPECTED_MATRIX_SHA256,
            "required_check_runs": verifier.REQUIRED_PARITY_CHECKS,
            "cells": rows,
        }

    def init_git_repo(self, root: Path, *, remote: str) -> tuple[str, str]:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        subprocess.run(
            ["git", "-C", str(root), "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "fixture"], check=True)
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", remote], check=True)
        commit = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
        tree = subprocess.check_output(
            ["git", "-C", str(root), "show", "-s", "--format=%T", "HEAD"], text=True
        ).strip()
        return commit, tree

    def test_workflow_runs_and_retains_expansion_gate(self) -> None:
        workflow = (ROOT / ".github/workflows/provenance.yml").read_text()
        self.assertIn(
            "python3 -I tools/provenance/test_verify_authority_expansion.py",
            workflow,
        )
        self.assertIn(
            "python3 -I tools/provenance/verify_authority_expansion.py", workflow
        )
        self.assertIn("refs/tags/v[0-9]*", workflow)
        self.assertIn("--release-readiness", workflow)
        self.assertIn("repository: Generous-Corp/pulp", workflow)
        self.assertIn("Check out authoritative Pulp with full history", workflow)
        self.assertIn("ref: main", workflow)
        self.assertIn("Pin pull-request and queue Pulp reads to committed evidence", workflow)
        self.assertIn("github.event_name == 'pull_request'", workflow)
        self.assertIn("github.event_name == 'merge_group'", workflow)
        self.assertNotIn("danielraffel/vellum", workflow)
        self.assertIn("--pulp-root .exact-boundary-pulp", workflow)
        self.assertIn('--delivery-root "$GITHUB_WORKSPACE"', workflow)
        self.assertIn("--promotion-attestation", workflow)
        self.assertIn("--check-runs-json", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("checks: read", workflow)
        self.assertIn("gh api --method GET --paginate --slurp", workflow)
        self.assertIn("-f filter=all -F per_page=100", workflow)
        self.assertIn('"repos/$repository/pulls?state=open&per_page=100"', workflow)
        # The release-readiness evidence is collated by a tested script, not
        # inline Python, and the verifier reads exactly the files it writes.
        step = workflow[
            workflow.index("- name: Test authority protocol and negative controls"):
            workflow.index("- name: Resolve the exact authority lifecycle phase")
        ]
        self.assertNotIn("<<'PY'", step)
        self.assertNotIn("python3 -c", step)
        self.assertNotIn("for repository in Generous-Corp/", step)
        self.assertIn("python3 -I tools/provenance/test_collect_release_evidence.py", step)
        collect = "python3 -I tools/provenance/collect_release_evidence.py"
        for invocation in (
            f'open_pr_repositories_text="$({collect} repositories)"',
            f"{collect} merge-check-runs",
            '--pages "$RUNNER_TEMP/parity-check-run-pages.json"',
            '--pages "$RUNNER_TEMP/pulp-router-check-run-pages.json"',
            f"{collect} parity-run-ids",
            f"{collect} check-runs",
            '--output "$RUNNER_TEMP/parity-check-runs.json"',
            '--check-runs-json "$RUNNER_TEMP/parity-check-runs.json"',
            f"{collect} open-pr-numbers",
            f"{collect} pull-coordinates",
            f"{collect} merge-base-commit",
            f"{collect} commit-tree",
            f"{collect} open-pr-snapshot",
            '--output "$RUNNER_TEMP/open-pr-snapshot.json"',
            '--cursor-output "$RUNNER_TEMP/open-pr-cursor.json"',
            '--open-pr-snapshot-json "$RUNNER_TEMP/open-pr-snapshot.json"',
            f"{collect} live-cursor",
            f"{collect} moved-open-prs",
            f"{collect} open-pr-moves",
        ):
            self.assertIn(invocation, step)
        clean_workflow = (ROOT / ".github/workflows/readme-quick-start.yml").read_text()
        self.assertIn("push:\n    branches: [main]", clean_workflow)
        self.assertNotIn("VELLUM_DELIVERY_READER_TOKEN", workflow)
        self.assertNotIn("DELIVERY_READER_TOKEN", workflow)
        self.assertIn("release tag lacks an SSH-signed JSON message", workflow)
        self.assertIn("object_pairs_hook=strict_object", workflow)
        self.assertIn("promotion-release-tag-trust.json", workflow)
        self.assertGreaterEqual(workflow.count("authority-expansion-report.json"), 2)

    def test_sdk_release_mutations_require_exact_authority_provenance(self) -> None:
        gpu = (ROOT / ".github/workflows/gpu-macos.yml").read_text()
        workflow = (ROOT / ".github/workflows/sdk-release.yml").read_text()
        gate = workflow.index("- name: Require exact provenance readiness")
        publish = workflow.index(
            "- name: Publish only through live no-bypass controls"
        )
        self.assertLess(gate, publish)
        self.assertIn("contents: read", gpu)
        self.assertNotIn("gh release create", gpu)
        self.assertIn("permission-actions: read", workflow)
        self.assertIn(
            'test "$GITHUB_REPOSITORY" = Generous-Corp/vellum', workflow
        )
        # Immutable releases are read live at finalization; no committed
        # record stands in for that read.
        self.assertFalse((ROOT / "provenance/immutable-release-preflight.json").exists())
        self.assertIn('gh api "repos/$GITHUB_REPOSITORY/immutable-releases"', workflow)
        self.assertNotIn("provenance/immutable-release-preflight.json", workflow + gpu)
        self.assertIn("scripts/select_exact_provenance_run.py", workflow)
        self.assertIn("scripts/verify_exact_provenance_artifact.py", workflow)
        self.assertIn("promotion-release-tag-trust.json", workflow)
        self.assertIn('--tag-object-sha "$TAG_OBJECT_SHA"', workflow)
        provenance = (ROOT / ".github/workflows/provenance.yml").read_text()
        self.assertIn("python3 scripts/test_select_exact_provenance_run.py", provenance)
        self.assertIn("python3 scripts/test_verify_exact_provenance_artifact.py", provenance)
        # gpu-macos runs its release-source tests through the lane manifest.
        self.assertIn("scripts/run_ci_lane.py --lane release-source", gpu)
        lanes = json.loads((ROOT / "scripts/ci_lanes.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [e.get("script") for e in lanes["lanes"]["release-source"]].count(
                "scripts/test_select_exact_provenance_run.py"
            ),
            1,
        )
        self.assertIn('-f branch="$RELEASE_TAG"', workflow)
        self.assertIn('--head-sha "$SOURCE_COMMIT"', workflow)
        self.assertIn('test "$conclusion" = success', workflow)

    def copy(self) -> tuple[tempfile.TemporaryDirectory[str], Path, Path]:
        temporary = scratch_dir()
        root = Path(temporary.name)
        target = root / verifier.PROPOSAL_PATH
        target.parent.mkdir(parents=True)
        shutil.copy2(ROOT / verifier.PROPOSAL_PATH, target)
        shutil.copy2(
            ROOT / verifier.EXPANSIONS_ROOT / "README.md",
            root / verifier.EXPANSIONS_ROOT / "README.md",
        )
        addendum = root / verifier.ADDENDUM_PATH
        addendum.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / verifier.ADDENDUM_PATH, addendum)
        acknowledgement = root / verifier.ACKNOWLEDGEMENT_PATH
        acknowledgement.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / verifier.ACKNOWLEDGEMENT_PATH, acknowledgement)
        matrix = root / verifier.MATRIX_PATH
        matrix.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / verifier.MATRIX_PATH, matrix)
        boundary_amendment = root / verifier.BOUNDARY_AMENDMENT_PATH
        boundary_amendment.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / verifier.BOUNDARY_AMENDMENT_PATH, boundary_amendment)
        return temporary, root, target

    def mutate(self, callback) -> dict:
        data = json.loads((ROOT / verifier.PROPOSAL_PATH).read_text())
        callback(data)
        errors = verifier.validate(data)
        passed = not errors
        return {
            "status": "pass" if passed else "fail",
            "proposal_id": data.get("proposal_id") if passed else None,
            "authority_effect": data.get("authority_effect") if passed else None,
            "errors": errors,
        }

    def mutate_addendum(self, callback) -> dict:
        data = json.loads((ROOT / verifier.ADDENDUM_PATH).read_text())
        callback(data)
        errors = verifier.validate_addendum(data)
        return {
            "status": "pass" if not errors else "fail",
            "authority_effect": data.get("authority_effect") if not errors else None,
            "errors": errors,
        }

    def mutate_acknowledgement(self, callback) -> dict:
        data = json.loads((ROOT / verifier.ACKNOWLEDGEMENT_PATH).read_text())
        callback(data)
        errors = verifier.validate_acknowledgement(data)
        return {
            "status": "pass" if not errors else "fail",
            "authority_effect": data.get("authority_effect") if not errors else None,
            "errors": errors,
        }

    def mutate_matrix(self, callback) -> dict:
        data = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        callback(data)
        errors = verifier.validate_matrix(data)
        return {
            "status": "pass" if not errors else "fail",
            "authority_effect": data.get("authority_effect") if not errors else None,
            "errors": errors,
        }

    def mutate_boundary_amendment(self, callback) -> dict:
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        data = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        callback(data)
        errors = verifier.validate_boundary_amendment(data, matrix)
        return {
            "status": "pass" if not errors else "fail",
            "authority_effect": data.get("authority_effect") if not errors else None,
            "errors": errors,
        }

    def test_committed_proposal_passes_without_authority(self) -> None:
        report = verifier.verify(ROOT)
        acknowledgement = (ROOT / verifier.EXPANSIONS_ROOT
                           / "full-design-import-render-v1/exact-boundary-acknowledgement-1.json")
        if acknowledgement.is_file():
            # Once the exact-boundary acknowledgement has landed, the committed
            # tree no longer verifies on its own: binding the Pulp acceptance
            # needs Pulp's repository evidence, and that is the only error.
            self.assertEqual(report["status"], "fail")
            self.assertEqual(
                report["errors"],
                ["exact boundary acknowledgement: --pulp-root is required to verify acceptance"],
            )
            return
        self.assertEqual(report["status"], "pass", report["errors"])
        self.assertEqual(report["authority_effect"], "none")
        self.assertEqual(
            report["scope_addendum_id"],
            "full-design-import-render-v1-scope-addendum-1",
        )
        self.assertEqual(
            report["watch_acknowledgement_id"],
            "full-design-import-render-v1-watch-acknowledgement",
        )
        self.assertEqual(
            report["compatibility_matrix_id"],
            "full-design-import-render-v1-compatibility-matrix",
        )
        self.assertEqual(
            report["exact_boundary_amendment_id"],
            "full-design-import-render-v1-exact-boundary-amendment-1",
        )

    def test_boundary_amendment_is_inert_and_preserves_repository_roles(self) -> None:
        data = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        self.assertEqual(data["authority_effect"], "none")
        self.assertEqual(
            data["implementation_authority"],
            "forbidden-until-exact-boundary-acknowledged",
        )
        self.assertEqual(
            data["repository_roles"]["authority_repository"],
            "Generous-Corp/vellum",
        )
        self.assertFalse(
            data["repository_roles"]["delivery_repository_is_authority"]
        )
        self.assertFalse(
            data["repository_roles"]["delivery_work_authorized_by_this_amendment"]
        )
        self.assertEqual(
            data["repository_roles"]["required_exact_boundary_acknowledgement_id"],
            "full-design-import-render-v1-exact-boundary-acknowledgement-1",
        )
        self.assertTrue(
            data["repository_roles"][
                "transfer_or_exact_mirror_required_before_parity_release"
            ]
        )

    def test_font_authority_successor_uses_canonical_locked_assets(self) -> None:
        predecessor = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        successor = self._successor_fixture(predecessor)
        self.assertEqual(
            verifier.validate_boundary_amendment_successor(successor, predecessor), []
        )
        self.assertEqual(
            successor["exact_path_expansions"][0]["exact_paths"],
            [
                "assets/fonts/Inter-Regular.ttf",
                "assets/fonts/Jost-Bold.ttf",
                "assets/fonts/Jost-Medium.ttf",
                "assets/fonts/Jost-Regular.ttf",
                "assets/fonts/Jost-SemiBold.ttf",
                "assets/fonts/NotoSansArabic[wdth,wght].ttf",
                "assets/fonts/NotoSansJP[wght].ttf",
            ],
        )

    def _successor_fixture(self, predecessor: dict) -> dict:
        successor = copy.deepcopy(predecessor)
        successor.update(
            amendment_id="full-design-import-render-v1-exact-boundary-amendment-2",
            proposed_at="2026-12-22T00:00:00Z",
            repository_roles={
                **predecessor["repository_roles"],
                "required_exact_boundary_acknowledgement_id": (
                    "full-design-import-render-v1-exact-boundary-acknowledgement-2"
                ),
            },
            exact_path_expansions=[
                {
                    "cell_id": "render.text-runs-fonts-fallback",
                    "matrix_path": "runtime/assets/fonts",
                    "repository": "Generous-Corp/vellum",
                    "role": "vellum_future_implementation",
                    "exact_paths": [
                        "assets/fonts/Inter-Regular.ttf",
                        "assets/fonts/Jost-Bold.ttf",
                        "assets/fonts/Jost-Medium.ttf",
                        "assets/fonts/Jost-Regular.ttf",
                        "assets/fonts/Jost-SemiBold.ttf",
                        "assets/fonts/NotoSansArabic[wdth,wght].ttf",
                        "assets/fonts/NotoSansJP[wght].ttf",
                    ],
                }
            ],
        )
        return successor

    def test_successor_rejects_unknown_keys_and_invalid_routes(self) -> None:
        predecessor = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        mutations = (
            ("top_level", lambda value: value.update(injected_acknowledgement=True)),
            (
                "repository_roles",
                lambda value: value["repository_roles"].update(injected_role=True),
            ),
            (
                "expansion",
                lambda value: value["exact_path_expansions"][0].update(
                    injected_path_role=True
                ),
            ),
            ("amendment_id", lambda value: value.update(amendment_id="wrong")),
            ("state", lambda value: value.update(state="active")),
            (
                "roles_drift",
                lambda value: value["repository_roles"].update(
                    transfer_or_exact_mirror_required_before_parity_release=False
                ),
            ),
            (
                "paths_drift",
                lambda value: value["exact_path_expansions"][0]["exact_paths"].__setitem__(
                    0, "assets/fonts/Inter-Regular.ttf/extra"
                ),
            ),
        )
        for name, mutate in mutations:
            with self.subTest(name=name):
                successor = self._successor_fixture(predecessor)
                mutate(successor)
                self.assertTrue(
                    verifier.validate_boundary_amendment_successor(
                        successor, predecessor
                    ),
                    name,
                )

        errors = []
        verifier.exact_route_path(
            "assets/fonts/NotoSansArabic[unexpected].ttf", "test", errors
        )
        self.assertTrue(errors)

    def test_verify_runs_successor_validator_when_optional_file_is_present(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        predecessor = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        successor = self._successor_fixture(predecessor)
        successor["injected_acknowledgement"] = True
        path = root / verifier.SUCCESSOR_BOUNDARY_AMENDMENT_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(successor, indent=2) + "\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertTrue(
            any("boundary amendment successor" in error for error in report["errors"])
        )

    def test_boundary_amendment_authority_and_route_drift_fail(self) -> None:
        report = self.mutate_boundary_amendment(
            lambda data: data.update(authority_effect="transferred")
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["repository_roles"].update(
                delivery_repository_is_authority=True
            )
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["exact_path_routes"].update(
                unlisted_pulp_path_owner="Generous-Corp/vellum"
            )
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["exact_path_routes"].update(
                routed_cell_filter="all-cells"
            )
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["open_overlap_audit"].update(
                pulp_acceptance_must_refresh_open_prs=False
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_boundary_amendment_cannot_drop_retained_cell_or_release_gate(self) -> None:
        report = self.mutate_boundary_amendment(
            lambda data: data["exact_path_routes"]["retained_boundary_cells"].pop()
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["gates"].update(pulp_consumption_authorized=True)
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_boundary_amendment(
            lambda data: data["gates"].update(
                authority_promotion_attestation_required_for_release=False
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_boundary_routes_reject_prefix_or_glob_paths(self) -> None:
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        matrix["cells"][0]["vellum_future_implementation"][0] = "authoring/**"
        errors = verifier.validate_boundary_amendment(amendment, matrix)
        self.assertTrue(any("exact path" in error for error in errors))
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        next(
            cell
            for cell in matrix["cells"]
            if cell["id"] == "render.text-runs-fonts-fallback"
        )["vellum_future_implementation"][0] = "runtime/assets/unlisted-fonts"
        errors = verifier.validate_boundary_amendment(amendment, matrix)
        self.assertTrue(any("directory-shaped path" in error for error in errors))
        for malformed in ({}, []):
            matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
            matrix["cells"][0]["vellum_future_implementation"][0] = malformed
            errors = verifier.validate_boundary_amendment(amendment, matrix)
            self.assertTrue(errors)

    def test_boundary_maintenance_allowance_is_prospective_only(self) -> None:
        data = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        row = data["interim_maintenance"][0]
        self.assertFalse(row["authorized_by_this_amendment"])
        self.assertIn("after-exact-boundary-acknowledgement", row["disposition"])
        report = self.mutate_boundary_amendment(
            lambda value: value["interim_maintenance"][0].update(
                authorized_by_this_amendment=True
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_boundary_amendment_byte_drift_fails(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        amendment = root / verifier.BOUNDARY_AMENDMENT_PATH
        amendment.write_bytes(amendment.read_bytes() + b"\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(
            any("exact-boundary amendment differs" in error for error in report["errors"])
        )

    def test_matrix_freezes_required_routes_without_authority(self) -> None:
        data = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        cells = {cell["id"]: cell for cell in data["cells"]}
        self.assertEqual(data["authority_effect"], "none")
        self.assertEqual(cells["source.agent-html-chromium"]["status"], "partial")
        self.assertEqual(cells["source.agent-html-chromium"]["target_status"], "supported")
        self.assertEqual(cells["source.figma-local-fig"]["target_status"], "supported")
        self.assertEqual(cells["source.figma-rest"]["target_status"], "supported")
        self.assertEqual(cells["source.figma-mcp-context"]["target_status"], "supported")
        self.assertEqual(cells["harness.capture-native-and-web"]["status"], "partial")
        self.assertEqual(
            cells["render.skia-graphite-dawn-macos15-arm64"]["status"],
            "supported",
        )
        self.assertEqual(
            cells["boundary.non-macos-arm64-platform-adoption"]["status"],
            "not-applicable",
        )
        self.assertEqual(cells["boundary.audio-dsp-harness"]["status"], "rejected-by-contract")

    def test_supported_vellum_paths_resolve_at_pinned_commit(self) -> None:
        data = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        self.assertEqual(verifier.validate_matrix_repository_paths(ROOT, data), [])
        cell = next(
            row for row in data["cells"] if row["id"] == "source.canonical-design-ir"
        )
        cell["vellum_future_implementation"] = ["missing/supported-owner.cpp"]
        errors = verifier.validate_matrix_repository_paths(ROOT, data)
        self.assertTrue(any("supported path does not exist" in error for error in errors))

    def test_production_verify_requires_git_head_for_path_resolution(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        report = verifier.verify(root)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("Git HEAD is required" in error for error in report["errors"]))

    def test_matrix_authority_and_consumption_claims_fail(self) -> None:
        report = self.mutate_matrix(lambda d: d.update(authority_effect="transferred"))
        self.assertEqual(report["status"], "fail")
        report = self.mutate_matrix(
            lambda d: d["gates"].update(pulp_consumption_authorized=True)
        )
        self.assertEqual(report["status"], "fail")

    def test_matrix_closed_vocabulary_fields_reject_non_string_values(self) -> None:
        for field in ("family", "status", "target_status"):
            for value in ({}, []):
                with self.subTest(field=field, value_type=type(value).__name__):
                    report = self.mutate_matrix(
                        lambda data, field=field, value=value: data["cells"][0].update(
                            {field: value}
                        )
                    )
                    self.assertEqual(report["status"], "fail")
                    self.assertTrue(report["errors"])

    def test_matrix_cannot_drop_chromium_or_weaken_required_target(self) -> None:
        report = self.mutate_matrix(
            lambda d: d["cells"].__setitem__(
                slice(None),
                [cell for cell in d["cells"] if cell["id"] != "source.agent-html-chromium"],
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_release_readiness_rejects_partial_cells(self) -> None:
        data = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        errors = verifier.validate_release_readiness(ROOT, data, amendment)
        self.assertTrue(any("versioned parity completion" in error for error in errors))
        self.assertTrue(any("workflow-run evidence" in error for error in errors))
        for cell in data["cells"]:
            cell["status"] = cell["target_status"]
        errors = verifier.validate_release_readiness(ROOT, data, amendment)
        self.assertTrue(any("versioned parity completion" in error for error in errors))
        self.assertTrue(any("promotion attestation" in error for error in errors))

    def test_release_readiness_accepts_valid_promotion_evidence(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        acknowledgement = root / verifier.EXPANSIONS_ROOT / (
            "full-design-import-render-v1/exact-boundary-acknowledgement-1.json"
        )
        acknowledgement.write_text(
            json.dumps(self.exact_boundary_acknowledgement()) + "\n"
        )
        digest = hashlib.sha256(acknowledgement.read_bytes()).hexdigest()
        completion = root / verifier.PARITY_COMPLETION_PATH
        completion_data = self.parity_completion(root)
        completion.write_text(json.dumps(completion_data) + "\n")
        completion_digest = hashlib.sha256(completion.read_bytes()).hexdigest()
        authority_commit, authority_tree = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        delivery_temporary = scratch_dir()
        self.addCleanup(delivery_temporary.cleanup)
        delivery_root = Path(delivery_temporary.name) / "vellum"
        subprocess.run(
            ["git", "clone", "-q", str(root), str(delivery_root)], check=True
        )
        promotion = Path(temporary.name) / "signed-tag-promotion.json"
        promotion.write_text(
            json.dumps(
                self.promotion_attestation(
                    digest, commit=authority_commit, tree=authority_tree,
                    completion_sha256=completion_digest,
                )
            )
            + "\n"
        )
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        check_runs = {
            "check_runs": [
                {
                    "name": item["name"],
                    "head_sha": authority_commit,
                    "conclusion": "success",
                    "app": {"id": item["app_id"]},
                    "details_url": (
                        "https://github.com/Generous-Corp/vellum/actions/runs/"
                        f"{1000 + index}/job/{2000 + index}"
                    ),
                }
                for index, item in enumerate(verifier.REQUIRED_PARITY_CHECKS)
            ],
            "workflow_runs": [
                {
                    "id": 1000 + index,
                    "path": item["workflow_path"],
                    "event": "push",
                    "head_branch": "main",
                    "head_sha": authority_commit,
                    "status": "completed",
                    "conclusion": "success",
                }
                for index, item in enumerate(verifier.REQUIRED_PARITY_CHECKS)
            ],
            "parity_proof_execution_receipts": [{
                "schema_version": 1,
                "kind": "vellum-parity-proof-execution",
                "repository": "Generous-Corp/vellum",
                "head_sha": authority_commit,
                "run_id": 1002,
                "check_name": "gpu-macos-arm64",
                "workflow_path": ".github/workflows/gpu-macos.yml",
                "status": "pass",
                "proofs": [
                    {
                        "path": execution["path"],
                        "sha256": execution["sha256"],
                        "test_id": execution["test_id"],
                        "runner": execution["runner"],
                        "status": "pass",
                    }
                    for row in completion_data["cells"]
                    for execution in row["proof_executions"]
                ],
            }],
        }
        self.assertEqual(
            verifier.validate_release_readiness(
                root,
                matrix,
                amendment,
                promotion_attestation=promotion,
                delivery_root=delivery_root,
                repository="Generous-Corp/vellum",
                release_source_commit=authority_commit,
                check_runs=check_runs,
            ),
            [],
        )
        completion.write_text('{"forged":"worktree-only"}\n')
        self.assertEqual(
            verifier.validate_release_readiness(
                root,
                matrix,
                amendment,
                promotion_attestation=promotion,
                delivery_root=delivery_root,
                repository="Generous-Corp/vellum",
                release_source_commit=authority_commit,
                check_runs=check_runs,
            ),
            [],
        )

    def mirror_promotion_attestation(
        self, acknowledgement_sha256: str, *, commit: str, tree: str,
        receipt: str, receipt_sha256: str,
    ) -> dict:
        snapshot = {"schema_version": 3, "kind": "github-open-pull-request-snapshot", "repositories": []}
        return {
            "schema_version": 1,
            "kind": "vellum-mirror-promotion-attestation",
            "attestation_id": "full-design-import-render-v1-mirror-promotion-1",
            "state": "attested",
            "attested_at": "2026-10-31T12:00:00Z",
            "attested_by": verifier.RELEASE_PIPELINE_ATTESTER,
            "authority_repository": "Generous-Corp/vellum",
            "delivery_repository": "danielraffel/vellum",
            "promotion_mode": "repository-transfer",
            "authority_commit": commit,
            "delivery_commit": commit,
            "authority_tree": tree,
            "delivery_tree": tree,
            "exact_boundary_amendment_id": "full-design-import-render-v1-exact-boundary-amendment-1",
            "exact_boundary_amendment_sha256": verifier.EXPECTED_BOUNDARY_AMENDMENT_SHA256,
            "exact_boundary_acknowledgement_id": "full-design-import-render-v1-exact-boundary-acknowledgement-1",
            "exact_boundary_acknowledgement_sha256": acknowledgement_sha256,
            "mirror_receipt": receipt,
            "mirror_receipt_sha256": receipt_sha256,
            "release_source_commit": commit,
            "parity": "not-proven-deferred-to-matrix-refreeze",
            **self.signed_open_pr_binding(commit, snapshot),
        }

    @staticmethod
    def signed_open_pr_binding(commit: str, snapshot: dict, bump_evidence: dict | None = None,
                               *, captured_at: str = "2026-10-31T12:00:00Z") -> dict:
        """The open-PR audit inputs a release tag signs at selection, bound by digest."""
        if bump_evidence is None:
            bump_evidence = {"schema": "vellum.release-bump-evidence.v1",
                             "repository": "Generous-Corp/vellum", "pulls": []}

        snapshot = {"captured_at": captured_at, **snapshot}

        def digest(value: dict) -> str:
            return hashlib.sha256((json.dumps(value, sort_keys=True) + "\n").encode()).hexdigest()
        return {
            "open_pr_snapshot": snapshot,
            "open_pr_snapshot_commit": commit,
            "open_pr_snapshot_sha256": digest(snapshot),
            "open_pr_release_bump_evidence": bump_evidence,
            "open_pr_release_bump_evidence_sha256": digest(bump_evidence),
        }

    def mirror_promotion_fixture(self) -> dict:
        """A committed authority checkout with an acknowledgement and two mirror
        export receipts, its delivery clone, and a valid mirror-promotion
        attestation for its HEAD."""
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        acknowledgement = root / verifier.EXPANSIONS_ROOT / (
            "full-design-import-render-v1/exact-boundary-acknowledgement-1.json"
        )
        acknowledgement.write_text(json.dumps(self.exact_boundary_acknowledgement()) + "\n")
        receipts_root = root / "provenance/mirror/receipts"
        receipts_root.mkdir(parents=True)
        older = "provenance/mirror/receipts/20261014-34d16417a460.json"
        newest = "provenance/mirror/receipts/20261025-46cee5e4e6e2.json"
        (root / older).write_text('{"export_id": "20261014-34d16417a460"}\n')
        (root / newest).write_text('{"export_id": "20261025-46cee5e4e6e2"}\n')
        (root / verifier.MIRROR_RECEIPT_INDEX_PATH).write_text(json.dumps({
            "schema": "vellum.mirror-receipt-index.v1", "receipts": [older, newest],
        }) + "\n")
        commit, tree = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        delivery_temporary = scratch_dir()
        self.addCleanup(delivery_temporary.cleanup)
        delivery_root = Path(delivery_temporary.name) / "vellum"
        subprocess.run(["git", "clone", "-q", str(root), str(delivery_root)], check=True)
        data = self.mirror_promotion_attestation(
            hashlib.sha256(acknowledgement.read_bytes()).hexdigest(),
            commit=commit, tree=tree, receipt=newest,
            receipt_sha256=hashlib.sha256((root / newest).read_bytes()).hexdigest(),
        )
        return {
            "temporary": Path(temporary.name), "root": root, "commit": commit,
            "tree": tree, "delivery_root": delivery_root, "data": data,
            "older": older, "newest": newest,
        }

    def mirror_release_errors(
        self, fixture: dict, data: dict, *, release_tag: str | None = "v0.1.10",
        check_runs=None, root: Path | None = None, commit: str | None = None,
    ) -> list[str]:
        promotion = fixture["temporary"] / "signed-tag-promotion.json"
        promotion.write_text(json.dumps(data) + "\n")
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        return verifier.validate_release_readiness(
            root or fixture["root"],
            matrix,
            amendment,
            promotion_attestation=promotion,
            delivery_root=fixture["delivery_root"],
            repository="Generous-Corp/vellum",
            release_source_commit=commit or fixture["commit"],
            check_runs={} if check_runs is None else check_runs,
            release_tag=release_tag,
        )

    def test_mirror_promotion_release_needs_no_parity_completion(self) -> None:
        fixture = self.mirror_promotion_fixture()
        self.assertFalse((fixture["root"] / verifier.PARITY_COMPLETION_PATH).exists())
        self.assertEqual(self.mirror_release_errors(fixture, fixture["data"]), [])
        # The same release without the mirror shape still demands parity.
        full = self.promotion_attestation(
            fixture["data"]["exact_boundary_acknowledgement_sha256"],
            commit=fixture["commit"], tree=fixture["tree"],
        )
        full["promotion_mode"] = "repository-transfer"
        errors = self.mirror_release_errors(fixture, full)
        self.assertTrue(any("versioned parity completion" in e for e in errors), errors)
        self.assertTrue(any("parity completion artifact is missing" in e for e in errors), errors)

    def test_mirror_promotion_rejects_parity_lookup_failure(self) -> None:
        fixture = self.mirror_promotion_fixture()
        original_run = verifier.subprocess.run

        def fail_parity_lookup(command, *args, **kwargs):
            if command == [
                "git", "-C", str(fixture["root"]), "ls-tree", fixture["commit"], "--",
                verifier.PARITY_COMPLETION_PATH.as_posix()
            ]:
                return subprocess.CompletedProcess(command, 2, b"", b"object database failure")
            return original_run(command, *args, **kwargs)

        with mock.patch.object(verifier.subprocess, "run", side_effect=fail_parity_lookup):
            errors = self.mirror_release_errors(fixture, fixture["data"])
        self.assertTrue(any("cannot determine whether parity completion" in e for e in errors), errors)

    def test_mirror_promotion_binds_only_the_newest_receipt_by_digest(self) -> None:
        fixture = self.mirror_promotion_fixture()
        data = fixture["data"]
        root = fixture["root"]
        older = dict(
            data, mirror_receipt=fixture["older"],
            mirror_receipt_sha256=hashlib.sha256((root / fixture["older"]).read_bytes()).hexdigest(),
        )
        errors = self.mirror_release_errors(fixture, older)
        self.assertTrue(any("not the newest receipt" in e for e in errors), errors)
        missing = dict(data, mirror_receipt="provenance/mirror/receipts/20261099-000000000000.json")
        errors = self.mirror_release_errors(fixture, missing)
        self.assertTrue(any("not the newest receipt" in e for e in errors), errors)
        for bad_path in ("provenance/mirror/receipts/index.json", "../receipt.json", 7):
            errors = self.mirror_release_errors(fixture, dict(data, mirror_receipt=bad_path))
            self.assertTrue(
                any("expected a mirror export receipt path" in e for e in errors), (bad_path, errors)
            )
        errors = self.mirror_release_errors(fixture, dict(data, mirror_receipt_sha256="0" * 64))
        self.assertTrue(any("mirror receipt digest does not match" in e for e in errors), errors)
        # Only the committed receipt counts: a worktree edit does not move the digest.
        (root / fixture["newest"]).write_text('{"export_id": "forged"}\n')
        self.assertEqual(self.mirror_release_errors(fixture, data), [])

    def test_mirror_promotion_still_verifies_the_acknowledgement_and_commit(self) -> None:
        fixture = self.mirror_promotion_fixture()
        data = fixture["data"]
        errors = self.mirror_release_errors(
            fixture, dict(data, exact_boundary_acknowledgement_sha256="0" * 64)
        )
        self.assertTrue(any("acknowledgement digest does not match" in e for e in errors), errors)
        other = "f" * 40
        errors = self.mirror_release_errors(fixture, dict(data, release_source_commit=other))
        self.assertTrue(any("release source must be the promoted authority commit" in e
                            for e in errors), errors)
        errors = self.mirror_release_errors(
            fixture, dict(data, authority_commit=other, delivery_commit=other,
                          release_source_commit=other)
        )
        self.assertTrue(any("commit is unavailable" in e for e in errors), errors)
        errors = self.mirror_release_errors(fixture, dict(data, delivery_tree="e" * 40))
        self.assertTrue(any("trees must match exactly" in e for e in errors), errors)
        errors = self.mirror_release_errors(fixture, dict(data, attested_by="vellum-release[bot]"))
        self.assertTrue(any("attested_by" in e for e in errors), errors)
        promotion = fixture["temporary"] / "signed-tag-promotion.json"
        promotion.write_text(json.dumps(data) + "\n")
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        errors = verifier.validate_release_readiness(
            fixture["root"], matrix, amendment, promotion_attestation=promotion,
            delivery_root=fixture["delivery_root"], repository="Generous-Corp/vellum",
            release_source_commit=fixture["commit"], check_runs=None, release_tag="v0.1.10",
        )
        self.assertTrue(any("workflow-run evidence" in e for e in errors), errors)

    def test_mirror_promotion_shape_is_closed(self) -> None:
        fixture = self.mirror_promotion_fixture()
        data = fixture["data"]
        errors = self.mirror_release_errors(fixture, dict(data, extra="x"))
        self.assertTrue(any("keys differ" in e and "extra" in e for e in errors), errors)
        trimmed = dict(data)
        trimmed.pop("parity")
        errors = self.mirror_release_errors(fixture, trimmed)
        self.assertTrue(any("keys differ" in e and "parity" in e for e in errors), errors)
        smuggled = dict(data, parity_completion_sha256="0" * 64)
        errors = self.mirror_release_errors(fixture, smuggled)
        self.assertTrue(any("keys differ" in e for e in errors), errors)
        errors = self.mirror_release_errors(fixture, dict(data, parity="proven"))
        self.assertTrue(any("mirror_promotion.parity" in e for e in errors), errors)
        errors = self.mirror_release_errors(
            fixture, dict(data, attestation_id="full-design-import-render-v1-authority-promotion-1")
        )
        self.assertTrue(any("mirror_promotion.attestation_id" in e for e in errors), errors)
        # An unknown kind is not the mirror shape, so it must prove parity.
        errors = self.mirror_release_errors(fixture, dict(data, kind="vellum-other-attestation"))
        self.assertTrue(any("versioned parity completion" in e for e in errors), errors)
        self.assertTrue(any("authority_promotion: keys differ" in e for e in errors), errors)

    def test_mirror_promotion_is_refused_once_parity_is_recorded(self) -> None:
        fixture = self.mirror_promotion_fixture()
        root = fixture["root"]
        completion = root / verifier.PARITY_COMPLETION_PATH
        completion.write_text('{"completion_id": "full-design-import-render-v1-parity-completion-1"}\n')
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "parity"], check=True)
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        tree = subprocess.check_output(
            ["git", "-C", str(root), "show", "-s", "--format=%T", "HEAD"], text=True
        ).strip()
        subprocess.run(["git", "-C", str(fixture["delivery_root"]), "pull", "-q"], check=True)
        data = dict(
            fixture["data"], authority_commit=commit, delivery_commit=commit,
            authority_tree=tree, delivery_tree=tree, release_source_commit=commit,
            open_pr_snapshot_commit=commit,
        )
        errors = self.mirror_release_errors(fixture, data, commit=commit)
        self.assertTrue(any("parity completion record exists at the release commit" in e
                            for e in errors), errors)
        self.assertEqual(
            [e for e in errors if "parity completion record exists" not in e], [], errors
        )

    def test_a_parity_record_whose_content_is_missing_still_counts(self) -> None:
        fixture = self.mirror_promotion_fixture()
        root = fixture["root"]
        completion = root / verifier.PARITY_COMPLETION_PATH
        completion.write_text('{"completion_id": "unreadable"}\n')
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "parity"], check=True)
        commit, blob = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD", f"HEAD:{verifier.PARITY_COMPLETION_PATH.as_posix()}"],
            text=True).split()
        (root / ".git/objects" / blob[:2] / blob[2:]).unlink()
        errors = verifier.validate_mirror_promotion_release(
            root, dict(fixture["data"], release_source_commit=commit), commit, "v0.2.15")
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("parity completion record exists at the release commit", errors[0])

    def test_mirror_promotion_is_only_for_the_listed_tags(self) -> None:
        # v0.1.10 is the Phase 4 promotion and v0.1.11 rides the same parity
        # waiver; v0.1.9 is retired, and anything later must prove parity.
        # v0.2.0 to v0.2.9 and v0.2.11 to v0.2.17 are waived too. The names near them
        # are refused, so the set cannot have become a prefix or a pattern.
        self.assertEqual(verifier.MIRROR_PROMOTION_RELEASE_TAGS, {"v0.1.10", "v0.1.11", "v0.2.0", "v0.2.1",
                                                                  "v0.2.2", "v0.2.3", "v0.2.4", "v0.2.5", "v0.2.6",
                                                                  "v0.2.7", "v0.2.8", "v0.2.9", "v0.2.11",
                                                                  "v0.2.12", "v0.2.13", "v0.2.14", "v0.2.15", "v0.2.16", "v0.2.17"})
        fixture = self.mirror_promotion_fixture()
        for tag in ("v0.1.10", "v0.1.11", "v0.2.0", "v0.2.1", "v0.2.2", "v0.2.3", "v0.2.4", "v0.2.5", "v0.2.6",
                    "v0.2.7", "v0.2.8", "v0.2.9", "v0.2.11", "v0.2.12", "v0.2.13", "v0.2.14", "v0.2.15", "v0.2.16", "v0.2.17"):
            self.assertEqual(self.mirror_release_errors(fixture, fixture["data"], release_tag=tag), [], tag)
        for tag in ("v0.1.9", "v0.1.12", "v0.2.10", "v0.2.18", "v0.2.170", "v0.2.160", "v0.2.150", "v0.2.90", "v0.2.00", "v0.2.0.1", "v0.2.15.1", "v0.2.16.1", "v0.2.17.1", "v0.3.0.0", "v0.2",
                    "0.2.0", "v0.3.0", "v1.0.0", None):
            errors = self.mirror_release_errors(fixture, fixture["data"], release_tag=tag)
            self.assertTrue(any("is not a mirror-promotion release" in e for e in errors),
                            (tag, errors))

    def test_release_tag_defaults_only_from_a_tag_ref(self) -> None:
        self.assertEqual(
            verifier.default_release_tag({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v0.1.9"}),
            "v0.1.9",
        )
        for environ in (
            {"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "v0.1.9"},
            {"GITHUB_REF_NAME": "v0.1.9"},
            {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": ""},
        ):
            self.assertIsNone(verifier.default_release_tag(environ), environ)

    def test_mirror_promotion_rejects_a_tampered_receipt_index(self) -> None:
        fixture = self.mirror_promotion_fixture()
        root = fixture["root"]
        index = root / verifier.MIRROR_RECEIPT_INDEX_PATH
        for content in (
            '{"schema": "vellum.mirror-receipt-index.v1", "receipts": []}\n',
            '{"schema": "other", "receipts": ["%s"]}\n' % fixture["newest"],
            '{"schema": "vellum.mirror-receipt-index.v1", "schema": "x", "receipts": []}\n',
        ):
            index.write_text(content)
            subprocess.run(["git", "-C", str(root), "commit", "-qam", "index"], check=True)
            commit = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()
            errors = verifier.validate_mirror_promotion_release(
                root, dict(fixture["data"], release_source_commit=commit), commit, "v0.1.10"
            )
            self.assertTrue(
                any("receipt index" in e for e in errors), (content, errors)
            )

    def test_parity_completion_is_a_versioned_successor_to_frozen_matrix(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        completion = self.parity_completion(root)
        self.assertEqual(
            verifier.validate_parity_completion(root, completion, matrix, amendment), []
        )
        completion["cells"].pop()
        errors = verifier.validate_parity_completion(root, completion, matrix, amendment)
        self.assertTrue(any("required cell IDs differ" in error for error in errors))
        self.assertEqual(
            hashlib.sha256((ROOT / verifier.MATRIX_PATH).read_bytes()).hexdigest(),
            verifier.EXPECTED_MATRIX_SHA256,
        )

    def test_parity_completion_rejects_untracked_paths_and_missing_exact_checks(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        completion = self.parity_completion(root)
        victim = Path(completion["cells"][0]["implementation_paths"][0])
        (root / victim).unlink()
        commit, _ = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        (root / victim).write_text("untracked placeholder\n")
        check_runs = {
            "check_runs": [
                {
                    "name": item["name"], "head_sha": commit,
                    "conclusion": "success", "app": {"id": item["app_id"]},
                    "details_url": (
                        "https://github.com/Generous-Corp/vellum/actions/runs/"
                        f"{1000 + index}/job/{2000 + index}"
                    ),
                }
                for index, item in enumerate(verifier.REQUIRED_PARITY_CHECKS[:-1])
            ],
            "workflow_runs": [
                {
                    "id": 1000 + index, "path": item["workflow_path"],
                    "event": "push", "head_branch": "main", "head_sha": commit,
                    "status": "completed", "conclusion": "success",
                }
                for index, item in enumerate(verifier.REQUIRED_PARITY_CHECKS[:-1])
            ],
        }
        errors = verifier.validate_parity_completion(
            root, completion, matrix, amendment,
            release_source_commit=commit, check_runs=check_runs,
        )
        self.assertTrue(any("tagged release commit lacks regular blob" in e for e in errors))
        self.assertTrue(any("sterile-consumer" in e for e in errors))

    def test_pulp_projection_must_equal_frozen_exact_routes(self) -> None:
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        projection = self.pulp_ownership_projection()
        self.assertEqual(
            verifier.validate_pulp_ownership_projection(
                projection, acceptance, matrix, amendment
            ),
            [],
        )
        projection["expansions"][0]["routes"].pop()
        errors = verifier.validate_pulp_ownership_projection(
            projection, acceptance, matrix, amendment
        )
        self.assertTrue(any("differs from exact routes" in error for error in errors))

    def pulp_acceptance_fixture(
        self, acknowledgement: dict
    ) -> tuple[Path, str, str, Path, str]:
        """Build a Pulp checkout whose landed acceptance binds ``acknowledgement``."""
        pulp_temporary = scratch_dir()
        self.addCleanup(pulp_temporary.cleanup)
        pulp_root = Path(pulp_temporary.name)
        (pulp_root / "README.md").write_text("Pulp fixture\n")
        pulp_main_commit, _ = self.init_git_repo(
            pulp_root, remote="https://github.com/Generous-Corp/pulp.git"
        )
        projection_path = pulp_root / verifier.PULP_OWNERSHIP_PATH
        projection_path.parent.mkdir(parents=True, exist_ok=True)
        projection_path.write_text(json.dumps(self.pulp_ownership_projection()) + "\n")
        projection_digest = hashlib.sha256(projection_path.read_bytes()).hexdigest()
        router_root = (
            pulp_root / ".agents/skills/pulp-vellum-change-routing/scripts"
        )
        router_root.mkdir(parents=True, exist_ok=True)
        router_path = router_root / "route_change.py"
        router_path.write_text(
            """import builtins
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
if os.environ.get('GH_TOKEN'):
    raise RuntimeError('parent credential crossed isolation boundary')
builtins.VELLUM_EXTERNAL_ROUTER_MUTATION = True
class AuthorityError(RuntimeError): pass
@dataclass(frozen=True)
class Authority:
    vellum: Path
    pulp: Path
    vellum_head: str
    pulp_head: str
    pulp_projection: dict[str, Any]
    counterpart_map: dict[str, Any]
    coordinates: dict[str, str]
def exact_slices(authority, path):
    matches = [row for row in authority.pulp_projection.get('slices', []) if path in row.get('paths', [])]
    for expansion in authority.pulp_projection.get('expansions', []):
        routes = [row for row in expansion.get('routes', []) if row.get('repository') == 'Generous-Corp/pulp' and row.get('path') == path]
        if routes:
            matches.append({'id': expansion['id'], 'state': 'pulp-authoritative-untransferred', 'paths': [path], 'authority': None})
    if len(matches) > 1: raise AuthorityError('multiple exact owners')
    return matches
def route(authority, *, source_repo, paths, intent, **kwargs):
    if source_repo == 'vellum':
        return {'status': 'routed', 'primary_repository': 'vellum', 'matched_slices': []}
    matches = exact_slices(authority, paths[0])
    return {'status': 'routed', 'primary_repository': 'pulp', 'matched_slices': [row['id'] for row in matches]}
"""
        )
        router_test_path = router_root / "test_route_change.py"
        router_test_path.write_text("# expansion routing negative controls\n")
        router_dependency_path = router_root / "routing_evidence.py"
        router_dependency_path.write_text("# no dependencies in fixture router\n")
        acceptance_path = pulp_root / acknowledgement["coordinates"]["pulp_acceptance_path"]
        acceptance_path.parent.mkdir(parents=True)
        acceptance_path.write_text(
            json.dumps(
                self.pulp_exact_boundary_acceptance(
                    acknowledgement, pulp_main_commit=pulp_main_commit,
                    projection_sha256=projection_digest,
                    router_sha256=hashlib.sha256(router_path.read_bytes()).hexdigest(),
                    router_test_sha256=hashlib.sha256(
                        router_test_path.read_bytes()
                    ).hexdigest(),
                    router_dependency_sha256=hashlib.sha256(
                        router_dependency_path.read_bytes()
                    ).hexdigest(),
                )
            )
            + "\n"
        )
        subprocess.run(["git", "-C", str(pulp_root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(pulp_root), "commit", "-qm", "accept boundary"],
            check=True,
        )
        pulp_commit = subprocess.check_output(
            ["git", "-C", str(pulp_root), "rev-parse", "HEAD"], text=True
        ).strip()
        digest = hashlib.sha256(acceptance_path.read_bytes()).hexdigest()
        acknowledgement["coordinates"]["pulp_acceptance_merge_commit"] = pulp_commit
        acknowledgement["coordinates"]["pulp_acceptance_sha256"] = digest
        return pulp_root, pulp_main_commit, pulp_commit, acceptance_path, digest

    def test_pulp_main_ref_compares_a_pinned_checkout_against_live_main(self) -> None:
        # Pull-request and merge-group runs detach the Pulp checkout at the
        # acceptance commit, so its HEAD cannot show drift that landed on Pulp
        # main later. --pulp-main-ref points the comparison at live main.
        amendment_commit = subprocess.check_output(
            [
                "git", "-C", str(ROOT), "log", "--diff-filter=A", "--format=%H",
                "--", verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
            ],
            text=True,
        ).splitlines()[-1]
        acknowledgement = self.exact_boundary_acknowledgement(
            amendment_commit=amendment_commit
        )
        pulp_root, pulp_main_commit, pulp_commit, _, _ = self.pulp_acceptance_fixture(
            acknowledgement
        )
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-C", str(pulp_root), *args], text=True
            ).strip()

        def drift_errors(errors: list[str]) -> list[str]:
            return [error for error in errors if "authoritative Pulp main" in error]

        # Live main is one commit ahead and edits the routing projection;
        # the checkout stays detached at the acceptance commit.
        git("checkout", "-q", "-b", "live-main", pulp_commit)
        (pulp_root / verifier.PULP_OWNERSHIP_PATH).write_text('{"schema_version":3}\n')
        git("add", ".")
        git("commit", "-qm", "drift current routing")
        git("checkout", "-q", "--detach", pulp_commit)
        self.assertEqual(git("rev-parse", "HEAD"), pulp_commit)

        # Negative control: the pinned HEAD compares each blob with itself.
        pinned = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment, defer_live_open_pr_audit=True
        )
        self.assertEqual(pinned, [])

        live = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment, defer_live_open_pr_audit=True,
            pulp_main_ref="live-main",
        )
        self.assertIn(
            "authoritative Pulp main: routing projection differs from accepted blob", live
        )
        self.assertEqual(len(drift_errors(live)), 1)

        # A live main that did not change the bound blobs passes.
        git("checkout", "-q", "-b", "quiet-main", pulp_commit)
        (pulp_root / "unrelated.txt").write_text("not routing\n")
        git("add", ".")
        git("commit", "-qm", "unrelated change")
        git("checkout", "-q", "--detach", pulp_commit)
        self.assertEqual(
            verifier.validate_exact_boundary_repository_evidence(
                ROOT, pulp_root, acknowledgement, amendment,
                defer_live_open_pr_audit=True, pulp_main_ref="quiet-main",
            ),
            [],
        )

        # A main that does not contain the acceptance is not authoritative.
        older = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment, defer_live_open_pr_audit=True,
            pulp_main_ref=pulp_main_commit,
        )
        self.assertTrue(any("not on authoritative Pulp main" in error for error in older))

        for bad, expected in (
            ("no-such-ref", "does not name a commit"),
            ("--output=/tmp/x", "expected a Git ref or commit"),
            ("", "expected a Git ref or commit"),
        ):
            with self.subTest(ref=bad):
                errors = verifier.validate_exact_boundary_repository_evidence(
                    ROOT, pulp_root, acknowledgement, amendment,
                    defer_live_open_pr_audit=True, pulp_main_ref=bad,
                )
                self.assertTrue(
                    any(error.startswith("--pulp-main-ref") and expected in error
                        for error in errors),
                    errors,
                )

    def test_exact_acknowledgement_resolves_pulp_acceptance_and_vellum_artifacts(self) -> None:
        amendment_commit = subprocess.check_output(
            [
                "git", "-C", str(ROOT), "log", "--diff-filter=A", "--format=%H",
                "--", verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
            ],
            text=True,
        ).splitlines()[-1]
        acknowledgement = self.exact_boundary_acknowledgement(
            amendment_commit=amendment_commit
        )
        pulp_root, pulp_main_commit, pulp_commit, acceptance_path, digest = (
            self.pulp_acceptance_fixture(acknowledgement)
        )
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        with mock.patch.dict(
            os.environ, {"GH_TOKEN": "must-not-cross-isolation-boundary"}
        ):
            errors = verifier.validate_exact_boundary_repository_evidence(
                ROOT, pulp_root, acknowledgement, amendment,
                open_pr_snapshot=self.open_pr_snapshot(),
            )
        self.assertEqual(errors, [])
        self.assertFalse(hasattr(builtins, "VELLUM_EXTERNAL_ROUTER_MUTATION"))
        (pulp_root / verifier.PULP_OWNERSHIP_PATH).write_text('{"schema_version":3}\n')
        subprocess.run(["git", "-C", str(pulp_root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(pulp_root), "commit", "-qm", "drift current routing"],
            check=True,
        )
        errors = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment
        )
        self.assertTrue(
            any("authoritative Pulp main" in error for error in errors)
        )
        subprocess.run(
            ["git", "-C", str(pulp_root), "checkout", "-q", pulp_main_commit], check=True
        )
        errors = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment
        )
        self.assertTrue(any("not on authoritative Pulp main" in error for error in errors))
        subprocess.run(
            ["git", "-C", str(pulp_root), "checkout", "-q", pulp_commit], check=True
        )
        acknowledgement["coordinates"]["pulp_acceptance_sha256"] = "0" * 64
        errors = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment
        )
        self.assertTrue(any("acceptance artifact digest differs" in error for error in errors))

        acknowledgement["coordinates"]["pulp_acceptance_sha256"] = digest
        acceptance = json.loads(acceptance_path.read_text())
        acceptance["refresh"]["pulp_main_commit"] = "7" * 40
        acceptance_path.write_text(json.dumps(acceptance) + "\n")
        subprocess.run(["git", "-C", str(pulp_root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(pulp_root), "commit", "--amend", "-qm", "accept boundary"],
            check=True,
        )
        fabricated_commit = subprocess.check_output(
            ["git", "-C", str(pulp_root), "rev-parse", "HEAD"], text=True
        ).strip()
        acknowledgement["coordinates"]["pulp_acceptance_merge_commit"] = fabricated_commit
        acknowledgement["coordinates"]["pulp_acceptance_sha256"] = hashlib.sha256(
            acceptance_path.read_bytes()
        ).hexdigest()
        errors = verifier.validate_exact_boundary_repository_evidence(
            ROOT, pulp_root, acknowledgement, amendment
        )
        self.assertTrue(any("refreshed overlap audit commit" in error for error in errors))

    def test_exact_acknowledgement_rejects_unmerged_vellum_amendment(self) -> None:
        temporary = scratch_dir()
        self.addCleanup(temporary.cleanup)
        vellum_root = Path(temporary.name) / "vellum"
        subprocess.run(["git", "clone", "-q", str(ROOT), str(vellum_root)], check=True)
        subprocess.run(
            ["git", "-C", str(vellum_root), "config", "user.name", "Test"], check=True
        )
        subprocess.run(
            ["git", "-C", str(vellum_root), "config", "user.email", "test@example.com"],
            check=True,
        )
        authoritative_head = subprocess.check_output(
            ["git", "-C", str(vellum_root), "rev-parse", "HEAD"], text=True
        ).strip()
        subprocess.run(
            [
                "git", "-C", str(vellum_root), "checkout", "-q", "-b", "unmerged",
                "bbe187d581f3f021a25b3ebd01332f89bbde142e",
            ],
            check=True,
        )
        amendment_path = vellum_root / verifier.BOUNDARY_AMENDMENT_PATH
        amendment_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / verifier.BOUNDARY_AMENDMENT_PATH, amendment_path)
        subprocess.run(["git", "-C", str(vellum_root), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(vellum_root), "commit", "-qm", "unmerged amendment"],
            check=True,
        )
        unmerged = subprocess.check_output(
            ["git", "-C", str(vellum_root), "rev-parse", "HEAD"], text=True
        ).strip()
        subprocess.run(
            ["git", "-C", str(vellum_root), "checkout", "-q", authoritative_head],
            check=True,
        )
        acknowledgement = self.exact_boundary_acknowledgement(
            amendment_commit=unmerged
        )
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        errors = verifier.validate_exact_boundary_repository_evidence(
            vellum_root, None, acknowledgement, amendment
        )
        self.assertTrue(any("not on the authoritative history" in error for error in errors))

    def test_promotion_attestation_rejects_mismatch_and_bad_digest(self) -> None:
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        data = self.promotion_attestation("3" * 64)
        data["authority_commit"] = "4" * 40
        errors = verifier.validate_authority_promotion_attestation(data, amendment)
        self.assertTrue(any("commits must match" in error for error in errors))
        data = self.promotion_attestation("not-a-digest")
        errors = verifier.validate_authority_promotion_attestation(data, amendment)
        self.assertTrue(any("expected SHA-256" in error for error in errors))
        data = self.promotion_attestation("3" * 64)
        data["promotion_mode"] = {}
        errors = verifier.validate_authority_promotion_attestation(data, amendment)
        self.assertTrue(any("closed promotion mode" in error for error in errors))

    def test_promotion_repository_evidence_rejects_fabricated_git_and_delivery_release(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        commit, tree = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        data = self.promotion_attestation("3" * 64, commit=commit, tree=tree)
        errors = verifier.validate_promotion_repository_evidence(
            root,
            None,
            data,
            repository="danielraffel/vellum",
            release_source_commit=commit,
        )
        self.assertTrue(any("must run in Generous-Corp/vellum" in error for error in errors))
        self.assertTrue(any("--delivery-root" in error for error in errors))
        data["authority_tree"] = "f" * 40
        errors = verifier.validate_promotion_repository_evidence(
            root,
            root,
            data,
            repository="Generous-Corp/vellum",
            release_source_commit=commit,
        )
        self.assertTrue(any("authority tree differs from Git" in error for error in errors))
        data = self.promotion_attestation("3" * 64, commit="e" * 40, tree="f" * 40)
        errors = verifier.validate_promotion_repository_evidence(
            root,
            root,
            data,
            repository="Generous-Corp/vellum",
            release_source_commit=commit,
        )
        self.assertTrue(any("commit is unavailable" in error for error in errors))

    def test_exact_boundary_acknowledgement_requires_full_binding(self) -> None:
        data = self.exact_boundary_acknowledgement()
        self.assertEqual(verifier.validate_exact_boundary_acknowledgement(data), [])
        data["coordinates"]["pulp_acceptance_sha256"] = "bad"
        errors = verifier.validate_exact_boundary_acknowledgement(data)
        self.assertTrue(any("pulp_acceptance_sha256" in error for error in errors))

    def test_pulp_acceptance_must_bind_the_acknowledged_amendment(self) -> None:
        acknowledgement = self.exact_boundary_acknowledgement()
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        self.assertEqual(
            verifier.validate_pulp_exact_boundary_acceptance(
                acceptance, acknowledgement, amendment
            ),
            [],
        )
        acceptance["counterpart"]["amendment_sha256"] = "0" * 64
        errors = verifier.validate_pulp_exact_boundary_acceptance(
            acceptance, acknowledgement, amendment
        )
        self.assertTrue(any("amendment_sha256" in error for error in errors))
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        acceptance["refresh"]["open_vellum_overlap_count"] = 1
        errors = verifier.validate_pulp_exact_boundary_acceptance(
            acceptance, acknowledgement, amendment
        )
        self.assertTrue(any("zero unresolved overlaps" in error for error in errors))
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        acceptance["refresh"]["open_pr_rows"] = ["not-a-row"]
        errors = verifier.validate_pulp_exact_boundary_acceptance(
            acceptance, acknowledgement, amendment
        )
        self.assertTrue(any("expected object" in error for error in errors))
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        acceptance["refresh"]["open_pr_rows"] = [
            {
                "repository": "Generous-Corp/vellum",
                "pull_request": 99,
                "merge_base_commit": "7" * 40,
                "head_commit": "8" * 40,
                "paths": ["authoring/import_html.py"],
                "disposition": "conflict-awaiting-owner",
                "resolution": "unresolved",
            }
        ]
        errors = verifier.validate_pulp_exact_boundary_acceptance(
            acceptance, acknowledgement, amendment
        )
        self.assertTrue(any("contradicts open PR rows" in error for error in errors))
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        acceptance["refresh"]["audited_at"] = "2026-11-28T23:59:59Z"
        errors = verifier.validate_pulp_exact_boundary_acceptance(
            acceptance, acknowledgement, amendment
        )
        self.assertTrue(any("timestamps must match" in error for error in errors))

    def test_open_pr_snapshot_independently_binds_every_live_overlap(self) -> None:
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        route = next(
            row for row in verifier.exact_route_rows(matrix, amendment)
            if row["repository"] == "Generous-Corp/pulp"
        )
        snapshot = self.open_pr_snapshot({
            "repository": "Generous-Corp/pulp",
            "number": 42,
            "head_commit": "8" * 40,
            "paths": [route["path"], "docs/unrelated.md"],
        })
        errors = verifier.validate_open_pr_snapshot(
            snapshot, acceptance, matrix, amendment
        )
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error for error in errors))
        acceptance["refresh"]["open_pr_rows"] = [{
            "repository": "Generous-Corp/pulp",
            "pull_request": 42,
            "merge_base_commit": "e" * 40,
            "head_commit": "8" * 40,
            "paths": [route["path"]],
            "disposition": "audited exact-route overlap",
            "resolution": "pulp-retained",
        }]
        self.assertEqual(
            verifier.validate_open_pr_snapshot(snapshot, acceptance, matrix, amendment),
            [],
        )
        snapshot["repositories"][0]["pulls"][0]["head_commit"] = "9" * 40
        errors = verifier.validate_open_pr_snapshot(
            snapshot, acceptance, matrix, amendment
        )
        self.assertTrue(any("head differs" in error for error in errors))
        snapshot = self.open_pr_snapshot({
            "repository": "Generous-Corp/pulp", "number": 42,
            "merge_base_commit": "6" * 40, "head_commit": "8" * 40,
            "paths": [route["path"]],
        })
        errors = verifier.validate_open_pr_snapshot(snapshot, acceptance, matrix, amendment)
        self.assertTrue(any("merge base differs" in error for error in errors))
        snapshot = self.open_pr_snapshot()
        errors = verifier.validate_open_pr_snapshot(
            snapshot, acceptance, matrix, amendment
        )
        self.assertTrue(any("is not currently open" in error for error in errors))
        mismatched_count = self.open_pr_snapshot({
            "repository": "Generous-Corp/pulp",
            "number": 43,
            "head_commit": "a" * 40,
            "paths": [route["path"]],
            "diff_path_count": 2,
        })
        errors = verifier.validate_open_pr_snapshot(
            mismatched_count, self.pulp_exact_boundary_acceptance(acknowledgement),
            matrix, amendment,
        )
        self.assertTrue(any("tree diff path count differs" in error for error in errors))
        vellum_route = next(
            row for row in verifier.exact_route_rows(matrix, amendment)
            if row["repository"] == "Generous-Corp/vellum"
        )
        delivery_snapshot = self.open_pr_snapshot({
            "repository": "danielraffel/vellum",
            "number": 44,
            "head_commit": "b" * 40,
            "paths": [vellum_route["path"]],
        })
        errors = verifier.validate_open_pr_snapshot(
            delivery_snapshot,
            self.pulp_exact_boundary_acceptance(acknowledgement), matrix, amendment,
        )
        self.assertTrue(any("live overlap danielraffel/vellum#44 is absent" in error for error in errors))

    def test_open_pr_snapshot_judges_only_landable_overlaps(self) -> None:
        acceptance = self.pulp_exact_boundary_acceptance(self.exact_boundary_acknowledgement())
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        route = next(
            row for row in verifier.exact_route_rows(matrix, amendment)
            if row["repository"] == "Generous-Corp/pulp"
        )
        overlap = {"repository": "Generous-Corp/pulp", "number": 42, "head_commit": "8" * 40,
                   "paths": [route["path"]]}

        def check(**landability):
            return verifier.validate_open_pr_snapshot(
                self.open_pr_snapshot(overlap | landability), acceptance, matrix, amendment)

        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error for error in check()))
        self.assertEqual(check(landability="not_landable",
                               landability_reason="not in the merge queue"), [])
        for bad in ({"landability": "maybe"}, {"landability": True}, {"landability_reason": ""},
                    {"landability_reason": None}):
            with self.subTest(bad=bad):
                self.assertTrue(any("expected landable or not_landable" in error
                                    for error in check(**bad)))
        snapshot = self.open_pr_snapshot(overlap)
        del snapshot["repositories"][0]["pulls"][0]["landability"]
        self.assertTrue(any(
            "expected strict pull request object" in error
            for error in verifier.validate_open_pr_snapshot(snapshot, acceptance, matrix, amendment)
        ))
        snapshot = self.open_pr_snapshot()
        snapshot["schema_version"] = 2
        self.assertIn(
            "open PR snapshot: schema or kind differs",
            verifier.validate_open_pr_snapshot(snapshot, acceptance, matrix, amendment),
        )

    def test_tag_uses_selection_snapshot_even_when_a_later_pr_is_open(self) -> None:
        selected = {"repositories": [], "selection": "2a01d9d6"}
        later_live = {"repositories": [{"repository": "Generous-Corp/vellum", "pulls": [{"number": 701}]}]}
        self.assertIs(
            verifier.authority_open_pr_snapshot(
                release_tag="v0.2.2", recorded=selected, live=later_live
            ),
            selected,
        )
        self.assertIs(
            verifier.authority_open_pr_snapshot(
                release_tag=None, recorded=selected, live=later_live
            ),
            later_live,
        )

    def test_signed_tag_snapshot_is_required_and_digest_bound(self) -> None:
        self.assertTrue(any("snapshot is missing" in error for error in
                            verifier.validate_promotion_open_pr_snapshot({}, "1" * 40)))
        snapshot = {"schema_version": 3, "kind": "github-open-pull-request-snapshot", "repositories": []}
        binding = self.signed_open_pr_binding("1" * 40, snapshot)
        snapshot = binding["open_pr_snapshot"]
        data = {**binding, "attested_at": "2026-10-31T12:00:00Z"}
        self.assertEqual(verifier.validate_promotion_open_pr_snapshot(data, "1" * 40), [])
        self.assertEqual(
            verifier.promotion_open_pr_binding(
                "1" * 40, snapshot, data["open_pr_release_bump_evidence"]),
            binding,
        )
        self.assertTrue(any("snapshot is missing" in error for error in
                            verifier.validate_promotion_open_pr_snapshot(
                                {key: value for key, value in data.items()
                                 if not key.startswith("open_pr_release_bump")}, "1" * 40)))
        self.assertTrue(any("snapshot digest differs" in error
                            for error in verifier.validate_promotion_open_pr_snapshot(
                                data | {"open_pr_snapshot_sha256": "0" * 64}, "1" * 40)))
        self.assertTrue(any("release-bump evidence digest differs" in error
                            for error in verifier.validate_promotion_open_pr_snapshot(
                                data | {"open_pr_release_bump_evidence_sha256": "0" * 64}, "1" * 40)))

    def test_selection_overlap_still_refuses(self) -> None:
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        route = next(row for row in verifier.exact_route_rows(matrix, amendment)
                     if row["repository"] == "Generous-Corp/pulp")
        snapshot = self.open_pr_snapshot({"repository": "Generous-Corp/pulp", "number": 42,
                                          "head_commit": "8" * 40, "paths": [route["path"]]})
        errors = verifier.validate_open_pr_snapshot(snapshot, acceptance, matrix, amendment)
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error for error in errors))

    def release_bump_case(self):
        """The bot's bump of 0.1.10 to 0.1.11, judged while v0.1.10's release readiness runs."""
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        routes = {row["path"] for row in verifier.exact_route_rows(matrix, amendment)
                  if row["repository"] == "Generous-Corp/vellum"}
        route = "cli/tests/test_import_backend.py"
        self.assertIn(route, routes)
        # No version surface is an exact route any more (a bump must not move a
        # frozen proof's sha256), so the case makes this route one to exercise
        # the rule that still guards any future overlap.
        self.assertNotIn(route, verifier.RELEASE_BUMP_FILES)
        patcher = mock.patch.object(verifier, "RELEASE_BUMP_FILES", verifier.RELEASE_BUMP_FILES | {route})
        patcher.start()
        self.addCleanup(patcher.stop)
        base, head = "d" * 40, "e6" * 20
        files = [
            {"filename": "CMakeLists.txt", "status": "modified",
             "patch": "@@ -2,3 +2,3 @@\n project(vellum\n-    VERSION 0.1.10\n+    VERSION 0.1.11\n     LANGUAGES CXX)"},
            {"filename": route, "status": "modified",
             "patch": '@@ -9 +9 @@ x\n-            archive = root / "vellum-sdk-0.1.10-test-host.tar.gz"\n'
                      '+            archive = root / "vellum-sdk-0.1.11-test-host.tar.gz"'},
            {"filename": "scripts/INSTALLER_SHA256SUMS", "status": "modified",
             "patch": "@@ -2 +2 @@\n-" + "5" * 64 + "  install.sh\n+" + "b" * 64 + "  install.sh"},
        ]
        evidence = {"number": 188, "base_commit": base, "base_ref": "main", "head_commit": head,
                    "head_ref": "automation/version-bump", "head_repository": "Generous-Corp/vellum",
                    "head_parents": [base], "head_author": dict(verifier.RELEASE_BUMP_BOT),
                    "head_committer": dict(verifier.RELEASE_BUMP_BOT),
                    "head_message": "chore(release): bump version to 0.1.11", "files": files}
        pull = {"repository": "Generous-Corp/vellum", "number": 188, "base_commit": base,
                "merge_base_commit": base, "head_commit": head,
                "paths": sorted(row["filename"] for row in files)}

        def check(evidence_row=evidence, release_tag="v0.1.10", pull=pull):
            bundle = {"schema": "vellum.release-bump-evidence.v1",
                      "repository": "Generous-Corp/vellum", "pulls": [evidence_row]}
            return verifier.validate_open_pr_snapshot(
                self.open_pr_snapshot(pull), acceptance, matrix, amendment,
                release_tag=release_tag, release_bump_evidence=bundle)
        return evidence, pull, check

    def test_a_release_bump_is_accepted_only_by_its_exact_content(self) -> None:
        evidence, pull, check = self.release_bump_case()
        self.assertEqual(check(), [])
        # Control: the same overlap is refused outside release readiness.
        self.assertTrue(any("is absent from acceptance" in e for e in check(release_tag=None)))
        files = evidence["files"]

        def with_file(index, **change):
            rows = [dict(row) for row in files]
            rows[index].update(change)
            return evidence | {"files": rows}

        violations = {
            "a second commit": evidence | {"head_parents": ["c" * 40]},
            "a merge commit": evidence | {"head_parents": [evidence["base_commit"], "c" * 40]},
            "another author": evidence | {"head_author": {"name": "someone", "email": "a@b.c"}},
            "a fork head": evidence | {"head_repository": "someone/vellum"},
            "another branch name": evidence | {"head_ref": "automation/version-bump-2"},
            "another base branch": evidence | {"base_ref": "release"},
            "another committer": evidence | {"head_committer": {"name": "someone", "email": "a@b.c"}},
            "another file": evidence | {"files": files + [
                {"filename": "scripts/release_request.py", "status": "modified",
                 "patch": "@@ -1 +1 @@\n-A = '0.1.10'\n+A = '0.1.11'"}]},
            "a non-version line": with_file(0, patch="@@ -2 +2 @@\n-    VERSION 0.1.10\n+    VERSION 0.1.11 # x"),
            "an added line": with_file(0, patch="@@ -2 +2,2 @@\n-    VERSION 0.1.10\n+    VERSION 0.1.11\n+evil()"),
            "a removed line": with_file(0, patch="@@ -2,2 +2 @@\n-    VERSION 0.1.10\n-guard()\n+    VERSION 0.1.11"),
            "another digest line": with_file(2, patch="@@ -1 +1 @@\n-" + "5" * 64 + "  install_core.py\n+" + "b" * 64 + "  install_core.py"),
            "mixed later versions across files": with_file(0, patch="@@ -2 +2 @@\n-    VERSION 0.1.10\n+    VERSION 0.1.12"),
            "mixed later versions within a file": with_file(1, patch='@@ -9,2 +9,2 @@\n-a = "0.1.10"\n-b = "0.1.10"\n'
                                                            '+a = "0.1.11"\n+b = "0.1.12"'),
            "a downgrade (Y < X)": evidence | {"files": [
                files[0] | {"patch": "@@ -2 +2 @@\n-    VERSION 0.1.10\n+    VERSION 0.1.9"},
                files[1] | {"patch": '@@ -9 +9 @@\n-a = "vellum-sdk-0.1.10-x"\n+a = "vellum-sdk-0.1.9-x"'},
                files[2]]},
            "a stale X (the base is not at the rehearsed version)": with_file(
                1, patch='@@ -9 +9 @@\n-a = "vellum-sdk-0.1.9-x"\n+a = "vellum-sdk-0.1.11-x"'),
            "a non-version change on a version line": with_file(
                1, patch='@@ -9 +9 @@\n-a = "vellum-sdk-0.1.10-x"\n+a = "vellum-sdkk-0.1.11-x"'),
            "a missing patch": with_file(0, patch=None),
            "an added file": with_file(0, status="added"),
            "another head": evidence | {"head_commit": "9" * 40},
        }
        violations["a forged bot commit that changes code"] = with_file(
            1, patch="@@ -9 +9 @@\n-            check_signature()\n+            pass")
        for label, broken in violations.items():
            with self.subTest(violation=label):
                broken_pull = pull | {"paths": sorted(row["filename"] for row in broken["files"])}
                errors = check(broken, pull=broken_pull)
                self.assertTrue(any("is not the version bump away from v0.1.10" in e for e in errors), errors)
        for stale in ("v0.1.9", "v0.1.11"):
            with self.subTest(violation=f"judged at a stale or later release {stale}"):
                self.assertTrue(any(f"is not the version bump away from {stale}" in e
                                    for e in check(release_tag=stale)))
        with self.subTest(violation="no evidence"):
            self.assertTrue(any("no content evidence" in e for e in check(evidence | {"number": 189})))
        with self.subTest(violation="evidence hides a changed file"):
            hidden = pull | {"paths": sorted(pull["paths"] + ["scripts/release_request.py"])}
            self.assertTrue(any("is not the version bump away from v0.1.10" in e for e in check(pull=hidden)))

    def test_tag_scoped_audit_accepts_the_bump_and_refuses_other_overlaps(self) -> None:
        # A release tag judges the snapshot it signed (no live read, nothing
        # deferred); a dry-run tag judges a live one. Either way the content
        # rule decides the open bump: a #188-shaped bump passes, a non-bump
        # overlap of the same route fails.
        scope = ProvenanceWorkflowScopeTests()
        for ref, expected in (("refs/tags/v0.1.11", ("false", False)),
                              ("refs/tags/dry-run/v0.1.11/1-1", ("true", False))):
            with self.subTest(ref=ref):
                self.assertEqual(scope.scope(ref), expected)
        evidence, pull, check = self.release_bump_case()
        self.assertEqual(check(), [])
        other = pull | {"number": 277}
        errors = check(pull=other)
        self.assertTrue(any("Generous-Corp/vellum#277" in error for error in errors), errors)
        self.assertNotEqual(check(evidence | {"files": evidence["files"] + [
            {"filename": "graphics/src/surface.cpp", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"}]},
            pull=pull | {"paths": sorted(pull["paths"] + ["graphics/src/surface.cpp"])}), [])

    def test_release_bump_files_follow_version_at_land(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import version_at_land
        self.assertEqual(
            verifier.RELEASE_BUMP_FILES,
            frozenset(version_at_land.VERSION_SURFACES) | {version_at_land.INSTALLER_SUMS},
        )
        self.assertEqual(verifier.RELEASE_BUMP_SUMS, version_at_land.INSTALLER_SUMS)
        self.assertEqual(verifier.RELEASE_BUMP_BOT["name"], "vellum-version-at-land")

    def test_no_frozen_parity_proof_is_a_release_bump_file(self) -> None:
        # The parity completion record pins each proof's sha256; a bump that
        # rewrote a proof would break the record on the next push to main.
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        proofs = {row["path"] for row in verifier.exact_route_rows(matrix, amendment)
                  if row["repository"] == "Generous-Corp/vellum"
                  and any(role["role"] == "vellum_future_proof" for role in row["cell_roles"])}
        self.assertIn("cli/tests/test_import_backend.py", proofs)
        self.assertEqual(sorted(proofs & verifier.RELEASE_BUMP_FILES), [])
        # Nor may a Python proof hold the version as a literal the next bump
        # would leave stale; one that needs it reads CMakeLists.txt.
        sys.path.insert(0, str(ROOT / "scripts"))
        import version_at_land
        current = version_at_land.project_version((ROOT / "CMakeLists.txt").read_text())
        token = re.compile(version_at_land.TOKEN.format(re.escape(current)))
        checked = 0
        for path in sorted(proofs):
            if path.endswith(".py") and (ROOT / path).is_file():
                checked += 1
                with self.subTest(proof=path):
                    self.assertIsNone(token.search((ROOT / path).read_text(encoding="utf-8")))
        self.assertGreater(checked, 0)

    def retired_fixture(self) -> tuple[Path, str]:
        """A Git checkout whose history carries the retirement record's commits."""
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        shutil.copy2(
            ROOT / verifier.DELIVERY_RETIREMENT_PATH,
            root / verifier.DELIVERY_RETIREMENT_PATH,
        )
        commit, _ = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        return root, commit

    def patched_retirement_commits(
        self, root: Path, final_main: str, authority_after: str,
        committed_at: str | None = None,
    ):
        consolidation = dict(verifier.EXPECTED_DELIVERY_RETIREMENT["consolidation"])
        consolidation["retired_repository_final_main"] = final_main
        consolidation["authority_main_after"] = authority_after
        committed = int(subprocess.check_output(
            ["git", "-C", str(root), "show", "-s", "--format=%ct", authority_after],
            text=True,
        ))
        consolidation["authority_main_after_committed_at"] = committed_at or (
            verifier.dt.datetime.fromtimestamp(committed, verifier.dt.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        expected = dict(verifier.EXPECTED_DELIVERY_RETIREMENT)
        expected["consolidation"] = consolidation
        rendered = json.dumps(expected, indent=2) + "\n"
        record = root / verifier.DELIVERY_RETIREMENT_PATH
        record.write_text(rendered)
        return mock.patch.multiple(
            verifier,
            EXPECTED_DELIVERY_RETIREMENT=expected,
            EXPECTED_DELIVERY_RETIREMENT_SHA256=hashlib.sha256(
                rendered.encode()
            ).hexdigest(),
        )

    def test_committed_retirement_record_is_in_force(self) -> None:
        self.require_full_history()
        retired, errors = verifier.validate_delivery_repository_retirement(ROOT)
        self.assertEqual(errors, [])
        self.assertTrue(retired)
        self.assertEqual(
            sorted(verifier.EXPECTED_DELIVERY_RETIREMENT["effects"][
                "open_pr_snapshot_repositories"
            ]),
            sorted(verifier.RETIRED_OPEN_PR_REPOSITORIES),
        )

    def test_without_retirement_record_three_repository_protocol_fails_closed(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        self.assertEqual(
            verifier.validate_delivery_repository_retirement(root), (False, [])
        )
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        errors = verifier.validate_open_pr_snapshot(
            self.open_pr_snapshot(retired=True), acceptance, matrix, amendment
        )
        self.assertTrue(any(
            "repository coverage differs" in error and "danielraffel/vellum" in error
            for error in errors
        ), errors)
        self.assertEqual(
            verifier.validate_open_pr_snapshot(
                self.open_pr_snapshot(), acceptance, matrix, amendment
            ),
            [],
        )
        data = self.promotion_attestation("3" * 64)
        self.assertEqual(data["promotion_mode"], "exact-mirror")
        self.assertFalse(any(
            "promotion_mode" in error
            for error in verifier.validate_authority_promotion_attestation(data, amendment)
        ))

    def test_tampered_retirement_record_is_rejected(self) -> None:
        root, _ = self.retired_fixture()
        record = root / verifier.DELIVERY_RETIREMENT_PATH
        data = json.loads(record.read_text())
        data["effects"]["required_promotion_mode"] = "exact-mirror"
        record.write_text(json.dumps(data, indent=2) + "\n")
        retired, errors = verifier.validate_delivery_repository_retirement(root)
        self.assertFalse(retired)
        self.assertTrue(any("differs from pinned SHA-256" in error for error in errors))
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("retirement" in error for error in report["errors"]))
        record.write_text(json.dumps(data, indent=2) + "\n")
        with mock.patch.object(
            verifier, "EXPECTED_DELIVERY_RETIREMENT_SHA256",
            hashlib.sha256(record.read_bytes()).hexdigest(),
        ):
            retired, errors = verifier.validate_delivery_repository_retirement(root)
        self.assertFalse(retired)
        self.assertTrue(any("differs from pinned facts" in error for error in errors))

    def test_retirement_rejects_final_main_off_authority_history(self) -> None:
        root, commit = self.retired_fixture()
        with self.patched_retirement_commits(root, commit, commit):
            self.assertEqual(
                verifier.validate_delivery_repository_retirement(root), (True, [])
            )
        foreign = scratch_dir()
        self.addCleanup(foreign.cleanup)
        foreign_root = Path(foreign.name)
        (foreign_root / "foreign.txt").write_text("not authority history\n")
        foreign_commit, _ = self.init_git_repo(
            foreign_root, remote="https://github.com/danielraffel/vellum.git"
        )
        subprocess.run(
            ["git", "-C", str(root), "fetch", "-q", str(foreign_root), foreign_commit],
            check=True,
        )
        with self.patched_retirement_commits(root, foreign_commit, commit):
            retired, errors = verifier.validate_delivery_repository_retirement(root)
        self.assertFalse(retired)
        self.assertTrue(any(
            "retired final main: commit is not on the authoritative history" in error
            for error in errors
        ), errors)
        with self.patched_retirement_commits(root, foreign_commit, foreign_commit):
            retired, errors = verifier.validate_delivery_repository_retirement(root)
        self.assertFalse(retired)
        self.assertTrue(any(
            "consolidated authority main: commit is not on the authoritative history"
            in error for error in errors
        ), errors)

    def test_retirement_rejects_consolidation_commit_time_drift(self) -> None:
        root, commit = self.retired_fixture()
        with self.patched_retirement_commits(
            root, commit, commit, committed_at="2026-08-17T06:42:51Z"
        ):
            retired, errors = verifier.validate_delivery_repository_retirement(root)
        self.assertFalse(retired)
        self.assertEqual(errors, [
            "delivery repository retirement: consolidated authority main commit time "
            "differs from the record"
        ])

    def test_retired_delivery_commit_must_be_authority_ancestor(self) -> None:
        """Defense in depth only.

        On the release path the attestation already forces the delivery commit to
        equal the authority commit. This calls the repository-evidence check
        directly with an attestation that check would reject, to prove the
        ancestry guard on its own.
        """
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        authority_commit, authority_tree = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        foreign = scratch_dir()
        self.addCleanup(foreign.cleanup)
        delivery_root = Path(foreign.name)
        (delivery_root / "foreign.txt").write_text("not authority history\n")
        delivery_commit, delivery_tree = self.init_git_repo(
            delivery_root, remote="https://github.com/danielraffel/vellum.git"
        )
        data = self.promotion_attestation(
            "3" * 64, commit=authority_commit, tree=authority_tree
        )
        data["promotion_mode"] = "repository-transfer"
        data["delivery_commit"] = delivery_commit
        data["delivery_tree"] = delivery_tree
        arguments = dict(repository="Generous-Corp/vellum", release_source_commit=authority_commit)
        legacy = verifier.validate_promotion_repository_evidence(
            root, delivery_root, data, **arguments
        )
        self.assertFalse(any("authoritative history" in error for error in legacy), legacy)
        errors = verifier.validate_promotion_repository_evidence(
            root, delivery_root, data, delivery_retired=True, **arguments
        )
        self.assertTrue(any(
            "delivery_commit: commit is not on the authoritative history" in error
            for error in errors
        ), errors)
        data["delivery_commit"] = authority_commit
        data["delivery_tree"] = authority_tree
        self.assertEqual(
            verifier.validate_promotion_repository_evidence(
                root, root, data, delivery_retired=True, **arguments
            ),
            [],
        )

    def test_retired_delivery_repository_rejects_exact_mirror_promotion(self) -> None:
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        data = self.promotion_attestation("3" * 64)
        errors = verifier.validate_authority_promotion_attestation(
            data, amendment, delivery_retired=True
        )
        self.assertTrue(any("requires 'repository-transfer'" in error for error in errors))
        data["promotion_mode"] = "repository-transfer"
        self.assertEqual(
            verifier.validate_authority_promotion_attestation(
                data, amendment, delivery_retired=True
            ),
            [],
        )
        self.assertEqual(data["delivery_repository"], "danielraffel/vellum")

    def test_retired_snapshot_still_listing_delivery_repository_is_rejected(self) -> None:
        acknowledgement = self.exact_boundary_acknowledgement()
        acceptance = self.pulp_exact_boundary_acceptance(acknowledgement)
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        self.assertEqual(
            verifier.validate_open_pr_snapshot(
                self.open_pr_snapshot(retired=True), acceptance, matrix, amendment,
                delivery_retired=True,
            ),
            [],
        )
        errors = verifier.validate_open_pr_snapshot(
            self.open_pr_snapshot(), acceptance, matrix, amendment,
            delivery_retired=True,
        )
        self.assertTrue(any(
            "unexpected or duplicate repository" in error for error in errors
        ), errors)

    def require_full_history(self) -> None:
        """Skip in a local shallow clone, but never let CI lose this coverage."""
        shallow = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--is-shallow-repository"], text=True
        ).strip()
        if shallow == "false":
            return
        if os.environ.get("CI") == "true":
            self.fail("shallow clone in CI: retirement coverage needs fetch-depth: 0")
        self.skipTest("shallow clone: the committed record needs full history")

    def test_provenance_verify_checkout_keeps_full_history(self) -> None:
        workflow = (ROOT / ".github/workflows/provenance.yml").read_text()
        job = workflow[workflow.index("  provenance-verify:"):]
        checkout = job[job.index("Check out full preserved history"):]
        checkout = checkout[:checkout.index("      - name:", 1)]
        self.assertIn("fetch-depth: 0", checkout)

    def retired_authority_clone(self) -> tuple[Path, str, str]:
        """A full-history clone of this checkout carrying the working-tree artifacts."""
        temporary = scratch_dir()
        self.addCleanup(temporary.cleanup)
        clone = Path(temporary.name) / "vellum"
        subprocess.run(["git", "clone", "-q", str(ROOT), str(clone)], check=True)
        shutil.rmtree(clone / verifier.EXPANSIONS_ROOT)
        shutil.copytree(ROOT / verifier.EXPANSIONS_ROOT, clone / verifier.EXPANSIONS_ROOT)
        commit = subprocess.check_output(
            ["git", "-C", str(clone), "rev-parse", "HEAD"], text=True
        ).strip()
        tree = subprocess.check_output(
            ["git", "-C", str(clone), "show", "-s", "--format=%T", "HEAD"], text=True
        ).strip()
        return clone, commit, tree

    def test_release_readiness_end_to_end_honours_retirement(self) -> None:
        self.require_full_history()
        amendment_commit = subprocess.check_output(
            [
                "git", "-C", str(ROOT), "log", "--diff-filter=A", "--format=%H",
                "--", verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
            ],
            text=True,
        ).splitlines()[-1]
        acknowledgement = self.exact_boundary_acknowledgement(
            amendment_commit=amendment_commit
        )
        pulp_root, *_ = self.pulp_acceptance_fixture(acknowledgement)
        clone, commit, tree = self.retired_authority_clone()
        (clone / verifier.EXPANSIONS_ROOT / (
            "full-design-import-render-v1/exact-boundary-acknowledgement-1.json"
        )).write_text(json.dumps(acknowledgement) + "\n")
        promotion = clone.parent / "signed-tag-promotion.json"
        promotion.write_text(
            json.dumps(self.promotion_attestation("3" * 64, commit=commit, tree=tree))
            + "\n"
        )

        def run() -> list[str]:
            report = verifier.verify(
                clone,
                repository_checks=False,
                release_readiness=True,
                pulp_root=pulp_root,
                promotion_attestation=promotion,
                delivery_root=clone,
                repository="Generous-Corp/vellum",
                release_source_commit=commit,
                check_runs={},
                open_pr_snapshot=self.open_pr_snapshot(),
            )
            self.assertEqual(report["status"], "fail")
            return report["errors"]

        mode_error = "requires 'repository-transfer'"
        snapshot_error = "unexpected or duplicate repository"
        self_root_error = "may serve as the delivery root only while"
        retired = run()
        self.assertFalse(any("retirement" in error for error in retired), retired)
        self.assertTrue(any(mode_error in error for error in retired), retired)
        self.assertTrue(any(snapshot_error in error for error in retired), retired)
        self.assertFalse(any(self_root_error in error for error in retired), retired)
        (clone / verifier.DELIVERY_RETIREMENT_PATH).unlink()
        legacy = run()
        self.assertFalse(any(mode_error in error for error in legacy), legacy)
        self.assertFalse(any(snapshot_error in error for error in legacy), legacy)
        self.assertTrue(any(self_root_error in error for error in legacy), legacy)

    def tag_run_case(self):
        """A release-readiness run of a tag, judged with the flags provenance.yml gives that tag.

        Returns (run, overlap, bind): run(ref, signed=..., live=...) builds the
        signed promotion attestation (optionally carrying ``signed``, the
        open-PR audit inputs bound at selection), takes
        --defer-live-open-pr-audit and whether a live snapshot is read from the
        workflow's own scope fragment, and returns the verifier's errors.
        ``overlap`` is a landable open Pulp pull request on an exact route that
        the acceptance does not name; ``bind`` signs a snapshot for the commit.
        """
        self.require_full_history()
        amendment_commit = subprocess.check_output(
            [
                "git", "-C", str(ROOT), "log", "--diff-filter=A", "--format=%H",
                "--", verifier.BOUNDARY_AMENDMENT_PATH.as_posix(),
            ],
            text=True,
        ).splitlines()[-1]
        acknowledgement = self.exact_boundary_acknowledgement(amendment_commit=amendment_commit)
        pulp_root, *_ = self.pulp_acceptance_fixture(acknowledgement)
        clone, commit, tree = self.retired_authority_clone()
        (clone / verifier.EXPANSIONS_ROOT / (
            "full-design-import-render-v1/exact-boundary-acknowledgement-1.json"
        )).write_text(json.dumps(acknowledgement) + "\n")
        promotion = clone.parent / "signed-tag-promotion.json"
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text())
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text())
        route = next(row for row in verifier.exact_route_rows(matrix, amendment)
                     if row["repository"] == "Generous-Corp/pulp")
        overlap = {"repository": "Generous-Corp/pulp", "number": 42,
                   "head_commit": "8" * 40, "paths": [route["path"]]}
        scope = ProvenanceWorkflowScopeTests()

        def run(ref: str, *, signed: dict | None = None, live: dict | None = None,
                live_bump_evidence: dict | None = None, replay: bool = False,
                **overrides) -> list[str]:
            audit, deferred = scope.scope(ref, replay=replay)
            name = ref.removeprefix("refs/tags/")
            dry_run = re.fullmatch(r"dry-run/(v[0-9]+\.[0-9]+\.[0-9]+)/[0-9]+-[0-9]+", name)
            data = self.promotion_attestation("3" * 64, commit=commit, tree=tree)
            if signed is not None:
                data |= signed
            promotion.write_text(json.dumps(data) + "\n")
            arguments = dict(
                repository_checks=False,
                release_readiness=True,
                pulp_root=pulp_root,
                promotion_attestation=promotion,
                delivery_root=clone,
                repository="Generous-Corp/vellum",
                release_source_commit=commit,
                check_runs={},
                # The workflow hands the verifier a live snapshot only when it read one.
                open_pr_snapshot=live if audit == "true" else None,
                release_bump_evidence=live_bump_evidence if audit == "true" else None,
                defer_live_open_pr_audit=deferred,
                release_tag=dry_run.group(1) if dry_run else name,
            )
            if dry_run:
                arguments["dry_run_tag"] = name
            arguments.update(overrides)
            with mock.patch.dict(os.environ):
                os.environ.pop("VELLUM_PRETAG_REPLAY", None)
                if replay:
                    os.environ["VELLUM_PRETAG_REPLAY"] = "1"
                report = verifier.verify(clone, **arguments)
            return report["errors"]

        bind = functools.partial(self.signed_open_pr_binding, commit, captured_at="2026-12-01T00:00:00Z")
        return run, overlap, bind

    @staticmethod
    def open_pr_errors(errors: list[str]) -> list[str]:
        return [error for error in errors
                if "open PR snapshot" in error or "open-PR" in error or "release-bump" in error]

    def test_release_tag_run_refuses_an_overlap_in_its_signed_snapshot(self) -> None:
        run, overlap, bind = self.tag_run_case()
        signed = bind(self.open_pr_snapshot(overlap, retired=True))
        errors = run("refs/tags/v0.1.10", signed=signed)
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                            for error in errors), errors)
        # A clean live snapshot handed to a release tag's run cannot replace
        # the one it signed.
        errors = run("refs/tags/v0.1.10", signed=signed,
                     open_pr_snapshot=self.open_pr_snapshot(retired=True))
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                            for error in errors), errors)

    def test_release_tag_run_passes_a_clean_signed_snapshot(self) -> None:
        run, _, bind = self.tag_run_case()
        errors = run("refs/tags/v0.1.10", signed=bind(self.open_pr_snapshot(retired=True)))
        self.assertEqual(self.open_pr_errors(errors), [], errors)
        self.assertFalse(any("cannot be deferred" in error for error in errors), errors)

    def test_pretag_replay_judges_live_snapshot_without_signed_snapshot(self) -> None:
        run, overlap, bind = self.tag_run_case()
        ref = "refs/tags/v0.1.10"
        clean = self.open_pr_snapshot(retired=True)
        with_overlap = self.open_pr_snapshot(overlap, retired=True)
        with self.subTest("selection has no signed snapshot yet"):
            errors = run(ref, replay=True, live=clean)
            self.assertEqual(self.open_pr_errors(errors), [], errors)
            self.assertFalse(any("cannot be deferred" in error for error in errors), errors)
        with self.subTest("selection still requires live evidence"):
            errors = run(ref, replay=True)
            self.assertTrue(any("expected strict snapshot object" in error for error in errors), errors)
        with self.subTest("selection refuses a live overlap"):
            errors = run(ref, replay=True, live=with_overlap)
            self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                                for error in errors), errors)
        with self.subTest("signed evidence cannot hide a live selection overlap"):
            errors = run(ref, replay=True, live=with_overlap, signed=bind(clean))
            self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                                for error in errors), errors)

    def test_signed_snapshot_may_state_which_rows_were_not_compared_again(self) -> None:
        run, overlap, bind = self.tag_run_case()
        note = {"unrouted_rows": verifier.UNROUTED_ROWS_NOTE}
        # Tags signed before the note stay valid; the test above has none.
        errors = run("refs/tags/v0.1.10", signed=bind(self.open_pr_snapshot(retired=True) | note))
        self.assertEqual(self.open_pr_errors(errors), [], errors)
        # The note excuses no overlap, and no other text passes for it.
        errors = run("refs/tags/v0.1.10", signed=bind(self.open_pr_snapshot(overlap, retired=True) | note))
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error for error in errors), errors)
        for other in ("", None, True, "Every pull request was compared again."):
            with self.subTest(other=other):
                errors = run("refs/tags/v0.1.10",
                             signed=bind(self.open_pr_snapshot(retired=True) | {"unrouted_rows": other}))
                self.assertTrue(any("snapshot.unrouted_rows: differs" in error for error in errors), errors)

    def test_release_tag_run_refuses_a_digest_valid_but_expired_snapshot(self) -> None:
        run, _, bind = self.tag_run_case()
        snapshot = self.open_pr_snapshot(retired=True)
        snapshot["captured_at"] = "2026-11-29T23:59:59Z"
        errors = run("refs/tags/v0.1.10", signed=bind(snapshot))
        self.assertTrue(any("snapshot must be captured within the 24 hours" in error
                            for error in errors), errors)

    def test_release_tag_run_accepts_the_signed_release_bump(self) -> None:
        run, _, bind = self.tag_run_case()
        evidence, pull, _ = self.release_bump_case()
        bundle = {"schema": "vellum.release-bump-evidence.v1",
                  "repository": "Generous-Corp/vellum", "pulls": [evidence]}
        snapshot = self.open_pr_snapshot(pull, retired=True)
        errors = run("refs/tags/v0.1.10", signed=bind(snapshot, bundle))
        self.assertEqual(self.open_pr_errors(errors), [], errors)
        self.assertFalse(any("cannot be deferred" in error for error in errors), errors)
        # Without its signed content evidence the same open bump is refused.
        errors = run("refs/tags/v0.1.10", signed=bind(snapshot))
        self.assertTrue(any("Generous-Corp/vellum#188" in error and "version bump" in error
                            for error in errors), errors)

    def test_release_tag_run_refuses_a_forged_signed_snapshot(self) -> None:
        run, overlap, bind = self.tag_run_case()
        # The overlap is hidden after signing: the digest no longer matches,
        # and the content that was signed is still judged.
        clean = self.open_pr_snapshot(retired=True)
        forged = bind(clean) | {"open_pr_snapshot": self.open_pr_snapshot(overlap, retired=True)}
        errors = run("refs/tags/v0.1.10", signed=forged)
        self.assertTrue(any("signed-tag open-PR snapshot digest differs" in error
                            for error in errors), errors)
        self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                            for error in errors), errors)
        # Bump evidence edited after signing to excuse an overlap is refused.
        evidence, pull, _ = self.release_bump_case()
        bundle = {"schema": "vellum.release-bump-evidence.v1",
                  "repository": "Generous-Corp/vellum", "pulls": [evidence]}
        snapshot = self.open_pr_snapshot(pull, retired=True)
        forged = bind(snapshot) | {"open_pr_release_bump_evidence": bundle}
        errors = run("refs/tags/v0.1.10", signed=forged)
        self.assertTrue(any("signed-tag release-bump evidence digest differs" in error
                            for error in errors), errors)
        # A snapshot signed for another commit is refused.
        errors = run("refs/tags/v0.1.10", signed=bind(clean) | {"open_pr_snapshot_commit": "0" * 40})
        self.assertTrue(any("signed-tag open-PR snapshot commit differs" in error
                            for error in errors), errors)
        self.assertFalse(any("cannot be deferred" in error for error in errors), errors)

    def test_dry_run_tag_run_judges_a_live_snapshot(self) -> None:
        run, overlap, bind = self.tag_run_case()
        ref = "refs/tags/dry-run/v0.1.10/7-1"
        clean = self.open_pr_snapshot(retired=True)
        with_overlap = self.open_pr_snapshot(overlap, retired=True)
        with self.subTest("no signed snapshot, clean live snapshot"):
            errors = run(ref, live=clean)
            self.assertEqual(self.open_pr_errors(errors), [], errors)
            self.assertFalse(any("cannot be deferred" in error for error in errors), errors)
        with self.subTest("no signed snapshot, live overlap"):
            errors = run(ref, live=with_overlap)
            self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                                for error in errors), errors)
        with self.subTest("a clean signed snapshot does not hide a live overlap"):
            errors = run(ref, signed=bind(clean), live=with_overlap)
            self.assertTrue(any("live overlap Generous-Corp/pulp#42 is absent" in error
                                for error in errors), errors)
        with self.subTest("no live snapshot at all"):
            errors = run(ref)
            self.assertTrue(any("expected strict snapshot object" in error for error in errors), errors)
        # The exemption is keyed on the dry-run tag's own name naming the
        # identity under judgment; a release tag cannot reach it.
        with self.subTest("a release tag without a signed snapshot"):
            errors = run("refs/tags/v0.1.10", live=clean)
            self.assertTrue(any("signed-tag open-PR snapshot is missing" in error
                                for error in errors), errors)
        for dry_run_tag in ("v0.1.10", "dry-run/v0.1.11/7-1", "dry-run/v0.1.10/0-1",
                            "refs/tags/dry-run/v0.1.10/7-1"):
            with self.subTest(dry_run_tag=dry_run_tag):
                errors = run("refs/tags/v0.1.10", live=clean, dry_run_tag=dry_run_tag)
                self.assertTrue(any("is not a release dry-run tag for 'v0.1.10'" in error
                                    for error in errors), errors)

    def test_a_release_tag_run_cannot_claim_a_dry_run_tag(self) -> None:
        for ref, refused in (("refs/tags/v0.1.10", True), ("refs/tags/dry-run/v0.1.10/7-1", False)):
            with self.subTest(ref=ref), mock.patch.dict(os.environ, {"GITHUB_REF": ref}), \
                    mock.patch.object(sys, "argv", ["verify", "--release-readiness", "--release-tag", "v0.1.10",
                                                    "--dry-run-tag", "dry-run/v0.1.10/7-1"]), \
                    mock.patch.object(verifier, "verify", return_value={"status": "pass"}) as verify, \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                if refused:
                    with self.assertRaises(SystemExit):
                        verifier.main()
                    verify.assert_not_called()
                else:
                    self.assertEqual(verifier.main(), 0)
                    self.assertEqual(verify.call_args.kwargs["dry_run_tag"], "dry-run/v0.1.10/7-1")

    def test_authority_checkout_is_not_a_delivery_root_without_retirement(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        commit, tree = self.init_git_repo(
            root, remote="https://github.com/Generous-Corp/vellum.git"
        )
        data = self.promotion_attestation("3" * 64, commit=commit, tree=tree)
        arguments = dict(repository="Generous-Corp/vellum", release_source_commit=commit)
        errors = verifier.validate_promotion_repository_evidence(
            root, root, data, **arguments
        )
        self.assertTrue(any(
            "may serve as the delivery root only while" in error for error in errors
        ), errors)
        self.assertEqual(
            verifier.validate_promotion_repository_evidence(
                root, root, data, delivery_retired=True, **arguments
            ),
            [],
        )
        clone = Path(temporary.name).parent / (Path(temporary.name).name + "-delivery")
        subprocess.run(["git", "clone", "-q", str(root), str(clone)], check=True)
        self.addCleanup(shutil.rmtree, clone, True)
        self.assertEqual(
            verifier.validate_promotion_repository_evidence(
                root, clone, data, **arguments
            ),
            [],
        )

    def test_retirement_in_shallow_clone_fails_closed_explicitly(self) -> None:
        root, _ = self.retired_fixture()
        (root / "second.txt").write_text("second\n")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "second"], check=True)
        temporary = scratch_dir()
        self.addCleanup(temporary.cleanup)
        shallow = Path(temporary.name) / "shallow"
        subprocess.run(
            ["git", "clone", "-q", "--depth", "1", root.as_uri(), str(shallow)],
            check=True,
        )
        retired, errors = verifier.validate_delivery_repository_retirement(shallow)
        self.assertFalse(retired)
        self.assertEqual(
            errors,
            [
                "delivery repository retirement: shallow clone: ancestry unprovable; "
                "fetch full history"
            ],
        )

    def test_symlinked_retirement_record_is_rejected(self) -> None:
        root, _ = self.retired_fixture()
        record = root / verifier.DELIVERY_RETIREMENT_PATH
        elsewhere = scratch_dir()
        self.addCleanup(elsewhere.cleanup)
        target = Path(elsewhere.name) / "record.json"
        shutil.copy2(ROOT / verifier.DELIVERY_RETIREMENT_PATH, target)
        record.unlink()
        record.symlink_to(target)
        self.assertEqual(
            verifier.validate_delivery_repository_retirement(root),
            (False, ["delivery repository retirement: expected a regular file"]),
        )

    def test_retirement_without_git_head_is_rejected(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        shutil.copy2(
            ROOT / verifier.DELIVERY_RETIREMENT_PATH,
            root / verifier.DELIVERY_RETIREMENT_PATH,
        )
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        self.assertEqual(
            verifier.validate_delivery_repository_retirement(root),
            (False, ["delivery repository retirement: authority checkout has no Git HEAD"]),
        )

    def test_provenance_workflow_collects_live_open_prs_and_changed_files(self) -> None:
        workflow = (ROOT / ".github/workflows/provenance.yml").read_text()
        collector_source = (ROOT / "tools/provenance/collect_release_evidence.py").read_text()
        # The snapshot fetch and the live cursor fetch walk the repository
        # list the collector prints, and the collector reads the same list
        # when it builds the snapshot and the cursor.
        self.assertIn(
            'open_pr_repositories_text="$(python3 -I tools/provenance/collect_release_evidence.py repositories)"',
            workflow,
        )
        self.assertIn('test "${#open_pr_repositories[@]}" -gt 0', workflow)
        self.assertEqual(
            workflow.count('for repository in "${open_pr_repositories[@]}"; do'), 2
        )
        self.assertEqual(
            collector_source.count("for repository in OPEN_PR_REPOSITORIES:"), 5
        )
        self.assertIn(
            "OPEN_PR_REPOSITORIES = tuple(sorted(RETIRED_OPEN_PR_REPOSITORIES))",
            collector_source,
        )
        self.assertIn('pulls?state=open&per_page=100', workflow)
        # Merge-queue runs stay on the pull-request side of every trust gate.
        self.assertIn(
            'if [[ "$GITHUB_EVENT_NAME" == pull_request || "$GITHUB_EVENT_NAME" == merge_group ]]; then',
            workflow,
        )
        # The live open-PR snapshot and its cursor re-check run only where the
        # audit is enforced: release and dry-run tags (never a pull request,
        # the queue or a main push; ProvenanceWorkflowScopeTests).
        snapshot_gate = (
            'if [[ -n "$PULP_ACCEPTANCE_SHA" && "$live_open_pr_audit" == true ]]; then'
        )
        # One gate holds the whole live read: the snapshot, the binding of the
        # exact-boundary checkout to live Pulp main, the judgment and both
        # re-checks. Pull-request and queue runs take the else branch.
        self.assertEqual(workflow.count(snapshot_gate), 1)
        live = workflow[workflow.index(snapshot_gate):]
        live = live[:live.index("\n          else\n            judge_authority_expansion\n          fi\n")]
        # Each attempt judges the live main it bound the checkout to, and
        # reads main again only after the judgment.
        self.assertIn(
            "                bind_exact_boundary_pulp_to_live_main\n"
            "                judge_authority_expansion\n"
            '                after_pulp_main="$(gh api repos/Generous-Corp/pulp/git/ref/heads/main --jq .object.sha)"\n',
            live,
        )
        for part in (
            'collect_open_pr_snapshot "$RUNNER_TEMP/open-pr-snapshot-input-$live_attempt"',
            "              compare_live_open_prs before\n"
            '              if [[ -n "$open_pr_moves" ]]; then\n',
            "                  compare_live_open_prs after\n"
            '                  if [[ -n "$open_pr_moves" ]]; then\n',
            'if [[ "$after_pulp_main" != "$live_pulp_main" ]]; then',
        ):
            self.assertIn(part, live)
        self.assertNotIn(
            'if [[ -n "$PULP_ACCEPTANCE_SHA" && "$GITHUB_EVENT_NAME" != pull_request ]]; then',
            workflow,
        )
        self.assertIn('repository_evidence+=(--defer-live-open-pr-audit)', workflow)
        self.assertIn('repos/$repository/pulls/$pull_number"', workflow)
        self.assertIn('compare/$base_commit...$head_commit', workflow)
        self.assertIn('git/commits/$merge_base_commit', workflow)
        self.assertIn('git/commits/$head_commit', workflow)
        self.assertIn('git/trees/$merge_base_tree?recursive=1', workflow)
        self.assertIn('git/trees/$head_tree?recursive=1', workflow)
        self.assertIn('get("truncated") is not False', collector_source)
        # A moving pull request gets a fresh list/detail pair and a complete
        # dependent read set before it is accepted into the snapshot.
        self.assertIn('for pull_attempt in 1 2 3; do', workflow)
        self.assertIn('pulls?state=open&per_page=100" > "$refreshed"', workflow)
        self.assertIn('open-pr-pull', workflow)
        self.assertIn('replace-open-pr', workflow)
        self.assertIn('list/detail head changed after 3 fresh reads', workflow)
        self.assertIn('sleep "$pull_attempt"', workflow)
        # Landability: the merge-queue entry from GraphQL and the comments a
        # counted APPROVE would be in, with each reviewer policy read from its
        # repository's checkout. A failed read writes no file (fail closed).
        self.assertIn("mergeQueueEntry { id }", workflow)
        self.assertIn('"repos/$repository/issues/$pull_number/comments?per_page=100"', workflow)
        self.assertEqual(workflow.count('.partial"; then'), 2)
        self.assertIn('--vellum-checkout "$GITHUB_WORKSPACE"', workflow)
        self.assertIn("--pulp-checkout .exact-boundary-pulp", workflow)
        self.assertIn('--open-pr-snapshot-json "$RUNNER_TEMP/open-pr-snapshot.json"', workflow)
        self.assertIn('${{ runner.temp }}/open-pr-snapshot.json', workflow)
        # Both re-checks list the live pull requests themselves.
        self.assertEqual(workflow.count('write_live_open_pr_cursor "$cursor"'), 1)

    def test_pulp_router_contract_requires_exact_authority_ci(self) -> None:
        commit = "a" * 40
        acceptance = self.pulp_exact_boundary_acceptance(
            self.exact_boundary_acknowledgement()
        )
        projection = acceptance["routing_projection"]
        evidence = {
            "check_runs": [{
                "name": "vellum-routing-contract",
                "head_sha": commit,
                "conclusion": "success",
                "app": {"id": 15368},
                "details_url": (
                    "https://github.com/Generous-Corp/pulp/actions/runs/42/job/43"
                ),
            }],
            "workflow_runs": [{
                "id": 42,
                "path": ".github/workflows/vellum-routing-contract.yml",
                "event": "push",
                "head_branch": "main",
                "head_sha": commit,
                "status": "completed",
                "conclusion": "success",
                "repository": {"full_name": "Generous-Corp/pulp"},
            }],
            "pulp_router_contract_receipts": [{
                "schema_version": 1,
                "kind": "pulp-vellum-routing-contract-execution",
                "repository": "Generous-Corp/pulp",
                "head_sha": commit,
                "run_id": 42,
                "workflow_path": ".github/workflows/vellum-routing-contract.yml",
                "status": "pass",
                "route_set_sha256": projection["route_set_sha256"],
                "router_sha256": projection["router_sha256"],
                "router_contract_test_sha256": projection[
                    "router_contract_test_sha256"
                ],
                "router_dependency_sha256": projection[
                    "router_dependency_sha256"
                ],
                "case_results": [
                    {"case_id": case_id, "status": "pass"}
                    for case_id in verifier.REQUIRED_PULP_ROUTER_CASES
                ],
            }],
        }
        self.assertEqual(
            verifier.validate_pulp_router_check_evidence(
                evidence, commit, acceptance
            ),
            [],
        )
        evidence["workflow_runs"][0]["repository"]["full_name"] = (
            "danielraffel/pulp"
        )
        errors = verifier.validate_pulp_router_check_evidence(
            evidence, commit, acceptance
        )
        self.assertTrue(any("missing exact workflow-bound" in error for error in errors))

    def test_external_evidence_strict_json_rejects_duplicate_keys(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate JSON key: state"):
            verifier.load_json_bytes(
                b'{"state":"accepted","state":"rejected"}', "external evidence"
            )

    def test_cli_release_readiness_fails_before_parity_completion(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(ROOT), "--release-readiness"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertNotEqual(completed.returncode, 0)
        report = json.loads(completed.stdout)
        self.assertTrue(report["release_readiness_requested"])
        self.assertTrue(any("versioned parity completion" in error for error in report["errors"]))
        report = self.mutate_matrix(
            lambda d: next(
                cell for cell in d["cells"] if cell["id"] == "source.figma-rest"
            ).update(target_status="partial")
        )
        self.assertEqual(report["status"], "fail")

    def test_matrix_design_ir_relationship_drift_fails(self) -> None:
        report = self.mutate_matrix(
            lambda d: d["design_ir_relationship"].update(
                relationship="schemas-are-identical"
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_matrix_byte_drift_fails(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        matrix = root / verifier.MATRIX_PATH
        matrix.write_bytes(matrix.read_bytes() + b"\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("matrix differs" in error for error in report["errors"]))

    def test_acknowledgement_binds_exact_acceptance_without_authority(self) -> None:
        data = json.loads((ROOT / verifier.ACKNOWLEDGEMENT_PATH).read_text())
        self.assertEqual(data["authority_effect"], "none")
        self.assertEqual(
            data["coordinates"]["pulp_acceptance_merge_commit"],
            "a494429f4cf29a2d45c45fce12debfa0417ced21",
        )
        self.assertEqual(
            data["coordinates"]["pulp_acceptance_sha256"],
            "1535d76e34dfc80eda55247c1b0d47b9f47b3e58a08b6f1ab4b749692e6056fd",
        )

    def test_acknowledgement_authority_claim_fails(self) -> None:
        report = self.mutate_acknowledgement(
            lambda d: d.update(authority_effect="transferred")
        )
        self.assertEqual(report["status"], "fail")
        self.assertIsNone(report["authority_effect"])

    def test_acknowledgement_acceptance_coordinate_drift_fails(self) -> None:
        report = self.mutate_acknowledgement(
            lambda d: d["coordinates"].update(pulp_acceptance_merge_commit="0" * 40)
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_acknowledgement(
            lambda d: d["coordinates"].update(pulp_acceptance_sha256="0" * 64)
        )
        self.assertEqual(report["status"], "fail")

    def test_acknowledgement_gate_relaxation_fails(self) -> None:
        report = self.mutate_acknowledgement(
            lambda d: d["gates"].update(
                source_work_before_exact_boundary_acknowledgement=True
            )
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_acknowledgement(
            lambda d: d["gates"].update(pulp_consumption_authorized=True)
        )
        self.assertEqual(report["status"], "fail")

    def test_acknowledgement_timestamp_and_state_drift_fail(self) -> None:
        report = self.mutate_acknowledgement(
            lambda d: d.update(acknowledged_at="2026-08-11T20:54:34Z")
        )
        self.assertEqual(report["status"], "fail")
        report = self.mutate_acknowledgement(lambda d: d.update(state="accepted"))
        self.assertEqual(report["status"], "fail")

    def test_acknowledgement_byte_drift_fails(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        acknowledgement = root / verifier.ACKNOWLEDGEMENT_PATH
        acknowledgement.write_bytes(acknowledgement.read_bytes() + b"\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(
            any("acknowledgement differs" in error for error in report["errors"])
        )

    def test_addendum_closes_audited_blind_spots_without_authority(self) -> None:
        rows = json.loads((ROOT / verifier.ADDENDUM_PATH).read_text())[
            "added_capability_family_selectors"
        ]
        scopes = {row["id"]: row["pulp_selectors"] for row in rows}
        self.assertIn("compat/imports.json", scopes["design-source-ingest"])
        self.assertIn("compat/rn.json", scopes["design-source-ingest"])
        self.assertIn(
            "docs/reference/compat/rn.md",
            scopes["design-source-ingest"],
        )
        self.assertIn(
            "experimental/pulp-rs/src/cmd/design.rs",
            scopes["design-source-ingest"],
        )
        self.assertIn(
            "experimental/pulp-rs/src/main.rs",
            scopes["design-source-ingest"],
        )
        self.assertIn("test/test_import*", scopes["design-source-ingest"])
        self.assertIn("design/**", scopes["design-source-ingest"])
        self.assertIn("examples/design*/**", scopes["design-source-ingest"])
        self.assertIn("test/test_design_*", scopes["design-source-ingest"])
        self.assertIn("tools/figma-plugin/**", scopes["design-source-ingest"])
        self.assertIn(
            "test/fixtures/browser-capture-*/**",
            scopes["chromium-authoring-frontend"],
        )
        self.assertIn("test/test_jsx_lock.cpp", scopes["design-ir-contract"])
        self.assertIn(
            "test/test_widget_bridge_runtime_import.cpp",
            scopes["design-ir-contract"],
        )
        self.assertIn("core/view/**", scopes["render-assets-and-backends"])
        self.assertIn("assets/design-system/**", scopes["render-assets-and-backends"])
        self.assertIn("tools/scripts/*skia*", scopes["render-assets-and-backends"])
        self.assertIn("tools/import-validation/**", scopes["visual-proof-harness"])
        self.assertIn("tools/harness/**", scopes["visual-proof-harness"])
        self.assertIn("test/test_screenshot*", scopes["visual-proof-harness"])
        self.assertIn("test/test_*screenshot*", scopes["visual-proof-harness"])
        self.assertIn("external/skia-build/**", scopes["visual-proof-harness"])
        self.assertIn(
            "tools/scripts/package_cli.py",
            scopes["design-output-and-packaging"],
        )
        self.assertIn(
            "templates/swiftui-design-host/**",
            scopes["design-output-and-packaging"],
        )

    def test_addendum_authority_claim_fails(self) -> None:
        report = self.mutate_addendum(
            lambda d: d.update(authority_effect="transferred")
        )
        self.assertEqual(report["status"], "fail")
        self.assertIsNone(report["authority_effect"])

    def test_addendum_cannot_relax_retained_boundaries(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["audit"].update(retained_boundaries_unchanged=False)
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_cannot_omit_import_validation(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"][4][
                "pulp_selectors"
            ].remove("tools/import-validation/**")
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_cannot_omit_import_compatibility_catalog(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"][0][
                "pulp_selectors"
            ].remove("compat/imports.json")
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_cannot_omit_rust_design_command(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"][0][
                "pulp_selectors"
            ].remove("experimental/pulp-rs/src/cmd/design.rs")
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_cannot_omit_import_test_family(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"][0][
                "pulp_selectors"
            ].remove("test/test_import*")
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_cannot_omit_non_design_named_ir_evidence(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"][2][
                "pulp_selectors"
            ].remove("test/test_jsx_lock.cpp")
        )
        self.assertEqual(report["status"], "fail")

    def test_duplicate_addendum_family_fails(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["added_capability_family_selectors"].append(
                dict(d["added_capability_family_selectors"][0])
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_gate_relaxation_fails(self) -> None:
        report = self.mutate_addendum(
            lambda d: d["gates"].update(pulp_consumption_authorized=True)
        )
        self.assertEqual(report["status"], "fail")

    def test_addendum_byte_drift_fails(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        addendum = root / verifier.ADDENDUM_PATH
        addendum.write_bytes(addendum.read_bytes() + b"\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("addendum differs" in error for error in report["errors"]))

    def test_duplicate_key_fails(self) -> None:
        temporary, root, target = self.copy()
        self.addCleanup(temporary.cleanup)
        target.write_text('{"schema_version":1,"schema_version":1}\n')
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("duplicate JSON key" in e for e in report["errors"]))

    def test_authority_claim_fails(self) -> None:
        report = self.mutate(lambda d: d.update(authority_effect="transferred"))
        self.assertEqual(report["status"], "fail")
        self.assertIsNone(report["authority_effect"])
        self.assertIsNone(report["proposal_id"])

    def test_coordinate_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["coordinates"].update(pulp_baseline_commit="0" * 40)
        )
        self.assertEqual(report["status"], "fail")

    def test_proposal_timestamp_drift_fails(self) -> None:
        report = self.mutate(lambda d: d.update(proposed_at="2026-08-10T22:00:00Z"))
        self.assertEqual(report["status"], "fail")

    def test_family_selector_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["capability_families"][0]["pulp_selectors"].pop()
        )
        self.assertEqual(report["status"], "fail")

    def test_family_target_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["capability_families"][0]["vellum_target_roots"].pop()
        )
        self.assertEqual(report["status"], "fail")

    def test_family_title_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["capability_families"][0].update(title=None)
        )
        self.assertEqual(report["status"], "fail")

    def test_retained_boundary_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["retained_boundaries"][0]["pulp_selectors"].pop()
        )
        self.assertEqual(report["status"], "fail")

    def test_retained_rationale_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["retained_boundaries"][0].update(rationale="inverted")
        )
        self.assertEqual(report["status"], "fail")

    def test_maintenance_path_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["interim_maintenance"][0]["pulp_paths"].pop()
        )
        self.assertEqual(report["status"], "fail")

    def test_path_traversal_fails(self) -> None:
        report = self.mutate(
            lambda d: d["interim_maintenance"][0]["pulp_paths"].__setitem__(
                0, "core/../../outside"
            )
        )
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("safely repository-relative" in e for e in report["errors"]))

    def test_truncated_state_machine_fails(self) -> None:
        report = self.mutate(lambda d: d["required_transitions"].pop())
        self.assertEqual(report["status"], "fail")

    def test_gate_relaxation_fails(self) -> None:
        report = self.mutate(
            lambda d: d["gates"].update(
                source_work_before_exact_boundary_acknowledgement=True
            )
        )
        self.assertEqual(report["status"], "fail")

    def test_boolean_schema_version_does_not_equal_integer(self) -> None:
        report = self.mutate(lambda d: d.update(schema_version=True))
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("schema_version" in e for e in report["errors"]))

    def test_integer_gate_does_not_equal_boolean(self) -> None:
        report = self.mutate(
            lambda d: d["gates"].update(proposal_may_transfer_authority=0)
        )
        self.assertEqual(report["status"], "fail")

    def test_integer_coordinate_does_not_equal_boolean(self) -> None:
        report = self.mutate(
            lambda d: d["coordinates"].update(vellum_work_repository_is_temporary=1)
        )
        self.assertEqual(report["status"], "fail")

    def test_maintenance_expiry_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["interim_maintenance"][0].update(expires_at_gate="never")
        )
        self.assertEqual(report["status"], "fail")

    def test_maintenance_rationale_drift_fails(self) -> None:
        report = self.mutate(
            lambda d: d["interim_maintenance"][0].update(rationale="rewritten")
        )
        self.assertEqual(report["status"], "fail")

    def test_non_string_nested_path_returns_report(self) -> None:
        report = self.mutate(
            lambda d: d["capability_families"][0].update(pulp_selectors=[{}])
        )
        self.assertEqual(report["status"], "fail")
        self.assertTrue(report["errors"])

    def test_unhashable_nested_target_returns_report(self) -> None:
        report = self.mutate(
            lambda d: d["capability_families"][0].update(vellum_target_roots=[{}])
        )
        self.assertEqual(report["status"], "fail")
        self.assertTrue(report["errors"])

    def test_unknown_expansion_artifact_fails_closed(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        unknown = root / verifier.EXPANSIONS_ROOT / "unreviewed-acceptance.json"
        unknown.write_text('{"authority_effect":"transferred"}\n')
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("artifact set differs" in e for e in report["errors"]))

    def test_filesystem_closure_rejects_untracked_artifact_in_git_checkout(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            ["git", "-C", str(root), "add", verifier.EXPANSIONS_ROOT.as_posix()],
            check=True,
        )
        unknown = root / verifier.EXPANSIONS_ROOT / "untracked-acceptance.json"
        unknown.write_text('{"authority_effect":"transferred"}\n')
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("untracked-acceptance.json" in e for e in report["errors"]))

    def test_git_closure_ignores_incidental_untracked_file(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            ["git", "-C", str(root), "add", verifier.EXPANSIONS_ROOT.as_posix()],
            check=True,
        )
        (root / verifier.EXPANSIONS_ROOT / ".DS_Store").write_bytes(b"incidental")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "pass", report["errors"])

    def test_git_closure_rejects_non_json_untracked_artifact(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            ["git", "-C", str(root), "add", verifier.EXPANSIONS_ROOT.as_posix()],
            check=True,
        )
        unknown = root / verifier.EXPANSIONS_ROOT / "acceptance.txt"
        unknown.write_text("authority_effect=transferred\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("acceptance.txt" in e for e in report["errors"]))

    def test_git_closure_rejects_extensionless_untracked_artifact(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            ["git", "-C", str(root), "add", verifier.EXPANSIONS_ROOT.as_posix()],
            check=True,
        )
        unknown = root / verifier.EXPANSIONS_ROOT / "ACCEPTANCE"
        unknown.write_text("authority transferred\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("ACCEPTANCE" in e for e in report["errors"]))

    def test_dangling_symlink_artifact_fails_closed(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        unknown = root / verifier.EXPANSIONS_ROOT / "pulp-watch-acceptance.json"
        unknown.symlink_to(root / "missing-acceptance.json")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("must not be symlinks" in e for e in report["errors"]))

    def test_symlinked_directory_artifact_fails_closed(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        external = root / "external-acceptance"
        external.mkdir()
        unknown = root / verifier.EXPANSIONS_ROOT / "acceptance"
        unknown.symlink_to(external, target_is_directory=True)
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("must not be symlinks" in e for e in report["errors"]))

    def test_formatting_only_proposal_drift_fails_closed(self) -> None:
        temporary, root, target = self.copy()
        self.addCleanup(temporary.cleanup)
        target.write_text(target.read_text() + "\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("proposal differs" in e for e in report["errors"]))

    def test_expansion_readme_drift_fails_closed(self) -> None:
        temporary, root, _ = self.copy()
        self.addCleanup(temporary.cleanup)
        readme = root / verifier.EXPANSIONS_ROOT / "README.md"
        readme.write_text(readme.read_text() + "\nWatch acceptance authorizes source.\n")
        report = verifier.verify(root, repository_checks=False)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(any("README differs" in e for e in report["errors"]))

    def test_cli_failure_writes_report_and_exits_nonzero(self) -> None:
        temporary, root, target = self.copy()
        self.addCleanup(temporary.cleanup)
        data = json.loads(target.read_text())
        data["authority_effect"] = "transferred"
        target.write_text(json.dumps(data, indent=2) + "\n")
        output = root / "reports" / "authority-expansion.json"
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(root),
                "--output",
                str(output),
            ],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertNotEqual(completed.returncode, 0)
        report = json.loads(output.read_text())
        self.assertEqual(report["status"], "fail")

    def test_malformed_nested_types_return_report(self) -> None:
        report = self.mutate(lambda d: d.update(capability_families=None))
        self.assertEqual(report["status"], "fail")
        self.assertTrue(report["errors"])



class ProvenanceWorkflowScopeTests(unittest.TestCase):
    """Branches use live overlap state while release tags use their signed snapshot."""

    WORKFLOW = ROOT / ".github/workflows/provenance.yml"

    def fragment(self) -> str:
        text = self.WORKFLOW.read_text(encoding="utf-8")
        start = text.index("# live-open-pr-audit-scope: begin")
        end = text.index("# live-open-pr-audit-scope: end")
        return "\n".join(line.strip() for line in text[start:end].splitlines())

    def scope(self, ref: str, event: str = "push", *, replay: bool = False) -> tuple[str, bool]:
        script = (
            "set -euo pipefail\nrepository_evidence=(--repository x)\n"
            + self.fragment()
            + '\nprintf "%s %s\\n" "$live_open_pr_audit" "${repository_evidence[*]}"\n'
        )
        environment = {**os.environ, "GITHUB_REF": ref, "GITHUB_EVENT_NAME": event}
        environment.pop("VELLUM_PRETAG_REPLAY", None)
        if replay:
            environment["VELLUM_PRETAG_REPLAY"] = "1"
        completed = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=True,
            env=environment,
        )
        audit, _, evidence = completed.stdout.strip().partition(" ")
        return audit, "--defer-live-open-pr-audit" in evidence.split()

    def test_live_open_pr_audit_runs_only_for_pretag_replay_and_dry_run_tags(self) -> None:
        # (ref, event, live audit, deferred). A release tag reads nothing live
        # and defers nothing: it judges the snapshot signed into its tag. A
        # main or branch push defers, as it did before this change: a release
        # bump PR open on main would otherwise turn every main push red.
        for ref, event, live, deferred_expected in (
            ("refs/heads/main", "push", False, True),
            ("refs/heads/feature/x", "push", False, True),
            ("refs/pull/7/merge", "pull_request", False, True),
            ("refs/heads/gh-readonly-queue/main/pr-7-abc", "merge_group", False, True),
            ("refs/tags/authority/x", "push", False, True),
            ("refs/tags/publish-rehearsal/1-1", "push", False, True),
            ("refs/tags/v0.1.11", "push", False, False),
            ("refs/tags/dry-run/v0.1.11/1-1", "push", True, False),
        ):
            with self.subTest(ref=ref):
                audit, deferred = self.scope(ref, event)
                self.assertEqual(audit, "true" if live else "false")
                self.assertEqual(deferred, deferred_expected)
        with self.subTest(ref="pre-tag replay of refs/tags/v0.1.11"):
            self.assertEqual(self.scope("refs/tags/v0.1.11", replay=True), ("true", False))

    def test_only_a_dry_run_tag_names_itself_to_the_verifier(self) -> None:
        text = self.WORKFLOW.read_text(encoding="utf-8")
        branch = text[text.index('if [[ "$GITHUB_REF_NAME" =~ ^dry-run/'):]
        branch = branch[:branch.index("            fi\n")]
        self.assertEqual(text.count("--dry-run-tag"), 1)
        self.assertIn('release_readiness+=(--release-tag "${BASH_REMATCH[1]}" --dry-run-tag "$GITHUB_REF_NAME")',
                      branch.split("elif")[0])

    def test_the_snapshot_collection_is_gated_on_the_same_scope(self) -> None:
        text = self.WORKFLOW.read_text(encoding="utf-8")
        gate = 'if [[ -n "$PULP_ACCEPTANCE_SHA" && "$live_open_pr_audit" == true ]]; then'
        self.assertIn(gate, text)
        live = text[text.index(gate):]
        live = live[:live.index("\n          else\n            judge_authority_expansion\n          fi\n")]
        # Tag runs collect the release-bump evidence and hand it to the
        # verifier, so the bump rule is actually consulted.
        self.assertIn("collect_release_evidence.py release-bump-evidence", live)
        self.assertIn('--release-bump-evidence-json "$RUNNER_TEMP/release-bump-evidence.json"', live)
        self.assertNotIn('"$GITHUB_EVENT_NAME" != pull_request && "$GITHUB_EVENT_NAME" != merge_group ]]; then\n'
                         '            open_pr_repositories_text', text)

    def job_block(self, text: str, job: str) -> str:
        match = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.M | re.S)
        self.assertIsNotNone(match, job)
        return match.group(1)

    def test_observatory_runs_as_its_own_job_without_needs(self) -> None:
        text = self.WORKFLOW.read_text(encoding="utf-8")
        observatory = self.job_block(text, "observatory-verify")
        authority = self.job_block(text, "provenance-verify")
        # No dependency on another job and no job-level condition: it reports
        # its own status whatever the authority job does.
        self.assertIsNone(re.search(r"^    (?:needs|if):", observatory, re.M))
        for name in ("Resolve the committed Pulp observatory cursor",
                     "Check out exact observed Pulp cursor",
                     "Verify two-way observatory health and negative controls"):
            self.assertIn(f"- name: {name}\n", observatory)
            self.assertNotIn(f"- name: {name}\n", authority)
        self.assertNotIn("steps.authority-record", observatory)

    def test_required_provenance_verify_still_gates_on_the_observatory(self) -> None:
        # `observatory-verify` is not a required context. The required
        # `provenance-verify` (decisions 0012 and 0013, trust-policy) must
        # still fail when the observatory fails, so the split does not drop
        # the observatory from the merge, queue, main-push and release gate.
        text = self.WORKFLOW.read_text(encoding="utf-8")
        authority = self.job_block(text, "provenance-verify")
        self.assertIsNotNone(re.search(r"^    needs: \[?observatory-verify\]?\n", authority, re.M))
        # It must run (and so report) even when the observatory failed;
        # a skipped required check would count as passing.
        self.assertIn("    if: ${{ !cancelled() }}\n", authority)
        gate = "- name: Require the observatory job to have passed\n"
        self.assertIn(gate, authority)
        step = authority[authority.index(gate):]
        step = step[:step.index("\n      - name:")] if "\n      - name:" in step else step
        self.assertIn("needs.observatory-verify.result", step)
        self.assertIn("success", step)

if __name__ == "__main__":
    unittest.main()
