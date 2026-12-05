#!/usr/bin/env python3
"""Validate and plan coalesced Pulp observatory receiver deliveries."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Any


SHA_RE = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")
EVENT_PATH_RE = re.compile(
    r"\.github/vellum-change-events/[A-Za-z0-9][A-Za-z0-9._-]{1,160}\.json"
)
EVENT_PREFIX = ".github/vellum-change-events/"

# A push to main opens a coalescing evidence PR only when the tail changes a
# release path or an untagged version waits, or the oldest uncovered landing is
# this old. Pending observations are deliberately not a trigger: a coalesce adds
# events and clears none, and a pending one waits for a disposition, which the
# deadline tracking issue asks for. A dispatched replay always coalesces. The
# bound matches receiver-policy.json's cursor_lag_sla_minutes.
COALESCE_MAX_LAG_MINUTES = 360


class ReceiverError(RuntimeError):
    pass


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=False, capture_output=True, text=True
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ReceiverError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def require_sha(value: object, field: str) -> str:
    if not isinstance(value, str) or SHA_RE.fullmatch(value) is None:
        raise ReceiverError(f"{field} must be a full lowercase commit SHA")
    return value


def require_commit(repo: Path, value: str, field: str) -> str:
    require_sha(value, field)
    try:
        resolved = git(repo, "rev-parse", "--verify", f"{value}^{{commit}}")
    except ReceiverError as error:
        raise ReceiverError(f"{field} is not available: {value}") from error
    if resolved != value:
        raise ReceiverError(f"{field} did not resolve exactly: {value}")
    return value


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode not in {0, 1}:
        raise ReceiverError(result.stderr.strip() or "git merge-base failed")
    return result.returncode == 0


def canonical_sha256(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def canonical_line_sha256(value: object) -> str:
    data = (
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    return hashlib.sha256(data).hexdigest()


def json_at(repo: Path, commit: str, path: str) -> dict[str, Any]:
    try:
        value = json.loads(git(repo, "show", f"{commit}:{path}"))
    except json.JSONDecodeError as error:
        raise ReceiverError(f"durable event is not JSON: {commit}:{path}") from error
    if not isinstance(value, dict):
        raise ReceiverError(f"durable event must be an object: {commit}:{path}")
    return value


def validate_event_path(value: object) -> str:
    if not isinstance(value, str) or EVENT_PATH_RE.fullmatch(value) is None:
        raise ReceiverError("event path is not direct and safe")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise ReceiverError("event path is not direct and safe")
    return value


def validate_payload(
    payload: object, *, pulp_repo: Path, source_commit: str
) -> list[str]:
    if not isinstance(payload, dict):
        raise ReceiverError("repository dispatch payload must be an object")
    required = {
        "schema_version",
        "source_repository",
        "source_base",
        "source_commit",
        "source_head",
        "direction",
        "affected_slices",
        "transferred_slices",
        "event_refs",
        "ownership_projection_sha256",
    }
    if set(payload) != required:
        raise ReceiverError(
            "dispatch payload fields differ: "
            f"missing={sorted(required - set(payload))} "
            f"unknown={sorted(set(payload) - required)}"
        )
    if payload["schema_version"] != 1:
        raise ReceiverError("dispatch payload schema_version must be 1")
    if payload["source_repository"] != "Generous-Corp/pulp":
        raise ReceiverError("dispatch source repository differs")
    if payload["direction"] != "pulp-to-framework":
        raise ReceiverError("dispatch direction differs")
    if require_sha(payload["source_commit"], "payload source_commit") != source_commit:
        raise ReceiverError("payload source_commit differs from supplied lower bound")
    source_base = require_commit(
        pulp_repo,
        require_sha(payload["source_base"], "payload source_base"),
        "payload source_base",
    )
    if not is_ancestor(pulp_repo, source_base, source_commit):
        raise ReceiverError("payload source_base is not an ancestor of source_commit")
    if require_sha(payload["source_head"], "payload source_head") != source_commit:
        raise ReceiverError("payload source_head differs from source_commit")
    for field in ("affected_slices", "transferred_slices"):
        value = payload[field]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ReceiverError(f"payload {field} must be a string array")
    projection_hash = payload["ownership_projection_sha256"]
    if not isinstance(projection_hash, str) or re.fullmatch(
        r"[0-9a-f]{64}", payload["ownership_projection_sha256"]
    ) is None:
        raise ReceiverError("ownership projection hash is invalid")
    projection = json_at(
        pulp_repo, source_commit, ".github/vellum-ownership.json"
    )
    if canonical_line_sha256(projection) != projection_hash:
        raise ReceiverError("ownership projection hash differs")
    refs = payload["event_refs"]
    if not isinstance(refs, list) or not refs:
        raise ReceiverError("dispatch must contain durable event coverage")
    paths: list[str] = []
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
            raise ReceiverError("event ref fields differ")
        path = validate_event_path(ref["path"])
        expected = ref["sha256"]
        if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
            raise ReceiverError(f"event hash is invalid: {path}")
        event = json_at(pulp_repo, source_commit, path)
        if canonical_sha256(event) != expected:
            raise ReceiverError(f"durable event hash differs: {path}")
        if event.get("kind") not in {"change", "authority-transition"}:
            raise ReceiverError(f"durable event kind is invalid: {path}")
        paths.append(path)
    if len(paths) != len(set(paths)):
        raise ReceiverError("dispatch contains duplicate event paths")
    delta = git(
        pulp_repo,
        "diff",
        "--name-status",
        "--no-renames",
        source_base,
        source_commit,
        "--",
        EVENT_PREFIX,
    )
    added: list[str] = []
    for line in delta.splitlines():
        fields = line.split("\t")
        if len(fields) != 2 or fields[0] != "A":
            raise ReceiverError("delivered durable events are not append-only")
        added.append(validate_event_path(fields[1]))
    if set(added) != set(paths):
        raise ReceiverError("event refs do not exactly cover the delivered range")
    return paths


def durable_event_range(repo: Path, cursor: str, main: str) -> tuple[str, str]:
    if not is_ancestor(repo, cursor, main):
        raise ReceiverError("fresh Pulp main is not a descendant of the committed cursor")
    commits = git(
        repo, "rev-list", "--reverse", "--topo-order", f"{cursor}..{main}"
    ).splitlines()
    paths: set[str] = set()
    event_commits: set[str] = set()
    for commit in commits:
        parents = git(repo, "rev-list", "--parents", "-n", "1", commit).split()[1:]
        for parent in parents:
            delta = git(
                repo,
                "diff",
                "--name-status",
                "--no-renames",
                parent,
                commit,
                "--",
                EVENT_PREFIX,
            )
            for line in delta.splitlines():
                if not line:
                    continue
                fields = line.split("\t")
                if len(fields) != 2 or fields[0] != "A":
                    raise ReceiverError(
                        "durable Pulp events must be append-only on every history edge"
                    )
                paths.add(validate_event_path(fields[1]))
                event_commits.add(commit)
    for path in paths:
        event = json_at(repo, main, path)
        if event.get("kind") not in {"change", "authority-transition"}:
            raise ReceiverError(f"durable event kind is invalid: {path}")
    if not paths:
        return cursor, cursor
    oldest = min(
        event_commits,
        key=lambda commit: int(git(repo, "show", "-s", "--format=%ct", commit)),
    )
    return main, oldest


def latest_durable_event_head(repo: Path, cursor: str, main: str) -> str:
    target, _ = durable_event_range(repo, cursor, main)
    return target


def load_cursor(root: Path) -> str:
    path = root / "provenance/pulp-observatory/cursor.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return require_sha(value["pulp"]["last_scanned_commit"], "committed cursor")
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ReceiverError(f"cannot read committed Pulp cursor: {error}") from error


def load_vellum_cursor(root: Path) -> str:
    path = root / "provenance/pulp-observatory/cursor.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return require_sha(value["vellum"]["last_scanned_commit"], "committed Vellum cursor")
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ReceiverError(f"cannot read committed Vellum cursor: {error}") from error


def vellum_needs_reconcile(root: Path, vellum_repo: Path, vellum_main: str) -> bool:
    """True when Vellum main has moved past its cursor by ordinary commits.

    Pull requests land their own observation events and leave the cursor to
    this receiver, so after a merge main is ahead of the cursor. A tail that is
    evidence only (the receiver's own evidence PR landing, or a tree-identical
    merge of one) needs no reconcile; anything else does.
    """
    cursor = require_commit(vellum_repo, load_vellum_cursor(root), "committed Vellum cursor")
    main = require_commit(vellum_repo, vellum_main, "fresh Vellum main")
    if cursor == main:
        return False
    if not is_ancestor(vellum_repo, cursor, main):
        raise ReceiverError("fresh Vellum main is not a descendant of the committed Vellum cursor")
    sys.path.append(str(Path(__file__).resolve().parent))
    import observatory  # noqa: E402  (same directory; the tail rule lives there)

    try:
        observatory.verify_vellum_observatory_tail(vellum_repo, cursor, main)
    except observatory.ObservatoryError:
        return True
    return False


def vellum_lag_started_at(vellum_repo: Path, cursor: str, vellum_main: str) -> str | None:
    """Committer time of the oldest first-parent landing after the cursor.

    The lag clock must start at the first landing the cursor does not cover,
    not at main's tip: under steady traffic the tip is always fresh, so a
    tip-based clock never breaches the SLA however stale the cursor is.
    Queue and steward merge commits carry GitHub's own committer time.

    Landings the cursor already covers do not start the clock. The receiver
    never moves the cursor past its own evidence merge, so after a quiet
    period the oldest first-parent landing is that evidence merge; counting
    from it would report a breach the moment the next real change lands.
    """
    if cursor == vellum_main:
        return None
    sys.path.append(str(Path(__file__).resolve().parent))
    import observatory  # noqa: E402  (same directory; the tail rule lives there)

    previous = cursor
    for commit in git(
        vellum_repo, "rev-list", "--first-parent", "--reverse", f"{cursor}..{vellum_main}"
    ).splitlines():
        try:
            observatory.verify_vellum_observatory_tail(vellum_repo, previous, commit)
        except observatory.ObservatoryError:
            return git(vellum_repo, "show", "-s", "--format=%cI", commit)
        previous = commit
    return None


def pending_on_main(root: Path) -> int:
    """Pending observations in the committed events, including those newer than the report."""
    sys.path.append(str(Path(__file__).resolve().parent))
    import observatory  # noqa: E402

    return observatory.pending_event_count(root, None, observatory.load_events(root), "all")


def release_changes(vellum_repo: Path, cursor: str, main: str) -> list[str]:
    """Why a release needs the cursor to move: a release-path file changed, or a version waits.

    release-tag.yml starts a dry run only when a reconcile covers a
    release-path file, and tags only a reconcile commit whose cursor covers an
    untagged version bump. A bump that landed behind other changes is tagged by
    a later reconcile, so the version check reads main, not just the tail.
    """
    scripts = str(Path(__file__).resolve().parents[2] / "scripts")
    sys.path.append(scripts)
    import release_dry_run  # noqa: E402
    import release_request  # noqa: E402

    changed = set(git(vellum_repo, "diff", "--name-only", "--no-renames", cursor, main).split())
    found = sorted(changed & set(release_dry_run.RELEASE_PATHS))
    try:
        cmakelists = git(vellum_repo, "show", f"{main}:{release_request.CMAKELISTS}")
    except ReceiverError:
        return found  # no project file to carry a version
    try:
        tag = f"v{release_request.project_version(cmakelists)}"
        retired_tags = json.loads(git(vellum_repo, "show", f"{main}:{release_request.RETIRED_TAGS}"))
        existing = git(vellum_repo, "tag", "--list", "v*").split()
        newest = release_request.newest_known(retired_tags, existing)
        waiting = (
            tag not in existing
            and tag not in release_request.retired(retired_tags)
            and (newest is None or release_request.version_key(tag) > newest)
        )
    except (release_request.ReleaseRequestError, ReceiverError, ValueError):
        return found + ["project version unreadable"]  # doubt coalesces
    if waiting:
        found.append(f"{tag} is untagged")
    return found


def coalesce_decision(
    *, release: list[str], lag_minutes: float, max_lag_minutes: int = COALESCE_MAX_LAG_MINUTES,
) -> tuple[bool, str]:
    """Whether a push to main that left the Vellum cursor behind opens a coalescing PR."""
    if release:
        return True, "release change past the cursor: " + ", ".join(release)
    if lag_minutes >= max_lag_minutes:
        return True, f"cursor lag {lag_minutes:.0f} min reached the bound {max_lag_minutes} min"
    return False, (
        f"deferred: no release change and cursor lag {lag_minutes:.0f} min is under {max_lag_minutes} min"
    )


def missing_observations(root: Path, vellum_repo: Path, vellum_main: str) -> list[str]:
    """Mapped Vellum landings after the cursor whose required observation is absent.

    Deferral is safe only for landings whose events are already committed;
    anything else needs the reconcile that writes them. A repository without
    an observatory mapping has nothing to check. Doubt counts as a gap.
    """
    sys.path.append(str(Path(__file__).resolve().parent))
    import observatory  # noqa: E402

    if not (root / observatory.MAP_PATH).is_file():
        return []
    try:
        _, mapping, cursor, _ = observatory.validate_lock_map_cursor(root)
        gaps = observatory.coverage_gaps(
            root=root, mapping=mapping, cursor=cursor, events=observatory.load_events(root),
            pulp_repo=None, vellum_repo=vellum_repo, vellum_target=vellum_main,
            vellum_tail_policy="coverage",
            # Only the tail past the cursor: the reconciled range is verified by
            # provenance-verify, and replaying it here would walk all of history.
            incremental_from={"vellum": str(cursor["vellum"]["last_scanned_commit"])},
        )
    except Exception as error:  # noqa: BLE001  (an unreadable ledger must not defer)
        return [f"unreadable observatory state: {error}"]
    return [gap["commit"] for gap in gaps if gap["source"] == "vellum"]


def vellum_coalesce_decision(
    root: Path, vellum_repo: Path, vellum_main: str, *, now: datetime | None = None
) -> tuple[bool, str]:
    """The coalesce decision for a lagging Vellum cursor."""
    cursor = load_vellum_cursor(root)
    missing = missing_observations(root, vellum_repo, vellum_main)
    if missing and missing[0].startswith("unreadable"):
        return True, missing[0]
    if missing:
        shown = ", ".join(commit[:9] for commit in missing[:5])
        return True, f"{len(missing)} landing(s) lack their required observation: {shown}"
    started = vellum_lag_started_at(vellum_repo, cursor, vellum_main)
    clock = now or datetime.now(timezone.utc)
    lag = 0.0
    if started is not None:
        lag = (clock - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds() / 60
    return coalesce_decision(
        release=release_changes(vellum_repo, cursor, vellum_main), lag_minutes=lag
    )


def plan(
    *, root: Path, pulp_repo: Path, pulp_main: str, lower_bound: str,
    payload: object | None, vellum_repo: Path | None = None, vellum_main: str | None = None,
    on_demand: bool = False, now: datetime | None = None,
) -> dict[str, object]:
    cursor = require_commit(pulp_repo, load_cursor(root), "committed cursor")
    main = require_commit(pulp_repo, pulp_main, "fresh Pulp main")
    lower = require_commit(pulp_repo, lower_bound, "supplied lower bound")
    if payload is None and not is_ancestor(pulp_repo, cursor, lower):
        raise ReceiverError("trusted replay target must descend from the cursor")
    if payload is not None and not (
        is_ancestor(pulp_repo, cursor, lower)
        or is_ancestor(pulp_repo, lower, cursor)
    ):
        raise ReceiverError("dispatch lower bound is divergent from the cursor")
    if not is_ancestor(pulp_repo, lower, main):
        raise ReceiverError(
            "supplied lower bound is not landed on fresh Pulp main "
            f"(the observation boundary is {main}, frozen by Decision 0011; "
            "a commit newer than the boundary is rejected by design, so "
            "replay with the boundary commit itself)"
        )
    if payload is not None:
        validate_payload(payload, pulp_repo=pulp_repo, source_commit=lower)
    latest, oldest_event = durable_event_range(pulp_repo, cursor, main)
    if not is_ancestor(pulp_repo, lower, latest):
        raise ReceiverError("fresh durable event head does not cover the supplied lower bound")
    covered_lower = is_ancestor(pulp_repo, lower, cursor)
    covered_latest = is_ancestor(pulp_repo, latest, cursor)
    vellum_lagging = False
    if vellum_repo is not None and vellum_main is not None:
        vellum_lagging = vellum_needs_reconcile(root, vellum_repo, vellum_main)
    status = "noop" if covered_lower and covered_latest and not vellum_lagging else "reconcile"
    extra: dict[str, object] = {}
    # Only a push that Pulp coverage does not need is deferrable: a dispatch,
    # a replay and any Pulp-side gap still reconcile at once.
    if on_demand and status == "reconcile" and covered_lower and covered_latest:
        assert vellum_repo is not None and vellum_main is not None
        coalesce, reason = vellum_coalesce_decision(root, vellum_repo, vellum_main, now=now)
        extra = {"coalesce_reason": reason}
        if not coalesce:
            status = "deferred"
    return {
        "schema_version": 1,
        "status": status,
        "committed_cursor": cursor,
        "supplied_lower_bound": lower,
        "pulp_main": main,
        "latest_durable_event_head": latest,
        "oldest_uncovered_durable_event_commit": oldest_event,
        "reconcile_target": latest,
        "vellum_cursor_lagging": vellum_lagging,
        **extra,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--pulp-repo", type=Path, required=True)
    parser.add_argument("--pulp-main", required=True)
    parser.add_argument("--lower-bound", required=True)
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--vellum-repo", type=Path)
    parser.add_argument("--vellum-main")
    parser.add_argument(
        "--on-demand", action="store_true",
        help="defer a push-triggered coalesce unless a release change or the lag bound calls for it",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if (args.vellum_repo is None) != (args.vellum_main is None):
        parser.error("--vellum-repo and --vellum-main are required together")
    if args.on_demand and args.vellum_repo is None:
        parser.error("--on-demand needs --vellum-repo and --vellum-main")
    try:
        payload = None
        if args.payload:
            payload = json.loads(args.payload.read_text(encoding="utf-8"))
        result = plan(
            root=args.root.resolve(),
            pulp_repo=args.pulp_repo.resolve(),
            pulp_main=args.pulp_main,
            lower_bound=args.lower_bound,
            payload=payload,
            vellum_repo=args.vellum_repo.resolve() if args.vellum_repo else None,
            vellum_main=args.vellum_main,
            on_demand=args.on_demand,
        )
        rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        print(rendered, end="")
        return 0
    except (ReceiverError, OSError, json.JSONDecodeError) as error:
        print(f"receiver: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
