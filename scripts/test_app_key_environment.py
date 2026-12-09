#!/usr/bin/env python3
"""SHIPYARD_APP_PRIVATE_KEY is read only through the main-only `app-key` environment.

The repository-level copy of the key reaches any workflow a pushed branch
starts. The `app-key` environment holds the same key and admits only runs
whose ref is refs/heads/main, so every job that can read the key must declare
it. Its workflow may start only from push to main, schedule,
repository_dispatch, workflow_run or workflow_dispatch. A manual dispatch can
select any branch or tag, so a dispatch-started job counts as main-only only
when it declares the environment: the environment's branch policy is what
refuses a non-main dispatch. No job `if:` condition counts as a guard.

The environment's protection is repository configuration, not code. This gate
assumes, as an owner-verified precondition, that `app-key` allows only the
branch `main` (a custom branch policy, administrator bypass off) and holds the
key; it cannot see that setting, and a change to it is an owner action.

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
with the refs it can run on (any ref when a dispatch can start it). It is
bound to the approved copy on origin/main, read with git and parsed without
executing it: an entry main does not list, or a main-only entry widened to any
ref, fails. When main has no copy of this file yet, the change adding it is
the one introducing the baseline.

The baseline is trusted data, but the code that enforces it is the
candidate's own copy of this file, run from the candidate's lane manifest.
Until vellum#967 binds it, by adding this file to check_release_policy.py's
REQUIRED_LANE_SCRIPTS and to the release-path list, a pull request that removes
the ratchet or its lane entry is caught only by review.

A job that calls a reusable workflow cannot bind an environment, so an
`environment:` on it is refused and a caller that passes the key on is an
unprotected reader. Trigger shapes are checked for the events allowed here and
a few invalid combinations; this is not a full copy of Actions' schema. An entry fails once its job declares the
environment, stops reading the key, or runs on refs other than recorded, so
the list can only shrink.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import tempfile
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
STRING_TAG = "tag:yaml.org,2002:str"
NULL_TAG = "tag:yaml.org,2002:null"
# Events whose run always has a main ref (push is checked for branches: [main]).
MAIN_REF_EVENTS = {"push", "schedule", "repository_dispatch", "workflow_run"}
ALLOWED_EVENTS = MAIN_REF_EVENTS | {"workflow_dispatch"}
ANY_REF = "any ref (dispatch)"
MAIN_REFS = "main refs only"

# Jobs that read the key but do not declare the environment yet, with the refs
# each can run on. The change that adds `environment: app-key` to a job removes
# its entry here. Every reader declares it now, so nothing is pending.
PENDING = {}

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


class WorkflowError(ValueError):
    pass


def string_end(text: str, start: int) -> int:
    """Index just past the '...' literal opening at start; '' is an escaped quote.

    -1 when the literal never closes. GitHub rejects such an expression, so no
    caller may read the rest of the text as the literal's content: whatever
    follows the quote could be a real reference.
    """
    i = start + 1
    while i < len(text):
        if text[i] == "'":
            if text[i + 1:i + 2] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    return -1


def expressions(value: str) -> list[str]:
    """The body of each ${{ ... }} in value, ending at the first }} outside a string."""
    found = []
    start = value.find("${{")
    while start != -1:
        i = start + 3
        while i < len(value) and not value.startswith("}}", i):
            if value[i] != "'":
                i += 1
                continue
            end = string_end(value, i)
            if end < 0:
                # Unterminated: the body is everything from here on, marked so
                # tokens() sees a malformed expression, never a literal.
                i = len(value)
                break
            i = end
        found.append(value[start + 3:i])
        start = value.find("${{", i + 2)
    return found


def tokens(expression: str) -> list[tuple[str, str]]:
    """('str', text), ('id', name) or ('op', char), with whitespace dropped.

    An unterminated string literal yields one ('bad', '') token and stops, so
    the scan can fail closed instead of swallowing what follows as text.
    """
    result = []
    i = 0
    while i < len(expression):
        char = expression[i]
        if char.isspace():
            i += 1
        elif char == "'":
            end = string_end(expression, i)
            if end < 0:
                result.append(("bad", ""))
                break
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

    `secrets` counts only as an identifier, never inside a string literal. An
    expression with an unterminated literal counts as a read. A
    use that is not `.name` or `['name']` (the whole object, a computed index)
    counts as a read of the key.
    """
    parts = tokens(expression)
    if any(kind == "bad" for kind, _ in parts):
        return True  # malformed: fail closed, treat it as a read of the key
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


