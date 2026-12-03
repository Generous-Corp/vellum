#!/usr/bin/env python3
"""SHIPYARD_APP_PRIVATE_KEY is read only through the main-only `app-key` environment.

The repository-level copy of the key reaches any workflow a pushed branch
starts. The `app-key` environment holds the same key and admits only runs
whose ref is refs/heads/main, so every job that can read the key must declare
it, and its workflow may start only from events whose ref is main: a push to
main, a dispatch, a schedule, repository_dispatch or workflow_run. A tag push,
a pull request event or a workflow_call would be refused, and widening the
environment instead would reopen the key to whoever can create a matching ref.

Workflows are composed with PyYAML's BaseLoader, so no YAML constructor runs
and aliases resolve to the node they name. A job reads the key when any
expression in it, or in the workflow outside `jobs`, names the key in any
spelling Actions accepts (`secrets.X`, `secrets['X']`, any case, any spacing),
indexes `secrets` with anything other than a literal name, uses the whole
`secrets` object, or passes `secrets: inherit`. A read that cannot be resolved
to another literal secret name counts as a read of the key. Expressions are
tokenized: '...' string literals (with '' escapes) are skipped when finding
the closing }} and are never taken for the `secrets` context.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # the release-policy lane installs it; the test fails without it
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
KEY = "SHIPYARD_APP_PRIVATE_KEY"
ENVIRONMENT = "app-key"
MAIN_REF_EVENTS = {"push", "workflow_dispatch", "schedule", "repository_dispatch", "workflow_run"}

# Jobs that read the key but do not declare the environment yet. Each must
# still read the key and must not declare the environment: the change that
# adds `environment: app-key` to a job removes its entry here.
PENDING = {
    ("authority-activation.yml", "authority-active"),
    ("authority-release.yml", "finalize-authority-release"),
    ("pulp-observatory-receiver.yml", "receiver"),
    ("pulp-observatory-watchdog.yml", "watchdog"),
    ("release-publish-rehearsal.yml", "rehearse-publication"),
    ("release-publish-rehearsal.yml", "clean-rehearsal"),
    ("sdk-release.yml", "finalize-sdk-release"),
    ("sdk-release.yml", "clean-dry-run"),
    ("version-at-land.yml", "push"),
}

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


class WorkflowError(ValueError):
    pass


def string_end(text: str, start: int) -> int:
    """Index just past the '...' literal opening at start; '' is an escaped quote."""
    i = start + 1
    while i < len(text):
        if text[i] == "'":
            if text[i + 1:i + 2] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    return len(text)  # unterminated: the rest is the literal


def expressions(value: str) -> list[str]:
    """The body of each ${{ ... }} in value, ending at the first }} outside a string."""
    found = []
    start = value.find("${{")
    while start != -1:
        i = start + 3
        while i < len(value) and not value.startswith("}}", i):
            i = string_end(value, i) if value[i] == "'" else i + 1
        found.append(value[start + 3:i])
        start = value.find("${{", i + 2)
    return found


def tokens(expression: str) -> list[tuple[str, str]]:
    """('str', text), ('id', name) or ('op', char), with whitespace dropped."""
    result = []
    i = 0
    while i < len(expression):
        char = expression[i]
        if char.isspace():
            i += 1
        elif char == "'":
            end = string_end(expression, i)
            result.append(("str", expression[i + 1:end - 1].replace("''", "'")))
            i = end
        elif match := IDENTIFIER.match(expression, i):
            result.append(("id", match.group()))
            i = match.end()
        else:
            result.append(("op", char))
            i += 1
    return result


def reads_key(expression: str) -> bool:
    """True when the expression can yield the key's value.

    `secrets` counts only as an identifier, never inside a string literal. A
    use that is not `.name` or `['name']` (the whole object, a computed index)
    counts as a read of the key.
    """
    parts = tokens(expression)
    for i, (kind, text) in enumerate(parts):
        if kind != "id" or text.lower() != "secrets":
            continue
        following = parts[i + 1:i + 4]
        if following[:1] == [("op", ".")] and len(following) > 1 and following[1][0] == "id":
            name = following[1][1]
        elif (len(following) == 3 and following[0] == ("op", "[") and following[1][0] == "str"
              and following[2] == ("op", "]")):
            name = following[1][1]
        else:
            return True
        if name.upper() == KEY:
            return True
    return False


def scalars(node, key: str | None = None):
    """Yield (mapping key, scalar value) for every scalar under node."""
    if isinstance(node, yaml.ScalarNode):
        yield key, node.value
    elif isinstance(node, yaml.SequenceNode):
        for child in node.value:
            yield from scalars(child, key)
    elif isinstance(node, yaml.MappingNode):
        for name, value in node.value:
            yield from scalars(name, key)
            yield from scalars(value, name.value if isinstance(name, yaml.ScalarNode) else key)


def node_reads_key(node) -> bool:
    for key, value in scalars(node):
        # `if:` is read whole, so a bare condition and any ${{ }} in it are both seen.
        found = [value] if key == "if" else expressions(value)
        if any(reads_key(expression) for expression in found):
            return True
    return False


def mapping(node, label: str) -> dict:
    if not isinstance(node, yaml.MappingNode):
        raise WorkflowError(f"{label} is not a mapping")
    result = {}
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode):
            raise WorkflowError(f"{label} has a non-scalar key")
        if key.value in result:
            raise WorkflowError(f"{label} has a duplicate {key.value!r} key")
        result[key.value] = value
    return result


def environment(node) -> str | None:
    """The job's literal environment name, or None."""
    if node is None:
        return None
    if isinstance(node, yaml.MappingNode):
        node = mapping(node, "environment").get("name")
    if not isinstance(node, yaml.ScalarNode) or "${{" in node.value:
        return "<not a literal name>"
    return node.value


