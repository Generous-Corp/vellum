#!/usr/bin/env python3
"""Run a release tag's content checks before the tag exists.

A pushed release tag is frozen, so any check that runs only on the tag and
depends on the tagged commit's content must refuse the tag before it is made:
v0.1.8 and v0.1.9 were tagged and frozen, and then their own provenance runs
failed on content no re-run could change. release-tag.yml's secret-free
select-release-commit job runs this before it releases a selection; the
signing job never starts when it fails.

The checks are the tag pipeline's own steps, read from the workflow files at
the commit being tagged and run with the environment a push of the tag gives
them (GITHUB_REF=refs/tags/<tag>, GITHUB_SHA=<commit>):

  gpu-macos.yml    the release identity: the tag names CMakeLists.txt's version;
  provenance.yml   the signed-tag promotion evidence, the authority protocol
                   and release readiness (including the live open-pull-request
                   audit), the authority phase and documentation, and the
                   reconciled observatory check at the commit's time;
  sdk-release.yml  the release source's view-audio pin and archive, the release
                   platforms, and the renderer's release eligibility at the
                   release source for those platforms.

Steps that only verify the tag's signature or bind its object id are left
to the signing job, which verifies the signed tag before pushing it. Steps
that read the artifacts or jobs of the tag's own GPU run (the renderer leg
bindings, for one) are left to that run, which does not exist yet; for those the
selector's replay ends by requiring a green release dry run of the same source
(release_dry_run.require_green). The promotion
evidence step reads the tag message, so a local tag carrying the attestation
release_request.py builds is signed with a throwaway key in this checkout and
deleted afterwards; it is never pushed.

The workflows are read with a small reader for their indented block mappings
and step sequences. A named step can start with any field; its `run` must be
a `|` block or a plain one-line command, with optional `id`, `shell`, `if` and
a flat `env` map. Step names must be single-line scalars. Flow mappings and
scalar continuations are refused. An expression it cannot resolve, a step it
cannot find or a `run` format it cannot read refuses rather than guesses.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "Generous-Corp/vellum"
ZERO = "0" * 40
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
SHA = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")


class PretagError(RuntimeError):
    pass


@dataclass(frozen=True)
class Check:
    workflow: str
    job: str
    step: str
    # Run only when this earlier output has this value (the step's own `if:`).
    when: tuple[str, str] | None = None
    # An `if:` that no tag run can make false, so the replay always runs the step.
    tag_always: str | None = None

    @property
    def condition(self) -> str | None:
        """The step's own `if:` the workflow must carry; None means it must have none."""
        return f"{self.when[0]} == '{self.when[1]}'" if self.when else self.tag_always


# In order. Each later check may use the outputs of earlier ones.
CHECKS = (
    # Only the pull-request routing step sets this output, so it is empty on a tag.
    Check("gpu-macos.yml", "gpu-macos-arm64", "Derive the release identity from CMakeLists.txt",
          tag_always="steps.pr-mac.outputs.skip != 'true'"),
    Check("provenance.yml", "provenance-verify", "Resolve exact-boundary and signed-tag promotion evidence"),
    Check("provenance.yml", "provenance-verify", "Test authority protocol and negative controls"),
    Check("provenance.yml", "provenance-verify", "Resolve the exact authority lifecycle phase"),
    Check("provenance.yml", "provenance-verify", "Test active documentation links",
          when=("steps.authority-phase.outputs.phase", "active")),
    Check("provenance.yml", "provenance-verify", "Verify active repository documentation",
          when=("steps.authority-phase.outputs.phase", "active")),
    Check("provenance.yml", "observatory-verify", "Resolve the committed Pulp observatory cursor"),
    Check("provenance.yml", "observatory-verify", "Verify two-way observatory health and negative controls"),
    Check("sdk-release.yml", "validate-sdk-artifacts", "Materialize the release source's view-audio pin"),
    Check("sdk-release.yml", "validate-sdk-artifacts", "Fetch and verify the pinned Pulp view-audio archive"),
    Check("sdk-release.yml", "release-platforms", "Select release platforms"),
    Check("sdk-release.yml", "finalize-sdk-release", "Require renderer release eligibility at the release source"),
)