def string_scalar(node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.tag == STRING_TAG


def environment(node) -> str | None:
    """The job's literal environment name, or None.

    The plain form is a string; the mapping form has a string `name` and, at
    most, a string `url`. Any other shape is an error, never credit.
    """
    if node is None:
        return None
    if isinstance(node, yaml.MappingNode):
        fields = mapping(node, "environment")
        if (set(fields) - {"name", "url"} or "name" not in fields
                or not all(string_scalar(value) for value in fields.values())):
            raise WorkflowError("environment must be a string, or a mapping of a string name and string url")
        node = fields["name"]
    if not string_scalar(node):
        raise WorkflowError("environment must be a string, or a mapping of a string name and string url")
    if not node.value or "${{" in node.value:
        return "<not a literal name>"
    return node.value


def scalar_list(node) -> bool:
    """A non-empty sequence of non-empty string scalars. An explicit non-string
    tag (`!!bool`, `!!int`, `!!null`, a custom tag) fails closed."""
    return (isinstance(node, yaml.SequenceNode) and bool(node.value)
            and all(string_scalar(child) and child.value for child in node.value))


BOOL_TAG = "tag:yaml.org,2002:bool"
INT_TAG = "tag:yaml.org,2002:int"
FLOAT_TAG = "tag:yaml.org,2002:float"
INT_VALUE = re.compile(r"[-+]?[0-9]+")
FLOAT_VALUE = re.compile(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")


def bool_scalar(node) -> bool:
    """`true` or `false`: a plain string scalar, or one explicitly tagged
    `!!bool`. A collection, another value, or another tag fails closed."""
    if not isinstance(node, yaml.ScalarNode) or node.value not in ("true", "false"):
        return False
    return node.tag == BOOL_TAG or (node.tag == STRING_TAG and node.style is None)


def default_scalar(node) -> bool:
    """A dispatch input's default: a string, a boolean, or a number, each with a
    value that matches its tag. A collection or any other tag fails closed."""
    if not isinstance(node, yaml.ScalarNode):
        return False
    if node.tag == STRING_TAG:
        return True
    if node.tag == BOOL_TAG:
        return node.value in ("true", "false")
    if node.tag == INT_TAG:
        return INT_VALUE.fullmatch(node.value) is not None
    if node.tag == FLOAT_TAG:
        return FLOAT_VALUE.fullmatch(node.value) is not None
    return False


def keys_of(node, allowed: set[str]) -> dict | None:
    """The mapping's keys, or None when it is not a mapping of only allowed keys."""
    if not isinstance(node, yaml.MappingNode):
        return None
    fields = mapping(node, "trigger")
    return fields if set(fields) <= allowed else None


def empty(node) -> bool:
    if not isinstance(node, yaml.ScalarNode):
        return False
    if node.tag == NULL_TAG:
        return True
    return node.tag == STRING_TAG and node.style is None and node.value in ("", "~", "null")


# (low, high, names) for minute, hour, day of month, month, day of week.
CRON_FIELDS = (
    (0, 59, ()),
    (0, 23, ()),
    (1, 31, ()),
    (1, 12, ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")),
    (0, 6, ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")),
)
CRON_ITEM = re.compile(r"(?:(\*)|([0-9A-Za-z]+)(?:-([0-9A-Za-z]+))?)(?:/([0-9]+))?")
WORKFLOW_RUN_TYPES = {"completed", "requested", "in_progress"}
WORKFLOW_INPUT_FIELDS = {"description", "required", "default", "type", "options"}
WORKFLOW_INPUT_TYPES = {"boolean", "choice", "environment", "number", "string"}


def cron_ok(text: str) -> bool:
    """Five fields, each a list of *, n, n-m with an optional /step, in range."""
    fields = text.split()
    if len(fields) != 5:
        return False
    for field, (low, high, names) in zip(fields, CRON_FIELDS):
        for item in field.split(","):
            match = CRON_ITEM.fullmatch(item)
            if not match:
                return False
            star, first, last, step = match.groups()
            if step is not None and int(step) < 1:
                return False
            values = []
            for value in (first, last):
                if value is None:
                    continue
                if value.isdigit():
                    values.append(int(value))
                elif value.upper() in names:
                    values.append(low + names.index(value.upper()))
                else:
                    return False
            if any(not low <= value <= high for value in values):
                return False
            if len(values) == 2 and values[0] > values[1]:
                return False
    return True


def event_shape_ok(event: str, config) -> bool:
    """True when an allowed event's configuration has a shape Actions accepts."""
    if event == "push":
        fields = keys_of(config, {"branches", "paths", "paths-ignore"})
        if fields is None or not scalar_list(fields.get("branches")):
            return False
        if [child.value for child in fields["branches"].value] != ["main"]:
            return False
        if "paths" in fields and "paths-ignore" in fields:
            return False
        return all(scalar_list(fields[key]) for key in ("paths", "paths-ignore") if key in fields)
    if event == "schedule":
        return (isinstance(config, yaml.SequenceNode) and bool(config.value)
                and all((entry := keys_of(item, {"cron"})) is not None and "cron" in entry
                        and string_scalar(entry["cron"]) and cron_ok(entry["cron"].value)
                        for item in config.value))
    if event == "workflow_dispatch":
        if empty(config):
            return True
        fields = keys_of(config, {"inputs"})
        if fields is None or "inputs" not in fields or not isinstance(fields["inputs"], yaml.MappingNode):
            return False
        inputs = mapping(fields["inputs"], "workflow_dispatch.inputs")
        for definition in inputs.values():
            definition_fields = keys_of(definition, WORKFLOW_INPUT_FIELDS)
            if definition_fields is None or "type" not in definition_fields:
                return False
            input_type = definition_fields["type"]
            if not string_scalar(input_type) or input_type.value not in WORKFLOW_INPUT_TYPES:
                return False
            description = definition_fields.get("description")
            if description is not None and not string_scalar(description):
                return False
            required = definition_fields.get("required")
            if required is not None and not bool_scalar(required):
                return False
            default = definition_fields.get("default")
            if default is not None and not default_scalar(default):
                return False
            options = definition_fields.get("options")
            if input_type.value == "choice" and (
                    not isinstance(options, yaml.SequenceNode) or not options.value
                    or not all(string_scalar(option) for option in options.value)):
                return False
            if options is not None and input_type.value != "choice":
                return False
        return True
    if event == "repository_dispatch":
        if empty(config):
            return True
        fields = keys_of(config, {"types"})
        return fields is not None and "types" in fields and scalar_list(fields["types"])
    if event == "workflow_run":
        fields = keys_of(config, {"workflows", "types", "branches", "branches-ignore"})
        if fields is not None and "branches" in fields and "branches-ignore" in fields:
            return False
        return (fields is not None and scalar_list(fields.get("workflows"))
                and all(scalar_list(fields[key]) for key in ("types", "branches", "branches-ignore")
                        if key in fields)
                and ("types" not in fields
                     or {child.value for child in fields["types"].value} <= WORKFLOW_RUN_TYPES))
    return False


def trigger_problems(on) -> tuple[list[str], bool]:
    """Problems with the workflow's triggers, and whether a dispatch can start it.

    Only the mapping form is accepted, with at least one event, each allowed
    and configured in a shape Actions accepts. Anything else fails closed.
    """
    if not isinstance(on, yaml.MappingNode) or not on.value:
        return ["`on:` must be a non-empty mapping of events"], True
    events = mapping(on, "on")
    problems = [f"starts on {event}" for event in sorted(set(events) - ALLOWED_EVENTS)]
    for event in sorted(set(events) & ALLOWED_EVENTS):
        if not event_shape_ok(event, events[event]):
            if event == "push":
                problems.append("push must be limited to branches: [main]")
            else:
                problems.append(f"{event} has an unsupported configuration")
    return problems, "workflow_dispatch" in events


def analyze(text: str) -> tuple[dict[str, tuple[bool, str | None, bool]], list[str], bool]:
    """Each job's (reads the key, environment, calls a reusable workflow), the
    workflow's trigger problems, and whether a dispatch can start it."""
    if yaml is None:
        raise WorkflowError("PyYAML is required")
    root = mapping(yaml.compose(text, Loader=yaml.BaseLoader), "workflow")
    if "jobs" not in root or "on" not in root:
        raise WorkflowError("workflow needs on and jobs")
    outside = any(node_reads_key(value) for key, value in root.items() if key != "jobs")
    job_map = mapping(root["jobs"], "jobs")
    if not job_map:
        raise WorkflowError("jobs must be a non-empty mapping")
    jobs = {}
    for name, body in job_map.items():
        fields = mapping(body, f"job {name}")
        inherit = isinstance(fields.get("secrets"), yaml.ScalarNode) and fields["secrets"].value == "inherit"
        steps = fields.get("steps")
        step_ifs = [mapping(step, f"job {name} step").get("if")
                    for step in (steps.value if isinstance(steps, yaml.SequenceNode) else [])]
        reads = (outside or inherit or node_reads_key(body) or condition_reads_key(fields.get("if"))
                 or any(condition_reads_key(node) for node in step_ifs))
        jobs[name] = (reads, environment(fields.get("environment")), "uses" in fields)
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
    if not workflows:
        raise WorkflowError("no workflows to check; an empty inventory is an error, not a pass")
    found = []
    seen_pending = set()
    for workflow, text in sorted(workflows.items()):
        jobs, triggers, dispatch = analyze(text)
        for job, (reads, env, caller) in jobs.items():
            if caller and env is not None:
                found.append(f"{workflow}:{job}: calls a reusable workflow, which cannot bind an environment")
            declared = not caller and env is not None and env.lower() == ENVIRONMENT
            refs = ANY_REF if dispatch else MAIN_REFS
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


def tree(root: Path = WORKFLOWS) -> dict[str, str]:
    if not root.is_dir():
        raise WorkflowError(f"{root} is not a directory; the workflow inventory is missing")
    found = {path.name: path.read_text(encoding="utf-8")
             for pattern in ("*.yml", "*.yaml") for path in sorted(root.glob(pattern))}
    if not found:
        raise WorkflowError(f"{root} holds no workflows")
    return found


BASE_REF = "refs/remotes/origin/main"
SELF = "scripts/test_app_key_environment.py"


def parse_pending(source: str) -> dict[tuple[str, str], str]:
    """PENDING from a copy of this file, read as a literal without running it."""
    states = {"ANY_REF": ANY_REF, "MAIN_REFS": MAIN_REFS}
    found = None
    for node in ast.parse(source).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "PENDING"):
            if found is not None or not isinstance(node.value, ast.Dict):
                raise WorkflowError("the base PENDING is not a single dict literal")
            found = {}
            for key, value in zip(node.value.keys, node.value.values):
                if not (isinstance(key, ast.Tuple) and all(isinstance(part, ast.Constant)
                                                           and isinstance(part.value, str) for part in key.elts)):
                    raise WorkflowError("a base PENDING key is not a tuple of strings")
                if not (isinstance(value, ast.Name) and value.id in states):
                    raise WorkflowError("a base PENDING value is not ANY_REF or MAIN_REFS")
                found[tuple(part.value for part in key.elts)] = states[value.id]
    if found is None:
        raise WorkflowError("the base copy defines no PENDING")
    check_pending(found)
    return found


def base_pending(ref: str = BASE_REF, root: Path = ROOT) -> dict[tuple[str, str], str] | None:
    """The approved PENDING on ref, or None when ref's tree has no copy of this file.

    Absence is read from a successful listing of ref's tree; a failed listing
    or an unreadable file is an error, never "no baseline".
    """
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    resolved = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if resolved.returncode != 0:
        raise WorkflowError(f"cannot resolve {ref}; the approved baseline is unavailable")
    commit = resolved.stdout.strip()
    listed = git("ls-tree", "-r", "--full-tree", "-z", commit, "--", SELF)
    if listed.returncode != 0:
        raise WorkflowError(f"cannot list {ref}'s tree: {listed.stderr.strip()}")
    entries = [entry for entry in listed.stdout.split("\0") if entry]
    if not entries:
        return None
    if len(entries) != 1 or not entries[0].endswith(f"\t{SELF}") or " blob " not in entries[0]:
        raise WorkflowError(f"unexpected tree entry for {SELF} on {ref}: {entries!r}")
    blob = entries[0].split()[2]
    shown = git("cat-file", "blob", blob)
    if shown.returncode != 0:
        raise WorkflowError(f"cannot read {SELF} on {ref}: {shown.stderr.strip()}")
    return parse_pending(shown.stdout)


def baseline_problems(pending: dict[tuple[str, str], str], base: dict[tuple[str, str], str] | None) -> list[str]:
    if base is None:
        return []
    found = [f"{workflow}:{job}: adds a PENDING entry main does not have; adding one is a rule change"
             for workflow, job in sorted(set(pending) - set(base))]
    found.extend(f"{workflow}:{job}: widens PENDING from {MAIN_REFS!r} to {ANY_REF!r}"
                 for (workflow, job), refs in sorted(pending.items())
                 if base.get((workflow, job)) == MAIN_REFS and refs == ANY_REF)
    return found


def gate(workflows: dict[str, str], pending: dict[tuple[str, str], str],
         base: dict[tuple[str, str], str] | None) -> list[str]:
    return violations(workflows, pending) + baseline_problems(pending, base)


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
        self.assertEqual(gate(tree(), PENDING, base_pending()), [])

    def test_the_baseline_is_bound_to_main(self) -> None:
        key = "${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"
        old = workflow(reader(key))
        base = {("w.yml", "bad"): MAIN_REFS}
        # A new unprotected reader submitted with its own new PENDING entry.
        added = old + reader(key).replace("bad:", "new:")
        candidate = {**base, ("w.yml", "new"): ANY_REF}
        self.assertEqual(violations({"w.yml": added}, candidate), ["w.yml:bad: PENDING records 'main refs only' but it runs on 'any ref (dispatch)'"])
        problems = gate({"w.yml": added}, candidate, base)
        self.assertIn("w.yml:new: adds a PENDING entry main does not have; adding one is a rule change", problems)
        # Widening an existing entry, and narrowing or removing one.
        self.assertEqual(baseline_problems({("w.yml", "bad"): ANY_REF}, base),
                         ["w.yml:bad: widens PENDING from 'main refs only' to 'any ref (dispatch)'"])
        self.assertEqual(baseline_problems({("w.yml", "bad"): MAIN_REFS}, {("w.yml", "bad"): ANY_REF}), [])
        self.assertEqual(baseline_problems({}, base), [])
        # Main without this file: the change adding it introduces the baseline.
        self.assertEqual(baseline_problems(candidate, None), [])

    def test_the_base_copy_is_read_without_running_it(self) -> None:
        good = 'ANY_REF = "x"\nPENDING = {\n    ("a.yml", "b"): ANY_REF,\n    ("c.yml", "d"): MAIN_REFS,\n}\n'
        self.assertEqual(parse_pending(good), {("a.yml", "b"): ANY_REF, ("c.yml", "d"): MAIN_REFS})
        for bad in ("X = 1\n", "PENDING = dict()\n", "PENDING = {('a.yml', 'b'): 'any'}\n",
                    "PENDING = {('a.yml', f()): ANY_REF}\n", "PENDING = {('*.yml', 'b'): ANY_REF}\n",
                    "PENDING = {}\nPENDING = {}\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(WorkflowError):
                    parse_pending(bad)
        with self.assertRaises(WorkflowError):
            base_pending("refs/heads/no-such-branch-for-this-test")
        # Control: the live base resolves (None until main carries this file).
        live = base_pending()
        self.assertTrue(live is None or set(PENDING) <= set(live))

    def test_this_copy_can_become_the_base(self) -> None:
        self.assertEqual(parse_pending(Path(__file__).read_text(encoding="utf-8")), PENDING)

    def test_malformed_environments_are_errors(self) -> None:
        for env in ("\n      name: app-key\n      url: [x]\n", "\n      name: app-key\n      other: x\n",
                    "\n      name: [app-key]\n", "\n      url: https://x\n", " [app-key]\n",
                    "\n      name:\n        a: b\n", "\n      name: app-key\n      url: !!int 3\n"):
            body = f"  bad:\n    environment:{env}    runs-on: x\n    steps:\n      - run: echo ${{{{ secrets.SHIPYARD_APP_PRIVATE_KEY }}}}\n"
            with self.subTest(env=env):
                with self.assertRaises(WorkflowError):
                    violations({"w.yml": workflow(body)}, {})

    def test_the_base_copy_is_located_strictly(self) -> None:
        def git(repo: Path, *args: str) -> str:
            return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                                  env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                                       "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ.get("PATH", ""),
                                       "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"}).stdout.strip()
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            git(repo, "init", "-q")
            (repo / "README").write_text("x\n")
            git(repo, "add", "README")
            git(repo, "commit", "-q", "-m", "absent")
            git(repo, "tag", "absent")
            (repo / "scripts").mkdir()
            (repo / SELF).write_text('PENDING = {("a.yml", "b"): ANY_REF}\n')
            git(repo, "add", SELF)
            git(repo, "commit", "-q", "-m", "present")
            git(repo, "tag", "present")
            present_commit = git(repo, "rev-parse", "present")
            git(repo, "tag", "origin/main", "absent")
            git(repo, "update-ref", "refs/remotes/origin/main", present_commit)
            self.assertIsNone(base_pending("absent", repo))
            self.assertEqual(base_pending("present", repo), {("a.yml", "b"): ANY_REF})
            # The default ref is the remote-tracking main, not whatever a bare
            # `origin/main` resolves to: a tag of that name (here at the commit
            # without the file) must not stand in for the approved baseline.
            self.assertEqual(base_pending(root=repo), {("a.yml", "b"): ANY_REF})
            self.assertEqual(base_pending("refs/remotes/origin/main", repo), {("a.yml", "b"): ANY_REF})
            with self.assertRaises(WorkflowError):
                base_pending("no-such-ref", repo)
            # An unreadable blob is an error, not absence.
            blob = git(repo, "rev-parse", f"present:{SELF}")
            (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
            with self.assertRaises(WorkflowError):
                base_pending("present", repo)
            # So is an unreadable tree.
            tree_id = git(repo, "rev-parse", "present:scripts")
            (repo / ".git" / "objects" / tree_id[:2] / tree_id[2:]).unlink()
            with self.assertRaises(WorkflowError):
                base_pending("present", repo)

    def test_reusable_workflow_callers_cannot_bind_the_environment(self) -> None:
        for secrets in ("inherit", "\n      k: ${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"):
            caller = f"  bad:\n    environment: app-key\n    uses: ./.github/workflows/x.yml\n    secrets: {secrets}\n"
            with self.subTest(secrets=secrets):
                found = violations({"w.yml": workflow(caller)}, {})
                self.assertIn("w.yml:bad: calls a reusable workflow, which cannot bind an environment", found)
                self.assertIn(f"w.yml:bad: reads {KEY} without environment: {ENVIRONMENT}", found)
        plain = "  bad:\n    environment: app-key\n    uses: ./.github/workflows/x.yml\n"
        self.assertEqual(violations({"w.yml": workflow(plain)}, {}),
                         ["w.yml:bad: calls a reusable workflow, which cannot bind an environment"])

    def test_the_inventory_must_exist(self) -> None:
        with self.assertRaises(WorkflowError):
            violations({}, {})
        with self.assertRaises(WorkflowError):
            violations({"w.yml": "on:\n  workflow_dispatch:\njobs: {}\n"}, {})
        with self.assertRaises(WorkflowError):
            tree(ROOT / "no-such-directory")
        with tempfile.TemporaryDirectory() as empty_dir:
            with self.assertRaises(WorkflowError):
                tree(Path(empty_dir))
        # Zero readers in a non-empty inventory passes.
        self.assertEqual(violations({"w.yml": workflow(reader("echo"))}, {}), [])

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

    def test_unterminated_and_escaped_literals_fail_closed(self) -> None:
        key = "secrets.SHIPYARD_APP_PRIVATE_KEY"
        for name, read in (
            ("an unterminated literal before the key", "${{ 'abc && " + key + " }}"),
            ("an unterminated literal after a closed one", "${{ 'a' == 'b && " + key + " }}"),
            ("an unterminated literal with no key at all", "${{ 'abc }}"),
            ("an escaped quote that leaves the literal open", "${{ 'it''s && " + key + " }}"),
            ("an unterminated literal inside format", "${{ format('{0}, " + key + ") }}"),
            ("an unterminated literal before a later expression", "${{ 'abc }} ${{ " + key + " }}"),
        ):
            with self.subTest(name):
                self.assertBad(workflow(reader(read)))
        for name, read in (
            ("a doubled quote stays inside the literal", "${{ 'it''s secrets.SHIPYARD_APP_PRIVATE_KEY' }}"),
            ("a nested expression opener is only text", "${{ '${{ secrets.SHIPYARD_APP_PRIVATE_KEY' }}"),
            ("a quoted brace in format is only text", "${{ format('{{0}}', 'secrets.SHIPYARD_APP_PRIVATE_KEY') }}"),
        ):
            with self.subTest(name):
                self.assertEqual(violations({"w.yml": workflow(reader(read))}, {}), [], read)
        with self.subTest("a nested expression opener does not hide a real read after it"):
            self.assertBad(workflow(reader("${{ format('${{', secrets.SHIPYARD_APP_PRIVATE_KEY) }}")))
        with self.subTest("a quoted brace pair before the real read"):
            self.assertBad(workflow(reader("${{ format('{0}}}', secrets.SHIPYARD_APP_PRIVATE_KEY) }}")))
        with self.subTest("an unterminated literal in a condition"):
            self.assertBad(workflow("  bad:\n    if: github.ref == 'x && secrets.SHIPYARD_APP_PRIVATE_KEY\n    runs-on: x\n    steps:\n      - run: echo\n"))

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
        # A fixture, so this holds after the last live reader migrates.
        pending_reader = workflow(reader("${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"))
        self.assertTrue(violations({"w.yml": pending_reader}, {}))
        self.assertEqual(violations({"w.yml": pending_reader}, {("w.yml", "bad"): ANY_REF}), [])
        for missing in (None, set(), [], "PENDING"):
            with self.subTest(missing=type(missing).__name__):
                with self.assertRaises(WorkflowError):
                    violations({"w.yml": pending_reader}, missing)

    def test_the_baseline_can_reach_zero(self) -> None:
        migrated = workflow(SAFE + SAFE.replace("safe:", "other:"))
        self.assertEqual(violations({"w.yml": migrated}, {}), [])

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

    def test_only_the_environment_makes_a_dispatch_main_only(self) -> None:
        key = "${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}"
        for condition in ("github.ref == 'refs/heads/main'", "${{ github.ref == 'refs/heads/main' }}",
                          "always() && github.ref == 'refs/heads/main'"):
            guarded = workflow(f"  bad:\n    if: {condition}\n    runs-on: x\n    steps:\n      - run: echo {key}\n")
            with self.subTest(condition=condition):
                # A guard-only dispatch job is unprotected: listed, it is any-ref; unlisted, it fails.
                self.assertEqual(violations({"w.yml": guarded}, {("w.yml", "bad"): ANY_REF}), [])
                self.assertTrue(violations({"w.yml": guarded}, {("w.yml", "bad"): MAIN_REFS}))
                self.assertTrue(violations({"w.yml": guarded}, {}))
        self.assertEqual(violations({"w.yml": workflow(SAFE)}, {}), [])
        scheduled = workflow(reader(key), on="on:\n  schedule:\n    - cron: '0 0 * * *'\n")
        self.assertEqual(violations({"w.yml": scheduled}, {("w.yml", "bad"): MAIN_REFS}), [])
        self.assertTrue(violations({"w.yml": scheduled}, {("w.yml", "bad"): ANY_REF}))

    def test_malformed_triggers_fail_closed(self) -> None:
        for on in ("on:\n", "on: {}\n", "on: []\n", "on: push\n", "on: [push]\n", "on: workflow_dispatch\n",
                   "on:\n  push:\n", "on:\n  push:\n    branches: main\n", "on:\n  push:\n    branches: []\n",
                   "on:\n  push:\n    branches: [main]\n    paths: x\n",
                   "on:\n  schedule:\n", "on:\n  schedule: []\n", "on:\n  schedule:\n    - cron: ''\n",
                   "on:\n  schedule:\n    - cron: '0 0 * * *'\n      at: x\n", "on:\n  schedule: '0 0 * * *'\n",
                   "on:\n  workflow_dispatch: x\n", "on:\n  workflow_dispatch:\n    inputs: x\n",
                   "on:\n  workflow_dispatch:\n    branches: [main]\n",
                   "on:\n  repository_dispatch:\n    types: []\n", "on:\n  repository_dispatch:\n    other: [a]\n",
                   "on:\n  workflow_dispatch: \"null\"\n", "on:\n  repository_dispatch: \"~\"\n",
                   "on:\n  workflow_run:\n", "on:\n  workflow_run:\n    types: [completed]\n",
                   "on:\n  workflow_run:\n    workflows: x\n",
                   "on:\n  push:\n    branches: [main]\n    paths: [a]\n    paths-ignore: [b]\n",
                   "on:\n  workflow_run:\n    workflows: [A]\n    branches: [main]\n    branches-ignore: [b]\n",
                   "on:\n  schedule:\n    - cron: daily\n", "on:\n  schedule:\n    - cron: '0 0 * *'\n",
                   "on:\n  schedule:\n    - cron: '0 0 * * * *'\n", "on:\n  schedule:\n    - cron: '0 0 * * $(x)'\n",
                   *(f"on:\n  schedule:\n    - cron: '{cron}'\n" for cron in (
                       "60 0 * * *", "0 24 * * *", "0 0 0 * *", "0 0 32 * *", "0 0 * 13 *", "0 0 * 0 *",
                       "0 0 * * 7", "0 0 * FOO *", "0 0 * * MON-FOO", "*/0 0 * * *", "5-1 0 * * *",
                       "0,,5 0 * * *", "0 0 * * SUN/x")),
                   "on:\n  workflow_run:\n    workflows: [A]\n    types: [completed, finished]\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a: x\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a: [x]\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        description: missing type\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: float\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        unsupported: x\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!bool [true]\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!bool {x: true}\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!bool yes\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!int 1\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!null true\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !custom true\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: [x]\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: {x: y}\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: number\n        default: !!int abc\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: number\n        default: !!float 1.2.3\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        default: !!bool maybe\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: !!binary eA==\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: !custom x\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        description: !!int 5\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: choice\n        options: [!!int 1]\n",
                   "on:\n  push:\n    branches: [!!bool main]\n",
                   "on:\n  push:\n    branches: [!!null main]\n",
                   "on:\n  push:\n    branches: [main]\n    paths: [!!int 1]\n",
                   "on:\n  schedule:\n    - cron: !!int 5\n",
                   "on:\n  schedule:\n    - cron: !!binary 'MCAwICogKiAq'\n",
                   "on:\n  schedule:\n    - cron: !custom '0 0 * * *'\n",
                   "on:\n  schedule:\n    - cron: ['0 0 * * *']\n",
                   "on:\n  repository_dispatch:\n    types: [!!int 1]\n",
                   "on:\n  workflow_run:\n    workflows: [!!bool A]\n",
                   "on:\n  workflow_run:\n    workflows: [A]\n    types: [!!null completed]\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: choice\n        options: x\n"):
            with self.subTest(on=on):
                self.assertBad(workflow(SAFE, on=on), job="safe")
        duplicate = "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        type: choice\n"
        with self.assertRaises(WorkflowError):
            violations({"w.yml": workflow(SAFE, on=duplicate)}, {})
        for on in ("on:\n  workflow_dispatch:\n", "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n",
                   "on:\n  repository_dispatch:\n", "on:\n  repository_dispatch:\n    types: [a]\n",
                   "on:\n  push:\n    branches: [main]\n    paths: ['a/**']\n",
                   "on:\n  workflow_run:\n    workflows: [A]\n    types: [completed]\n",
                   "on:\n  schedule:\n    - cron: '41 */6 * * *'\n    - cron: '0 0 1-5 JAN,FEB MON'\n",
                   "on:\n  schedule:\n    - cron: '*/15 0-23/2 1,15,31 jan-dec SUN-SAT'\n    - cron: '59 23 31 12 6'\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: true\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        required: !!bool false\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: x\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: string\n        default: !!str 5\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: number\n        default: !!int 3\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: number\n        default: !!float -1.5e3\n",
                   "on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: boolean\n        default: !!bool true\n",
                   "on:\n  schedule:\n    - cron: !!str '0 0 * * *'\n",
                   "on:\n  workflow_run:\n    workflows: [A]\n    types: [completed, requested, in_progress]\n"):
            with self.subTest(ok=on):
                self.assertEqual(violations({"w.yml": workflow(SAFE, on=on)}, {}), [])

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


def pull_request_workflows_granting_statuses(directory: Path) -> list[str]:
    """Find PR jobs that can write statuses, including repository defaults.

    An omitted permission block can inherit a repository's write default.
    Explicit job permissions replace workflow permissions, not merge with them.
    """
    if yaml is None:
        raise WorkflowError("PyYAML is required")

    def grants(node) -> bool:
        if node is None:
            return True
        if isinstance(node, yaml.ScalarNode):
            if node.value not in ("read-all", "write-all"):
                raise WorkflowError("invalid permissions scalar")
            return node.value == "write-all"
        permissions = mapping(node, "permissions")
        for value in permissions.values():
            if not isinstance(value, yaml.ScalarNode) or value.value not in ("read", "write", "none"):
                raise WorkflowError("invalid permission level")
        return "statuses" in permissions and permissions["statuses"].value == "write"

    found = []
    for path in sorted(p for p in directory.iterdir() if p.suffix in (".yml", ".yaml")):
        root = mapping(yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader), "workflow")
        on = root.get("on")
        if isinstance(on, yaml.ScalarNode):
            events = [on.value]
        elif isinstance(on, yaml.SequenceNode):
            if not all(isinstance(event, yaml.ScalarNode) for event in on.value):
                raise WorkflowError("invalid trigger list")
            events = [event.value for event in on.value]
        else:
            events = mapping(on, "on")
        if "pull_request" not in events:
            continue
        inherited = grants(root.get("permissions"))
        jobs = mapping(root["jobs"], "jobs") if "jobs" in root else {}
        effective = []
        for name, node in jobs.items():
            job = mapping(node, f"job {name}")
            effective.append(grants(job["permissions"]) if "permissions" in job else inherited)
        if (any(effective) if jobs else inherited):
            found.append(path.name)
    return found


class PullRequestStatusPermissions(unittest.TestCase):
    def test_no_pull_request_workflow_may_write_statuses(self):
        self.assertEqual(pull_request_workflows_granting_statuses(WORKFLOWS), [])

    def test_status_lint_rejects_parsed_grants_and_inherited_defaults(self):
        triggers = ("on: pull_request", "'on': [push, pull_request]",
                    "on: {pull_request: {types: [opened]}}", "on:\n  pull_request:\n    types: [opened]")
        grants = ("permissions: {statuses: write}", "permissions: write-all",
                  "permissions:\n  statuses: write", "",
                  "permissions: read-all\njobs: {a: {permissions: {statuses: write}}}",
                  "permissions: {}\njobs: {a: {permissions: write-all}}",
                  "permissions: write-all\njobs: {a: {runs-on: ubuntu-latest}}",
                  "jobs: {a: {runs-on: ubuntu-latest}}")
        for suffix in ("yml", "yaml"):
            for trigger in triggers:
                for grant in grants:
                    with self.subTest(suffix=suffix, trigger=trigger, grant=grant), tempfile.TemporaryDirectory() as tmp:
                        name = f"w.{suffix}"
                        Path(tmp, name).write_text(trigger + "\n" + grant + "\n")
                        self.assertEqual(pull_request_workflows_granting_statuses(Path(tmp)), [name])

    def test_status_lint_allows_explicit_read_permissions_and_trusted_events(self):
        forms = ("on:\n  pull_request:\n\npermissions:\n  statuses: write\njobs:\n  a:\n    permissions: read-all",
                 "on: pull_request_target\npermissions: write-all",
                 "on: [push, merge_group]\npermissions: {statuses: write}",
                 "on: pull_request\npermissions: read-all",
                 "on: pull_request\npermissions: {}",
                 "on: pull_request\npermissions: {contents: write}",
                 "on: pull_request\npermissions: {statuses: none}",
                 "on: pull_request\npermissions: {statuses: read}",
                 "on: pull_request\npermissions: write-all\njobs: {a: {permissions: {}}}",
                 "on: pull_request\njobs: {a: {permissions: read-all}}",
                 "on: pull_request\npermissions: {}\njobs: {a: {steps: [{run: 'echo statuses: write'}]}}")
        for suffix in ("yml", "yaml"):
            for text in forms:
                with self.subTest(suffix=suffix, text=text), tempfile.TemporaryDirectory() as tmp:
                    Path(tmp, f"w.{suffix}").write_text(text + "\n")
                    self.assertEqual(pull_request_workflows_granting_statuses(Path(tmp)), [])

    def test_status_lint_rejects_ambiguous_permissions(self):
        for text in ("on: pull_request\npermissions: {statuses: write, statuses: read}",
                     "on: pull_request\npermissions: invalid",
                     "on: pull_request\npermissions: {statuses: invalid}"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "w.yml").write_text(text + "\n")
                with self.assertRaises(WorkflowError):
                    pull_request_workflows_granting_statuses(Path(tmp))


if __name__ == "__main__":
    unittest.main()