def trigger_problems(on) -> list[str]:
    if isinstance(on, yaml.ScalarNode):
        events = {on.value: None}
    elif isinstance(on, yaml.SequenceNode):
        events = {child.value: None for child in on.value}
    else:
        events = mapping(on, "on")
    problems = [f"starts on {event}" for event in sorted(set(events) - MAIN_REF_EVENTS)]
    if "push" in events:
        push = events["push"]
        filters = mapping(push, "on.push") if isinstance(push, yaml.MappingNode) else {}
        branches = filters.get("branches")
        if (not isinstance(branches, yaml.SequenceNode)
                or [getattr(child, "value", None) for child in branches.value] != ["main"]
                or set(filters) - {"branches", "paths", "paths-ignore"}):
            problems.append("push must be limited to branches: [main]")
    return problems


def analyze(text: str) -> tuple[dict[str, tuple[bool, str | None]], list[str]]:
    """Each job's (reads the key, environment), and the workflow's trigger problems."""
    if yaml is None:
        raise WorkflowError("PyYAML is required")
    root = mapping(yaml.compose(text, Loader=yaml.BaseLoader), "workflow")
    if "jobs" not in root or "on" not in root:
        raise WorkflowError("workflow needs on and jobs")
    outside = any(node_reads_key(value) for key, value in root.items() if key != "jobs")
    jobs = {}
    for name, body in mapping(root["jobs"], "jobs").items():
        fields = mapping(body, f"job {name}")
        inherit = isinstance(fields.get("secrets"), yaml.ScalarNode) and fields["secrets"].value == "inherit"
        jobs[name] = (outside or inherit or node_reads_key(body), environment(fields.get("environment")))
    return jobs, trigger_problems(root["on"])


def violations(workflows: dict[str, str], pending: set[tuple[str, str]]) -> list[str]:
    found = []
    seen_pending = set()
    for workflow, text in sorted(workflows.items()):
        jobs, triggers = analyze(text)
        for job, (reads, env) in jobs.items():
            declared = env is not None and env.lower() == ENVIRONMENT
            if (workflow, job) in pending:
                seen_pending.add((workflow, job))
                if not reads:
                    found.append(f"{workflow}:{job}: listed as pending but no longer reads the key")
                if declared:
                    found.append(f"{workflow}:{job}: declares {ENVIRONMENT}; remove it from PENDING")
            elif reads and not declared:
                found.append(f"{workflow}:{job}: reads {KEY} without environment: {ENVIRONMENT}")
            if reads or declared:
                found.extend(f"{workflow}:{job}: {problem}" for problem in triggers)
    found.extend(f"{workflow}:{job}: listed as pending but not found"
                 for workflow, job in sorted(pending - seen_pending))
    return found


