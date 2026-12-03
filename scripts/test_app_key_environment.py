#!/usr/bin/env python3
"""SHIPYARD_APP_PRIVATE_KEY is read only through the main-only `app-key` environment.

The repository-level copy of the key reaches any workflow a pushed branch
starts. The `app-key` environment holds the same key and admits only runs
whose ref is refs/heads/main, so every job that can read the key must declare
it. Its workflow may start only from push to main, schedule,
repository_dispatch, workflow_run or workflow_dispatch. A manual dispatch can
select any branch or tag; the environment's branch policy is what refuses a
non-main dispatch, so a dispatch-started job counts as main-only when it
declares the environment or its job `if:` requires
`github.ref == 'refs/heads/main'` as a top-level conjunct.

Workflows are composed with PyYAML's BaseLoader, so no YAML constructor runs
and aliases resolve to the node they name. A job reads the key when an
expression in it, or in the workflow outside `jobs`, uses the root `secrets`
context to name the key in any spelling Actions accepts (`secrets.X`,
`secrets['X']`, any case, any spacing), indexes it with anything other than a
literal name, or uses the whole object, or when the job passes
`secrets: inherit`. Expressions are tokenized: '...' string literals (with ''
escapes) are skipped when finding the closing }} and never count, and
`secrets` reached as a property (`github.event.secrets`) is not the context.
Job and step `if:` fields are conditions even without ${{ }}; every other
value is read only inside ${{ }}.

PENDING is the baseline: jobs that read the repository-level key today, each
with the refs it can run on. An entry fails once its job declares the
environment, stops reading the key, or runs on refs other than recorded, so
the list can only shrink.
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
# Events whose run always has a main ref (push is checked for branches: [main]).
MAIN_REF_EVENTS = {"push", "schedule", "repository_dispatch", "workflow_run"}
ALLOWED_EVENTS = MAIN_REF_EVENTS | {"workflow_dispatch"}
ANY_REF = "any ref (dispatch without a main guard)"
MAIN_REFS = "main refs only"

# Jobs that read the key but do not declare the environment yet, with the refs
# each can run on. The change that adds `environment: app-key` to a job removes
# its entry here.
PENDING = {
    ("authority-activation.yml", "authority-active"): ANY_REF,
    ("authority-release.yml", "finalize-authority-release"): ANY_REF,
    ("pulp-observatory-receiver.yml", "receiver"): ANY_REF,
    ("pulp-observatory-watchdog.yml", "watchdog"): ANY_REF,
    ("release-publish-rehearsal.yml", "rehearse-publication"): MAIN_REFS,
    ("release-publish-rehearsal.yml", "clean-rehearsal"): MAIN_REFS,
    ("sdk-release.yml", "finalize-sdk-release"): MAIN_REFS,
    ("sdk-release.yml", "clean-dry-run"): MAIN_REFS,
    ("version-at-land.yml", "push"): ANY_REF,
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
        if i and parts[i - 1] == ("op", "."):
            continue  # a property named secrets, not the context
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


def node_reads_key(node) -> bool:
    """True when any ${{ }} expression under node reads the key."""
    if isinstance(node, yaml.ScalarNode):
        return any(reads_key(expression) for expression in expressions(node.value))
    if isinstance(node, yaml.SequenceNode):
        return any(node_reads_key(child) for child in node.value)
    if isinstance(node, yaml.MappingNode):
        return any(node_reads_key(key) or node_reads_key(value) for key, value in node.value)
    return False


def condition_reads_key(node) -> bool:
    if node is None:
        return False
    if not isinstance(node, yaml.ScalarNode):
        return node_reads_key(node)
    found = expressions(node.value) if "${{" in node.value else [node.value]
    return any(reads_key(expression) for expression in found)


MAIN_GUARD = [("id", "github"), ("op", "."), ("id", "ref"), ("op", "="), ("op", "="), ("str", "refs/heads/main")]


def requires_main(node) -> bool:
    """True when the `if:` holds only if github.ref == 'refs/heads/main'.

    The comparison must be a top-level conjunct of the only expression: no
    top-level ||, no negation, and nothing outside a single ${{ }}.
    """
    if not isinstance(node, yaml.ScalarNode):
        return False
    text = node.value.strip()
    if "${{" in text:
        found = expressions(text)
        if len(found) != 1 or not (text.startswith("${{") and text.endswith("}}")):
            return False
        text = found[0]
    parts = [(kind, value.lower() if kind == "id" else value) for kind, value in tokens(text)]
    terms, term, depth = [], [], 0
    i = 0
    while i < len(parts):
        part = parts[i]
        if part == ("op", "("):
            depth += 1
        elif part == ("op", ")"):
            depth -= 1
        pair = parts[i:i + 2]
        if depth == 0 and pair == [("op", "|"), ("op", "|")]:
            return False
        if depth == 0 and pair == [("op", "&"), ("op", "&")]:
            terms.append(term)
            term = []
            i += 2
            continue
        term.append(part)
        i += 1
    terms.append(term)
    flipped = MAIN_GUARD[-1:] + MAIN_GUARD[3:5] + MAIN_GUARD[:3]
    return any(term in (MAIN_GUARD, flipped) for term in terms)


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


def trigger_problems(on) -> tuple[list[str], bool]:
    if isinstance(on, yaml.ScalarNode):
        events = {on.value: None}
    elif isinstance(on, yaml.SequenceNode):
        events = {child.value: None for child in on.value}
    else:
        events = mapping(on, "on")
    problems = [f"starts on {event}" for event in sorted(set(events) - ALLOWED_EVENTS)]
    if "push" in events:
        push = events["push"]
        filters = mapping(push, "on.push") if isinstance(push, yaml.MappingNode) else {}
        branches = filters.get("branches")
        if (not isinstance(branches, yaml.SequenceNode)
                or [getattr(child, "value", None) for child in branches.value] != ["main"]
                or set(filters) - {"branches", "paths", "paths-ignore"}):
            problems.append("push must be limited to branches: [main]")
    return problems, "workflow_dispatch" in events


def analyze(text: str) -> tuple[dict[str, tuple[bool, str | None, bool]], list[str], bool]:
    """Each job's (reads the key, environment, `if:` requires main), the
    workflow's trigger problems, and whether it can be dispatched."""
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
        steps = fields.get("steps")
        step_ifs = [mapping(step, f"job {name} step").get("if")
                    for step in (steps.value if isinstance(steps, yaml.SequenceNode) else [])]
        reads = (outside or inherit or node_reads_key(body) or condition_reads_key(fields.get("if"))
                 or any(condition_reads_key(node) for node in step_ifs))
        jobs[name] = (reads, environment(fields.get("environment")), requires_main(fields.get("if")))
    problems, dispatch = trigger_problems(root["on"])
    return jobs, problems, dispatch


