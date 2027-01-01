#!/usr/bin/env python3
"""Select SDK release legs from the tagged workflow and its producer attempt."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdk_release_matrix import ANDROID_RELEASE_LEGS, IOS_PLATFORMS, reject_duplicates

WORKFLOW = ".github/workflows/gpu-macos.yml"
LEGACY_BOUNDARY = "ba6155af35c659356d557b55a5def33d598f64b6"
LINUX_JOB = "sdk-linux-arm64-release"
LINUX_ARTIFACT = "vellum-gpu-linux-arm64-evidence"
LINUX_UPLOAD = "Retain the Linux ARM64 SDK release evidence"
LINUX_RUNNER = """${{ fromJSON(vars.VELLUM_LINUX_ARM64_RUNS_ON_JSON || '["ubuntu-24.04-arm"]') }}"""
HOSTED_LABELS = '["ubuntu-24.04-arm"]'


def workflow_jobs(source):
    result = subprocess.run(["ruby", "-ryaml", "-rjson", "-e", """
text = STDIN.read
stream = Psych.parse_stream(text)
abort "expected exactly one YAML document" unless stream.children.length == 1
check = lambda do |node|
  if node.is_a?(Psych::Nodes::Mapping)
    keys = node.children.each_slice(2).map { |key, value| check.call(value); key.value }
    abort "duplicate YAML key" unless keys.uniq == keys
  elsif node.respond_to?(:children) && node.children
    node.children.each { |child| check.call(child) }
  end