def tree() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8")
            for pattern in ("*.yml", "*.yaml") for path in sorted(WORKFLOWS.glob(pattern))}


def workflow(job_body: str, *, on: str = "on:\n  workflow_dispatch:\n", top: str = "") -> str:
    return f"{on}{top}jobs:\n{job_body}"


SAFE = "  safe:\n    environment: app-key\n    runs-on: x\n    steps:\n      - run: echo ${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}\n"


def reader(read: str, extra: str = "") -> str:
    return f"  bad:\n    runs-on: x\n{extra}    steps:\n      - run: echo {read}\n"


class AppKeyEnvironment(unittest.TestCase):
    def setUp(self) -> None:
        self.assertIsNotNone(yaml, "PyYAML is required; run this in the release-policy lane's venv")

    def assertBad(self, text: str, job: str = "bad") -> None:
        found = violations({"w.yml": text}, set())
        self.assertTrue(any(line.startswith(f"w.yml:{job}:") for line in found), (found, text))

    def test_the_tree_holds(self) -> None:
        self.assertEqual(violations(tree(), PENDING), [])

    def test_the_scan_sees_the_known_readers(self) -> None:
        # Control: a renamed secret or a broken parse would make the check vacuous.
        readers = {(name, job) for name, text in tree().items()
                   for job, (reads, _) in analyze(text)[0].items() if reads}
        self.assertGreaterEqual(len(readers), 9)
        self.assertLessEqual(PENDING, readers)

    def test_a_protected_job_passes(self) -> None:
        self.assertEqual(violations({"w.yml": workflow(SAFE)}, set()), [])
        mapped = SAFE.replace("environment: app-key", "environment:\n      name: app-key\n      url: https://x")
        self.assertEqual(violations({"w.yml": workflow(mapped)}, set()), [])

    def test_another_secret_is_not_a_read(self) -> None:
        text = workflow(reader("${{ secrets.OTHER }} ${{ secrets['SHIPYARD_APP_ID'] }}"))
        self.assertEqual(violations({"w.yml": text}, set()), [])

    def test_one_protected_job_does_not_cover_another(self) -> None:
        self.assertBad(workflow(SAFE + reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}")))

    def test_every_spelling_of_the_read_is_seen(self) -> None:
        for read in (
            "${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}",
            "${{secrets.SHIPYARD_APP_PRIVATE_KEY}}",
            "${{ secrets . SHIPYARD_APP_PRIVATE_KEY }}",
            "${{ secrets.shipyard_app_private_key }}",
            "${{ SECRETS.SHIPYARD_APP_PRIVATE_KEY }}",
            "${{ secrets['SHIPYARD_APP_PRIVATE_KEY'] }}",
            '${{ secrets["SHIPYARD_APP_PRIVATE_KEY"] }}',
            "${{ secrets[ 'SHIPYARD_APP_PRIVATE_KEY' ] }}",
            "${{ secrets[format('{0}_KEY', 'SHIPYARD_APP_PRIVATE')] }}",
            "${{ toJSON(secrets) }}",
            "${{ format('{0}', secrets.SHIPYARD_APP_PRIVATE_KEY) }}",
        ):
            with self.subTest(read=read):
                self.assertBad(workflow(reader(read)))

    def test_string_literals_are_tokenized(self) -> None:
        with self.subTest("a reference after a quoted }}"):
            self.assertBad(workflow(reader("${{ format('}}', secrets.SHIPYARD_APP_PRIVATE_KEY) }}")))
        with self.subTest("a reference after an escaped quote"):
            self.assertBad(workflow(reader("${{ format('it''s }}', secrets.SHIPYARD_APP_PRIVATE_KEY) }}")))
        with self.subTest("two references in one expression"):
            self.assertBad(workflow(reader("${{ secrets.OTHER || secrets.SHIPYARD_APP_PRIVATE_KEY }}")))
        with self.subTest("a second expression after the first"):
            self.assertBad(workflow(reader("${{ 'a' }} ${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}")))
        with self.subTest("an unterminated expression"):
            self.assertBad(workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY")))
        for text in ("${{ 'secrets.SHIPYARD_APP_PRIVATE_KEY' }}",
                     "${{ format('{0}', 'secrets[''SHIPYARD_APP_PRIVATE_KEY'']') }}",
                     "secrets.SHIPYARD_APP_PRIVATE_KEY outside any expression"):
            with self.subTest(plain=text):
                self.assertEqual(violations({"w.yml": workflow(reader(text))}, set()), [])
        self.assertEqual(violations({"w.yml": workflow(
            "  bad:\n    if: contains('secrets.SHIPYARD_APP_PRIVATE_KEY', 'x')\n    runs-on: x\n    steps:\n      - run: echo\n")}, set()), [])
        self.assertBad(workflow("  bad:\n    if: secrets.SHIPYARD_APP_PRIVATE_KEY != ''\n    runs-on: x\n    steps:\n      - run: echo\n"))

    def test_inherited_env_is_a_read(self) -> None:
        key = "${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"
        with self.subTest("workflow env"):
            self.assertBad(workflow(SAFE + reader("$KEY"), top=f"env:\n  KEY: {key}\n"))
        with self.subTest("job env"):
            self.assertBad(workflow(reader("$KEY", f"    env:\n      KEY: {key}\n")))
        with self.subTest("step env"):
            self.assertBad(workflow(f"  bad:\n    runs-on: x\n    steps:\n      - env:\n          KEY: {key}\n        run: echo\n"))
        with self.subTest("action input"):
            self.assertBad(workflow(f"  bad:\n    runs-on: x\n    steps:\n      - uses: a/b@c\n        with:\n          private-key: {key}\n"))
        with self.subTest("alias"):
            text = workflow(f"  safe:\n    environment: app-key\n    runs-on: x\n    env: &leak\n      KEY: {key}\n    steps:\n      - run: echo\n"
                            "  bad:\n    runs-on: x\n    env: *leak\n    steps:\n      - run: echo\n")
            self.assertBad(text)

    def test_passing_secrets_to_a_reusable_workflow_is_a_read(self) -> None:
        self.assertBad(workflow("  bad:\n    uses: ./.github/workflows/x.yml\n    secrets: inherit\n"))
        self.assertBad(workflow("  bad:\n    uses: ./.github/workflows/x.yml\n    secrets:\n      k: ${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}\n"))

    def test_only_the_literal_environment_counts(self) -> None:
        for env in ("release", "app-key-2", "${{ 'app-key' }}"):
            with self.subTest(env=env):
                self.assertBad(workflow(SAFE.replace("safe:", "bad:").replace("app-key", env, 1)))

    def test_app_key_workflows_start_only_from_main_refs(self) -> None:
        for on in ("on:\n  pull_request:\n", "on:\n  pull_request_target:\n", "on:\n  workflow_call:\n",
                   "on:\n  push:\n    tags: ['v*']\n", "on:\n  push:\n", "on: push\n", "on: [push]\n",
                   "on:\n  push:\n    branches: [main, 'v*']\n", "on:\n  push:\n    branches: [main]\n    tags: ['v*']\n"):
            with self.subTest(on=on):
                self.assertBad(workflow(SAFE, on=on), job="safe")
        self.assertEqual(violations({"w.yml": workflow(SAFE, on="on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 0 * * *'\n")}, set()), [])

    def test_pending_entries_are_held_to_their_state(self) -> None:
        bad = workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"))
        self.assertEqual(violations({"w.yml": bad}, {("w.yml", "bad")}), [])
        self.assertTrue(violations({"w.yml": workflow(SAFE)}, {("w.yml", "safe")}))
        self.assertTrue(violations({"w.yml": workflow(reader("${{ secrets.OTHER }}"))}, {("w.yml", "bad")}))
        self.assertTrue(violations({"w.yml": bad}, {("w.yml", "gone")}))


if __name__ == "__main__":
    unittest.main()