EXACT = re.compile(r"[A-Za-z0-9_.-]+")


def check_pending(pending) -> None:
    """PENDING must be a mapping of exact (workflow file, job id) to a known ref state.

    A missing or malformed list is an error, never an empty baseline.
    """
    if not isinstance(pending, dict):
        raise WorkflowError(f"PENDING must be a dict, not {type(pending).__name__}")
    for entry, refs in pending.items():
        if (not isinstance(entry, tuple) or len(entry) != 2
                or not all(isinstance(part, str) and EXACT.fullmatch(part) for part in entry)
                or not entry[0].endswith((".yml", ".yaml"))):
            raise WorkflowError(f"PENDING entry {entry!r} is not an exact (workflow file, job id)")
        if refs not in (ANY_REF, MAIN_REFS):
            raise WorkflowError(f"PENDING entry {entry!r} has an unknown ref state {refs!r}")


def violations(workflows: dict[str, str], pending: dict[tuple[str, str], str]) -> list[str]:
    check_pending(pending)
    found = []
    seen_pending = set()
    for workflow, text in sorted(workflows.items()):
        jobs, triggers, dispatch = analyze(text)
        for job, (reads, env, guarded) in jobs.items():
            declared = env is not None and env.lower() == ENVIRONMENT
            refs = ANY_REF if dispatch and not guarded else MAIN_REFS
            if (workflow, job) in pending:
                seen_pending.add((workflow, job))
                if not reads:
                    found.append(f"{workflow}:{job}: listed as pending but no longer reads the key")
                if declared:
                    found.append(f"{workflow}:{job}: declares {ENVIRONMENT}; remove it from PENDING")
                if pending[(workflow, job)] != refs:
                    found.append(f"{workflow}:{job}: PENDING records {pending[(workflow, job)]!r} but it runs on {refs!r}")
            elif reads and not declared:
                found.append(f"{workflow}:{job}: reads {KEY} without environment: {ENVIRONMENT}")
            if reads or declared:
                found.extend(f"{workflow}:{job}: {problem}" for problem in triggers)
    found.extend(f"{workflow}:{job}: listed as pending but not found"
                 for workflow, job in sorted(set(pending) - seen_pending))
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
        found = violations({"w.yml": text}, {})
        self.assertTrue(any(line.startswith(f"w.yml:{job}:") for line in found), (found, text))

    def test_the_tree_holds(self) -> None:
        self.assertEqual(violations(tree(), PENDING), [])

    def test_the_scan_sees_the_known_readers(self) -> None:
        # Control: a renamed secret or a broken parse would make the check vacuous.
        # The count may fall as readers retire; every pending entry must still be seen.
        readers = {(name, job) for name, text in tree().items()
                   for job, (reads, _, _) in analyze(text)[0].items() if reads}
        self.assertLessEqual(set(PENDING), readers)

    def test_a_protected_job_passes(self) -> None:
        self.assertEqual(violations({"w.yml": workflow(SAFE)}, {}), [])
        mapped = SAFE.replace("environment: app-key", "environment:\n      name: app-key\n      url: https://x")
        self.assertEqual(violations({"w.yml": workflow(mapped)}, {}), [])

    def test_another_secret_is_not_a_read(self) -> None:
        text = workflow(reader("${{ secrets.OTHER }} ${{ secrets['SHIPYARD_APP_ID'] }}"))
        self.assertEqual(violations({"w.yml": text}, {}), [])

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
                self.assertEqual(violations({"w.yml": workflow(reader(text))}, {}), [])
        self.assertEqual(violations({"w.yml": workflow(
            "  bad:\n    if: contains('secrets.SHIPYARD_APP_PRIVATE_KEY', 'x')\n    runs-on: x\n    steps:\n      - run: echo\n")}, {}), [])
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
        self.assertEqual(violations({"w.yml": workflow(SAFE, on="on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 0 * * *'\n")}, {}), [])

    def test_the_baseline_is_required(self) -> None:
        # Without PENDING the gate is red on this tree: the baseline is what lets it land.
        self.assertTrue(violations(tree(), {}))
        for missing in (None, set(PENDING), list(PENDING), "PENDING"):
            with self.subTest(missing=type(missing).__name__):
                with self.assertRaises(WorkflowError):
                    violations(tree(), missing)

    def test_pending_entries_are_exact(self) -> None:
        check_pending(PENDING)
        for entry in (("*.yml", "push"), ("version-at-land.yml", "pu*"), ("version-at-land.yml", "[pq]ush"),
                      ("version-at-land", "push"), ("version-at-land.yml",), ("a.yml", "b", "c"),
                      ("version-at-land.yml", "")):
            with self.subTest(entry=entry):
                with self.assertRaises(WorkflowError):
                    check_pending({entry: ANY_REF})
        with self.assertRaises(WorkflowError):
            check_pending({("version-at-land.yml", "push"): "any"})

    def test_pending_entries_are_held_to_their_state(self) -> None:
        bad = workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"))
        self.assertEqual(violations({"w.yml": bad}, {("w.yml", "bad"): ANY_REF}), [])
        scheduled_safe = workflow(SAFE, on="on:\n  schedule:\n    - cron: '0 0 * * *'\n")
        self.assertEqual(violations({"w.yml": scheduled_safe}, {("w.yml", "safe"): MAIN_REFS}),
                         [f"w.yml:safe: declares {ENVIRONMENT}; remove it from PENDING"])
        self.assertTrue(violations({"w.yml": workflow(reader("${{ secrets.OTHER }}"))}, {("w.yml", "bad"): ANY_REF}))
        self.assertTrue(violations({"w.yml": bad}, {("w.yml", "gone"): ANY_REF}))
        # An unlisted reader fails even when another entry is listed.
        two = bad + reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}").replace("bad:", "new:")
        self.assertEqual(violations({"w.yml": two}, {("w.yml", "bad"): ANY_REF}),
                         [f"w.yml:new: reads {KEY} without environment: {ENVIRONMENT}"])

    def test_a_reader_can_retire(self) -> None:
        two = workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}")
                       + reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}").replace("bad:", "other:"))
        both = {("w.yml", "bad"): ANY_REF, ("w.yml", "other"): ANY_REF}
        self.assertEqual(violations({"w.yml": two}, both), [])
        one = workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"))
        self.assertEqual(violations({"w.yml": one}, {("w.yml", "bad"): ANY_REF}), [])
        self.assertEqual(violations({"w.yml": workflow(reader("echo"))}, {}), [])

    def test_dispatch_is_main_only_only_when_guarded(self) -> None:
        key = "${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"
        def guarded(condition: str) -> str:
            return workflow(f"  bad:\n    if: {condition}\n    runs-on: x\n    steps:\n      - run: echo {key}\n")
        main_only = ("github.ref == 'refs/heads/main'", "${{ github.ref == 'refs/heads/main' }}",
                     "${{ 'refs/heads/main' == github.ref }}", "always() && github.ref == 'refs/heads/main'",
                     "GITHUB.REF == 'refs/heads/main' && (a || b)", "(a || b) && github.ref == 'refs/heads/main'")
        any_ref = ("startsWith(github.ref, 'refs/tags/v')", "github.ref != 'refs/heads/main'",
                   "github.ref == 'refs/heads/main' || github.ref_type == 'tag'",
                   "github.ref == 'refs/heads/main' && a || b",
                   "github.ref_name == 'main'", "${{ !(github.ref == 'refs/heads/main') }}",
                   "github.ref == 'refs/heads/main-2'", "${{ github.ref == 'refs/heads/main' }} || true",
                   "github.event_name == 'workflow_dispatch'")
        for condition in main_only:
            with self.subTest(main=condition):
                self.assertEqual(violations({"w.yml": guarded(condition)}, {("w.yml", "bad"): MAIN_REFS}), [])
                self.assertTrue(violations({"w.yml": guarded(condition)}, {("w.yml", "bad"): ANY_REF}))
        for condition in any_ref:
            with self.subTest(any=condition):
                self.assertEqual(violations({"w.yml": guarded(condition)}, {("w.yml", "bad"): ANY_REF}), [])
                self.assertTrue(violations({"w.yml": guarded(condition)}, {("w.yml", "bad"): MAIN_REFS}))
        unguarded = workflow(reader(key))
        self.assertTrue(violations({"w.yml": unguarded}, {("w.yml", "bad"): MAIN_REFS}))
        scheduled = workflow(reader(key), on="on:\n  schedule:\n    - cron: '0 0 * * *'\n")
        self.assertEqual(violations({"w.yml": scheduled}, {("w.yml", "bad"): MAIN_REFS}), [])
        self.assertEqual(violations({"w.yml": workflow(SAFE)}, {}), [])

    def test_secrets_counts_only_as_the_root_context(self) -> None:
        for text in ("${{ github.event.secrets.SHIPYARD_APP_PRIVATE_KEY }}", "${{ foo.secrets['SHIPYARD_APP_PRIVATE_KEY'] }}",
                     "${{ toJSON(github.event.secrets) }}"):
            with self.subTest(text=text):
                self.assertEqual(violations({"w.yml": workflow(reader(text))}, {}), [])
        for text in ("${{ fromJSON(secrets.SHIPYARD_APP_PRIVATE_KEY) }}", "${{ a[secrets.SHIPYARD_APP_PRIVATE_KEY] }}",
                     "${{ !secrets.SHIPYARD_APP_PRIVATE_KEY }}", "${{ a.b && secrets.SHIPYARD_APP_PRIVATE_KEY }}"):
            with self.subTest(root=text):
                self.assertBad(workflow(reader(text)))

    def test_bare_conditions_are_only_job_and_step_if(self) -> None:
        literal = "secrets.SHIPYARD_APP_PRIVATE_KEY"
        for job in (f"  bad:\n    runs-on: x\n    steps:\n      - uses: a/b@c\n        with:\n          if: {literal}\n",
                    f"  bad:\n    runs-on: x\n    env:\n      if: {literal}\n    steps:\n      - run: echo\n",
                    f"  bad:\n    runs-on: x\n    steps:\n      - env:\n          if: {literal}\n        run: echo\n"):
            with self.subTest(job=job):
                self.assertEqual(violations({"w.yml": workflow(job)}, {}), [])
        self.assertBad(workflow(f"  bad:\n    if: {literal} != ''\n    runs-on: x\n    steps:\n      - run: echo\n"))
        self.assertBad(workflow(f"  bad:\n    runs-on: x\n    steps:\n      - if: {literal} != ''\n        run: echo\n"))


if __name__ == "__main__":
    unittest.main()