end
check.call(stream.children.first.root)
puts JSON.generate(YAML.safe_load(text, aliases: false))
"""], input=source, text=True, capture_output=True, check=True)
    document = json.loads(result.stdout)
    jobs = document.get("jobs") if isinstance(document, dict) else None
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError("tagged GPU workflow has no readable jobs mapping")
    return jobs


def executable_steps(job):
    steps = job.get("steps") if isinstance(job, dict) else None
    if not isinstance(steps, list) or not steps:
        return []
    for step in steps:
        keys = set(step) & {"run", "uses"} if isinstance(step, dict) else set()
        if len(keys) != 1:
            return []
        value = step[next(iter(keys))]
        if not isinstance(value, str) or not value.strip():
            return []
    return steps


def trusted_producer(job, name, runner):
    steps = executable_steps(job)
    if not steps or job.get("runs-on") != runner:
        return False
    named = job.get("name") == name
    if name == "sdk-intel-release":
        env = job.get("env")
        named = named or (
            isinstance(job.get("if"), str) and "startsWith(github.ref," in job["if"]
            and job.get("timeout-minutes") == 60 and isinstance(env, dict)
            and env.get("CMAKE_OSX_ARCHITECTURES") == "x86_64"
        )
        if not any("compare_sdk_archives.py" in step.get("run", "") for step in steps):
            return False
    return named and any(step.get("uses", "").startswith("actions/checkout@") for step in steps) and any(
        step.get("uses") == "./.github/actions/upload-release"
        or step.get("uses", "").startswith("actions/upload-artifact@") for step in steps)


def required_legs(jobs, source_commit):
    selected = [("darwin-arm64", "vellum-gpu-macos-arm64-evidence")]
    if "sdk-intel-release" not in jobs:
        legacy = jobs.get("gpu-macos-arm64")
        steps = executable_steps(legacy)
        runner = legacy.get("runs-on") if steps else None
        if (not isinstance(runner, str) or not re.fullmatch(
                r"macos-(?:latest|[0-9]+)|\$\{\{\s*fromJSON\(.+\)\s*\}\}", runner)
                or legacy.get("name") != "gpu-macos-arm64"
                or not any("uses" in step for step in steps) or not any("run" in step for step in steps)):
            raise ValueError("tagged GPU workflow is neither Intel nor recognized legacy")
        if subprocess.run(["git", "merge-base", "--is-ancestor", source_commit, LEGACY_BOUNDARY]).returncode:
            raise ValueError("ARM-only release source is outside the pinned legacy history")
        if subprocess.run(["git", "diff", "--quiet", source_commit, LEGACY_BOUNDARY, "--", WORKFLOW]).returncode:
            raise ValueError("ARM-only release source does not match the pinned legacy workflow")
        legacy_only = True
    else:
        if not trusted_producer(jobs["sdk-intel-release"], "sdk-intel-release", "macos-15-intel"):
            raise ValueError("sdk-intel-release declaration is missing its Intel runner or trusted steps")
        selected.append(("darwin-x64", "vellum-gpu-macos-intel-evidence"))
        legacy_only = False
        if "sdk-android-release" in jobs:
            # An older tag's job says ubuntu-latest.
            if not any(trusted_producer(jobs["sdk-android-release"], "sdk-android-release", runner)
                       for runner in ("ubuntu-latest", "ubuntu-24.04")):
                raise ValueError("sdk-android-release declaration is missing its runner or trusted steps")
            selected.extend(ANDROID_RELEASE_LEGS)
    ios = [key for key, family in zip(IOS_PLATFORMS, ("device", "simulator"))
           if isinstance(jobs.get(f"sdk-ios-{family}-release"), dict)]
    if len(ios) == 1:
        raise ValueError("iOS release jobs must be declared together")
    selected.extend((key, f"vellum-gpu-{key}-evidence") for key in ios)
    return selected, legacy_only


def linux_producer(pages, source, run_id, attempt, labels, *, completed=True):
    if not isinstance(pages, list) or not pages or any(
            not isinstance(page, dict) or not isinstance(page.get("jobs"), list)
            or any(not isinstance(row, dict) for row in page["jobs"]) for page in pages):
        raise ValueError("malformed GitHub jobs response")
    matches = [row for page in pages for row in page["jobs"] if row.get("name") == LINUX_JOB]
    if len(matches) != 1:
        raise ValueError("expected exactly one Linux ARM64 producer job")
    job = matches[0]
    expected = {"head_sha": source, "run_id": run_id, "run_attempt": attempt}
    if (type(job.get("id")) is not int or job["id"] <= 0 or any(
            type(job.get(key)) is not type(value) or job[key] != value for key, value in expected.items())):
        raise ValueError("Linux ARM64 producer job does not match the tagged run and attempt")
    actual_labels = job.get("labels")
    if (not isinstance(actual_labels, list) or any(not isinstance(label, str) for label in actual_labels)
            or sorted(actual_labels) != sorted(labels)):
        raise ValueError("Linux ARM64 producer runner labels differ")
    if completed:
        if job.get("status") != "completed" or job.get("conclusion") != "success":
            raise ValueError("Linux ARM64 producer job did not succeed")
        steps = job.get("steps")
        if (not isinstance(steps, list) or any(
                not isinstance(step, dict) or step.get("status") != "completed"
                or step.get("conclusion") != "success" for step in steps)
                or sum(step.get("name") == LINUX_UPLOAD for step in steps) != 1):
            raise ValueError("Linux ARM64 producer steps or artifact upload did not succeed")
    return job


def linux_labels():
    labels = json.loads(os.environ.get("LINUX_RUNS_ON_JSON") or HOSTED_LABELS)
    if (not isinstance(labels, list) or not labels or any(
            not isinstance(label, str) or not label.strip() for label in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError("invalid Linux ARM64 runner label set")
    return labels


def attempt_jobs(repository, run_id, attempt):
    endpoint = f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    for _ in range(3):
        try:
            response = subprocess.check_output(["gh", "api", "--paginate", "--slurp", endpoint], timeout=25)
            return json.loads(response, object_pairs_hook=reject_duplicates)
        except (OSError, subprocess.SubprocessError):
            pass
    raise ValueError("GitHub jobs API unavailable after three attempts")


def matrix(entries):
    return json.dumps({"include": [{"platform": platform, "source_artifact": artifact}
                                   for platform, artifact in entries]}, separators=(",", ":"))


def main():
    source = os.environ["SOURCE_COMMIT"]
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source):
        raise ValueError("invalid tagged source commit")
    workflow = subprocess.check_output(["git", "show", f"{source}:{WORKFLOW}"], text=True)
    jobs = workflow_jobs(workflow)
    required, legacy_only = required_legs(jobs, source)
    linux = False
    reason = "tagged workflow has no Linux ARM64 release job"
    linux_declared = not legacy_only and LINUX_JOB in jobs
    if linux_declared:
        try:
            if not trusted_producer(jobs[LINUX_JOB], LINUX_JOB, LINUX_RUNNER):
                raise ValueError("Linux ARM64 producer declaration differs")
            run_id, attempt = (int(os.environ[key]) for key in ("SOURCE_RUN_ID", "SOURCE_RUN_ATTEMPT"))
            if run_id < 1 or attempt < 1:
                raise ValueError("invalid source run or attempt")
            linux_producer(attempt_jobs(os.environ["GITHUB_REPOSITORY"], run_id, attempt),
                           source, run_id, attempt, linux_labels())
        except (KeyError, ValueError) as error:
            reason = f"Linux ARM64 omitted ({error})"
            print(f"::warning::{reason}")
        else:
            linux = True
            reason = "Linux ARM64 producer succeeded, pending trusted validation"
    candidates = [*required, ("linux-arm64", LINUX_ARTIFACT)] if linux else required
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"matrix={matrix(required)}", file=output)
        print(f"validation-matrix={matrix(candidates)}", file=output)
        print(f"legacy-only={str(legacy_only).lower()}", file=output)
        print(f"linux-declared={str(linux_declared).lower()}", file=output)
        print(f"linux-candidate={str(linux).lower()}", file=output)
        print(f"linux-status={reason}", file=output)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as output:
            print(reason, file=output)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"release platform selection: {error}", file=sys.stderr)
        sys.exit(2)