# Job-level env that a job takes from an earlier job's outputs, as (variable, the
# replayed step output behind it). An output the replay did not produce refuses.
JOB_ENV = {
    ("sdk-release.yml", "finalize-sdk-release"): (
        ("RELEASE_MATRIX", "steps.platforms.outputs.matrix"),
        ("LEGACY_ONLY", "steps.platforms.outputs.legacy-only"),
    ),
}


@dataclass
class Step:
    name: str
    run: str
    position: int
    id: str | None = None
    shell: str | None = None
    condition: str | None = None
    env: dict[str, str] = field(default_factory=dict)


def _scalar(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    quote = text[0]
    if quote in "'\"":
        index = 1
        while index < len(text):
            if quote == '"' and text[index] == "\\":
                if index + 1 < len(text) and text[index + 1] not in '"\\':
                    raise PretagError(f"unsupported escape in quoted scalar: {text}")
                index += 2
                continue
            if text[index] == quote:
                if quote == "'" and index + 1 < len(text) and text[index + 1] == quote:
                    index += 2
                    continue
                suffix = text[index + 1:].strip()
                if suffix and not suffix.startswith("#"):
                    raise PretagError(f"malformed quoted scalar: {text}")
                value = text[1:index]
                if quote == "'":
                    return value.replace("''", "'")
                return re.sub(r'\\(["\\])', r"\1", value)
            index += 1
        raise PretagError(f"unterminated quoted scalar: {text}")
    return re.split(r"\s+#", text, maxsplit=1)[0].rstrip()


def _mapping(line: str, indent: int) -> tuple[str, str] | None:
    """Return a mapping key and value for a line at exactly ``indent`` spaces."""
    if len(line) - len(line.lstrip(" ")) != indent:
        return None
    text = line[indent:]
    if not text or text.startswith("#") or text.startswith("-"):
        return None
    quote: str | None = None
    escaped = False
    for index, character in enumerate(text):
        if quote:
            if quote == '"' and escaped:
                escaped = False
            elif quote == '"' and character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in "'\"":
            quote = character
        elif character == ":":
            return _scalar(text[:index]), text[index + 1:]
    return None


def _inline_value(value: str, following: list[str], where: str) -> str:
    """Refuse scalar syntax whose complete value this reader cannot decode."""
    if value.strip().startswith(("|", ">", "&", "*", "!", "{", "[")):
        raise PretagError(f"{where}: unsupported scalar representation")
    if any(line.strip() and not line.lstrip().startswith("#") for line in following):
        raise PretagError(f"{where}: unsupported scalar continuation")
    return _scalar(value)


def read_step(workflow: str, job: str, name: str) -> Step:
    """The step called `name` in `job`, from a workflow's text."""
    lines = workflow.splitlines()
    try:
        jobs = next(index for index, line in enumerate(lines)
                    if (_mapping(line, 0) or ("", ""))[0] == "jobs")
        jobs_end = next((index for index in range(jobs + 1, len(lines))
                         if _mapping(lines[index], 0) is not None), len(lines))
        start = next(index for index in range(jobs + 1, jobs_end)
                     if (_mapping(lines[index], 2) or ("", ""))[0] == job)
    except StopIteration as error:
        raise PretagError(f"job {job} not found") from error
    end = next((index for index in range(start + 1, jobs_end)
                if _mapping(lines[index], 2) is not None), jobs_end)
    body = lines[start:end]
    if any((_mapping(line, 0) or ("", ""))[0] == "defaults" for line in lines) or any(
            (_mapping(line, 4) or ("", ""))[0] == "defaults" for line in body):
        raise PretagError(f"{job}: workflow or job `defaults` cannot be replayed")
    steps = next((index for index, line in enumerate(body)
                  if _mapping(line, 4) and _mapping(line, 4)[0] == "steps"), None)
    if steps is None:
        raise PretagError(f"{job} has no steps")
    steps_end = next((index for index in range(steps + 1, len(body))
                      if _mapping(body[index], 4) is not None), len(body))
    body = body[:steps_end]
    heads = [index for index in range(steps + 1, len(body))
             if re.match(r"      -(?:[ \t]|$)", body[index])]
    matches = []
    for position, head in enumerate(heads):
        after_dash = body[head][7:]
        first = after_dash.lstrip()
        if first and not first.startswith("#") and after_dash != " " + first:
            raise PretagError(f"{job}: unsupported step mapping indentation")
        stop = heads[position + 1] if position + 1 < len(heads) else len(body)
        block = (["        " + first] if first else []) + body[head + 1:stop]
        fields = []
        for index, line in enumerate(block):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if fields and line.startswith("         "):
                continue
            mapping = _mapping(line, 8)
            if mapping is None or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", mapping[0]):
                raise PretagError(f"{job}: unsupported step mapping: {line.strip()}")
            if any(key == mapping[0] for _, key, _ in fields):
                raise PretagError(f"{job}: duplicate step field {mapping[0]!r}")
            fields.append((index, *mapping))
        step_name = None
        for field_position, (index, key, value) in enumerate(fields):
            if key == "name":
                next_index = fields[field_position + 1][0] if field_position + 1 < len(fields) else len(block)
                step_name = _inline_value(value, block[index + 1:next_index], f"{job} step name")
        if step_name == name:
            matches.append((position, head))
    if len(matches) > 1:
        raise PretagError(f"{job} has ambiguous step {name!r}")
    for position, head in matches:
        block = body[head:heads[position + 1] if position + 1 < len(heads) else len(body)]
        first = block[0][7:].lstrip()
        block = (["        " + first] if first else []) + block[1:]
        step = Step(name=name, run="", position=position)
        index = 0
        found_run = False
        while index < len(block):
            line = block[index]
            mapping = _mapping(line, 8)
            if mapping is None:
                if line.strip() and not line.lstrip().startswith("#"):
                    raise PretagError(f"{name}: unsupported scalar continuation: {line.strip()}")
                index += 1
                continue
            key, value = mapping
            if key == "run":
                if re.fullmatch(r" [A-Za-z0-9_][A-Za-z0-9_./ =-]*", value.rstrip()):
                    # A one-line plain scalar such as `run: python3 tools/x.py`.
                    step.run = value.strip()
                    found_run = True
                    index += 1
                    continue
                if value.strip() != "|":
                    raise PretagError(f"{name}: `run` is neither a `|` block nor a plain one-line command")
                index += 1
                # YAML takes the block's indentation from its first non-blank line.
                first_line = next((line for line in block[index:] if line.strip()), "")
                indent = len(first_line) - len(first_line.lstrip(" "))
                if indent <= 8:
                    raise PretagError(f"{name}: `run` block is not indented under its key")
                if first_line[:indent].strip() or first_line.lstrip(" ").startswith("\t"):
                    raise PretagError(f"{name}: unsupported `run` block indentation")
                text = []
                while index < len(block) and (not block[index].strip() or block[index].startswith(" " * indent)):
                    text.append(block[index][indent:])
                    index += 1
                step.run = "\n".join(text).rstrip("\n") + "\n"
                found_run = True
                continue
            if key == "env":
                if value.strip() and not value.strip().startswith("#"):
                    raise PretagError(f"{name}: inline `env` value cannot be replayed")
                index += 1
                while index < len(block) and block[index].startswith("          "):
                    pair = re.match(r"          ([A-Za-z_][A-Za-z0-9_]*):(.*)$", block[index])
                    if pair is None:
                        if block[index].strip().startswith("#"):
                            index += 1
                            continue
                        raise PretagError(f"{name}: unreadable env line: {block[index].strip()}")
                    step.env[pair.group(1)] = _inline_value(
                        pair.group(2), [], f"{name} env {pair.group(1)}")
                    index += 1
                continue
            if key == "id":
                step.id = _inline_value(value, [], f"{name} id")
            elif key == "shell":
                step.shell = _inline_value(value, [], f"{name} shell")
                if step.shell != "bash":
                    raise PretagError(f"{name}: shell {step.shell!r} cannot be replayed (only `bash`)")
            elif key == "working-directory":
                raise PretagError(f"{name}: `working-directory` cannot be replayed from the checkout root")
            elif key == "if":
                step.condition = _inline_value(value, [], f"{name} if")
            index += 1
        if not found_run:
            raise PretagError(f"{name}: has no `run` block")
        return step
    raise PretagError(f"{job} has no step {name!r}")


def validate_replay(workflows: dict[str, str]) -> None:
    """Refuse drift in the order and guards of explicitly phase-gated checks."""
    positions: dict[tuple[str, str], int] = {}
    for check in CHECKS:
        workflow = workflows[check.workflow]
        step = read_step(workflow, check.job, check.step)
        key = (check.workflow, check.job)
        if step.position <= positions.get(key, -1):
            raise PretagError(f"{check.step}: workflow and replay order differ")
        positions[key] = step.position
        # Every replayed step, gated or not: a condition the replay does not know
        # about would let the tag run skip a step the replay reported as passed.
        if step.condition != check.condition:
            raise PretagError(f"{check.step}: workflow and replay condition differ")


def resolve(text: str, expressions: dict[str, str], where: str) -> str:
    def one(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        if key not in expressions:
            raise PretagError(f"{where}: cannot resolve ${{{{ {key} }}}}")
        return expressions[key]
    return re.sub(r"\$\{\{(.*?)\}\}", one, text)


def use_check_runs_commit(script: str, commit: str | None) -> str:
    """`script` reading the check runs of `commit` instead of the tagged commit, when one is given."""
    if commit is None:
        return script
    if not SHA.fullmatch(commit):
        raise PretagError("--check-runs-commit must be a full SHA")
    return script.replace("commits/$GITHUB_SHA/check-runs", f"commits/{commit}/check-runs")


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Runner:
    def __init__(self, root: Path, tag: str, commit: str, temp: Path, check_runs_commit: str | None = None,
                 snapshot_output: Path | None = None, bump_evidence_output: Path | None = None) -> None:
        if not TAG.fullmatch(tag) or not SHA.fullmatch(commit):
            raise PretagError("the tag must be vMAJOR.MINOR.PATCH and the commit a full SHA")
        self.root, self.tag, self.commit, self.temp = root, tag, commit, temp
        # A commit that exists only locally has no check runs on GitHub; a caller that
        # rehearses one reads the runs of a real commit instead (release_canary.py).
        self.check_runs_commit = check_runs_commit
        self.snapshot_output = snapshot_output
        self.bump_evidence_output = bump_evidence_output
        self.outputs: dict[str, str] = {}
        token = os.environ.get("GH_TOKEN", "")
        self.expressions = {
            "github.ref": f"refs/tags/{tag}", "github.ref_name": tag, "github.sha": commit,
            "github.repository": REPOSITORY, "github.event_name": "push", "github.token": token,
            "runner.temp": str(temp), "github.workspace": str(root),
            # sdk-release.yml runs on the tag's GPU run, whose head is the tagged commit.
            "github.event.workflow_run.head_sha": commit,
            # provenance.yml resolves this only on refs/tags/authority/*.
            "steps.observatory-authority-start.outputs.authority-start": "",
        }
        self.environment = {
            **os.environ, "GITHUB_REF": f"refs/tags/{tag}", "GITHUB_REF_NAME": tag, "GITHUB_REF_TYPE": "tag",
            "GITHUB_SHA": commit, "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_EVENT_NAME": "push",
            "GITHUB_WORKSPACE": str(root), "RUNNER_TEMP": str(temp),
            "VELLUM_PRETAG_REPLAY": "1",
            # Job-level env of the jobs these steps belong to, as a tag push sets it.
            "VELLUM_TARGET_SHA": commit, "VELLUM_GIT_BASE": ZERO,
            "RELEASE_TAG": tag, "SOURCE_COMMIT": commit,
            # The replay runs on a Mac, so it takes the place of that leg of the SDK checks.
            "RELEASE_PLATFORM": "darwin-arm64",
        }

    def run(self, check: Check, workflow: str) -> bool:
        step = read_step(workflow, check.job, check.step)
        if step.condition != check.condition:
            raise PretagError(f"{check.step}: workflow and replay condition differ")
        if check.when and check.when[0] not in self.expressions:
            raise PretagError(f"{check.step}: phase output is unresolved")
        if check.when and self.expressions[check.when[0]] != check.when[1]:
            print(f"skip  {check.workflow} / {check.step} ({check.when[0]} is not {check.when[1]})", flush=True)
            return True
        script = resolve(step.run, self.expressions, check.step)
        script = use_check_runs_commit(script, self.check_runs_commit)
        job_env = {}
        for name, output_key in JOB_ENV.get((check.workflow, check.job), ()):
            if not self.expressions.get(output_key):
                raise PretagError(f"{check.step}: {name} is unresolved ({output_key})")
            job_env[name] = self.expressions[output_key]
        step_env = {key: resolve(value, self.expressions, check.step) for key, value in step.env.items()}
        env = {**self.environment, **job_env, **step_env}
        output = self.temp / "github-output"
        output.write_text("")
        env.update(GITHUB_OUTPUT=str(output), GITHUB_ENV=str(self.temp / "github-env"),
                   GITHUB_STEP_SUMMARY=str(self.temp / "step-summary.md"))
        script_path = self.temp / "step.sh"
        script_path.write_text(script if script.endswith("\n") else script + "\n")
        # GitHub Actions: an explicit `shell: bash` runs `bash --noprofile --norc -eo pipefail`;
        # an omitted shell on Linux/macOS runs plain `bash -e` (no pipefail). Mirror both exactly.
        flags = ["--noprofile", "--norc", "-eo", "pipefail"] if step.shell == "bash" else ["-e"]
        print(f"run   {check.workflow} / {check.step}", flush=True)
        result = subprocess.run(["bash", *flags, str(script_path)], cwd=self.root, env=env, check=False)
        if result.returncode != 0:
            print(f"FAIL  {check.workflow} / {check.step} (exit {result.returncode})", flush=True)
            return False
        for line in output.read_text().splitlines():
            if "=" in line and step.id:
                key, value = line.split("=", 1)
                self.expressions[f"steps.{step.id}.outputs.{key}"] = value
        print(f"pass  {check.workflow} / {check.step}", flush=True)
        return True

    def sign_local_tag(self) -> None:
        """The promotion evidence step reads the tag message: a local tag, signed with a throwaway key."""
        sys.path.insert(0, str(self.root / "scripts"))
        import release_request  # noqa: PLC0415

        attested_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            data = release_request.attestation(self.root, self.commit, attested_at, self.tag)
        except release_request.ReleaseRequestError as error:
            raise PretagError(f"the promotion attestation would not verify: {error}") from error
        message = self.temp / "promotion-attestation.json"
        message.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        key = self.temp / "throwaway-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pretag", "-f", str(key)], check=True)
        if git("tag", "--list", self.tag, cwd=self.root):
            raise PretagError(f"{self.tag} already exists in this checkout")
        git("-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "-c", "user.name=Vellum pretag",
            "-c", "user.email=pretag@invalid", "tag", "-s", "-F", str(message), self.tag, self.commit, cwd=self.root)

    def main(self) -> int:
        if git("rev-parse", "HEAD", cwd=self.root) != self.commit:
            raise PretagError(f"the checkout is not at {self.commit}")
        # Start the age clock before any live evidence is read. Exporting or
        # downloading the result must never refresh its capture time.
        captured_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        workflows = {name: (self.root / ".github/workflows" / name).read_text(encoding="utf-8")
                     for name in {check.workflow for check in CHECKS}}
        validate_replay(workflows)
        self.sign_local_tag()
        try:
            for check in CHECKS:
                if check.step == "Verify two-way observatory health and negative controls":
                    # provenance.yml checks out this Pulp commit before the step; so must the caller.
                    wanted = self.expressions.get("steps.observatory-cursor.outputs.pulp-sha", "")
                    have = git("rev-parse", "HEAD", cwd=self.root / ".observatory-pulp")
                    if have != wanted:
                        raise PretagError(f".observatory-pulp is at {have}, not the cursor's {wanted}")
                if not self.run(check, workflows[check.workflow]):
                    print(f"{self.tag} would fail {check.workflow} / {check.step} on {self.commit}; "
                          "refusing it before the tag exists", file=sys.stderr)
                    return 1
        finally:
            git("tag", "-d", self.tag, cwd=self.root)
        # The release tag's run judges exactly what this replay judged: the
        # open-PR snapshot and the release-bump content evidence read with it.
        for output, name, what in (
            (self.snapshot_output, "open-pr-snapshot.json", "an open-PR snapshot"),
            (self.bump_evidence_output, "release-bump-evidence.json", "release-bump evidence"),
        ):
            if output is None:
                continue
            recorded = self.temp / name
            if not recorded.is_file():
                raise PretagError(f"the pre-tag authority replay did not record {what}")
            output.parent.mkdir(parents=True, exist_ok=True)
            if name == "open-pr-snapshot.json":
                snapshot = json.loads(recorded.read_text(encoding="utf-8"))
                if not isinstance(snapshot, dict):
                    raise PretagError("the pre-tag open-PR snapshot must be an object")
                snapshot["captured_at"] = captured_at
                output.write_text(json.dumps(snapshot, sort_keys=True) + "\n", encoding="utf-8")
            else:
                output.write_bytes(recorded.read_bytes())
        print(f"every content check the {self.tag} pipeline runs on {self.commit} passes")
        return 0


def require_dry_run(root: Path, tag: str, commit: str) -> None:
    """Refuse the tag unless a release dry run of the same source passed every leg."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import release_dry_run  # noqa: PLC0415

    try:
        green = release_dry_run.require_green(root, commit, tag[1:], int(os.environ.get("GITHUB_RUN_ID", 0)),
                                              int(os.environ.get("GITHUB_RUN_ATTEMPT", 0)))
    except release_dry_run.DryRunError as error:
        raise PretagError(f"{tag} has no green release dry run: {error}") from error
    print(f"{green} passed every release leg on source equivalent to {commit}", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check-runs-commit", help="read this commit's check runs, not the tagged commit's "
                        "(for a rehearsal on a commit that exists only locally)")
    parser.add_argument("--snapshot-output", type=Path,
                        help="copy the pre-tag authority open-PR snapshot to this path")
    parser.add_argument("--release-bump-output", "--bump-evidence-output", dest="bump_evidence_output", type=Path,
                        help="copy the release-bump evidence judged with that snapshot to this path")
    parser.add_argument("--pretag-replay", action="store_true",
                        help="require both audited inputs for the selection-to-signing handoff")
    args = parser.parse_args(argv)
    # Every Runner invocation rehearses a temporary tag, including canary
    # callers without this flag. The selector additionally promises both
    # audited inputs to the signing job; refuse an incomplete handoff here.
    if args.pretag_replay and (args.snapshot_output is None or args.bump_evidence_output is None):
        parser.error("--pretag-replay requires --snapshot-output and --release-bump-output")
    if (args.snapshot_output is not None and args.bump_evidence_output is not None
            and args.snapshot_output.resolve() == args.bump_evidence_output.resolve()):
        parser.error("the snapshot and release-bump output paths must differ")
    try:
        with tempfile.TemporaryDirectory(prefix="pretag-") as temporary:
            result = Runner(args.root.resolve(), args.tag, args.commit, Path(temporary), args.check_runs_commit,
                            args.snapshot_output.resolve() if args.snapshot_output else None,
                            args.bump_evidence_output.resolve() if args.bump_evidence_output else None).main()
        # The dry run's own signing job may replay these checks too; it cannot wait for itself.
        if result == 0 and args.pretag_replay and os.environ.get("GITHUB_JOB") != "sign-dry-run-tag":
            require_dry_run(args.root.resolve(), args.tag, args.commit)
        return result
    except (OSError, subprocess.CalledProcessError, PretagError) as error:
        print(f"pretag checks refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
