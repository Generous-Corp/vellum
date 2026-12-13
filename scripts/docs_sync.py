#!/usr/bin/env python3
"""Generate and verify the platform status table from checked-in YAML."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/status/capabilities.yaml"
TARGET = ROOT / "docs/status/platforms.md"
SCHEMA = "vellum.docs-status.v2"
WORKFLOWS = Path(".github/workflows")
# shipped: a published SDK. partial: depends on the installed SDK's capabilities.
# in progress: work is under way, whether or not CI builds it yet.
# planned: not started.
STATUSES = {"shipped", "partial", "in progress", "planned"}
# A row in one of these states names the CI check that shows it.
NEEDS_EVIDENCE = {"shipped", "partial"}
# A planned row has no work, so it has no check.
NO_EVIDENCE = {"planned"}
# Evidence names a declared job. The workflow-lint check covers Actions semantics.
EVIDENCE = re.compile(r"(?P<workflow>[a-z0-9-]+\.yml):(?P<job>[A-Za-z0-9_-]+)\Z")
CELL_FORBIDDEN = re.compile(r"[|\r\n]")
START = "<!-- docs-sync: capabilities:start -->"
END = "<!-- docs-sync: capabilities:end -->"
IDENTIFIER = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


class Error(ValueError):
    pass


def workflow_jobs(root: Path, workflow: str) -> set[str]:
    try:
        text = (root / WORKFLOWS / workflow).read_text(encoding="utf-8")
    except OSError as error:
        raise Error(f"evidence workflow {workflow} cannot be read: {error}") from error
    # Psych's syntax tree preserves duplicate keys for validation before lookup.
    parser = r"""
      STRING_TAG = "tag:yaml.org,2002:str"
      SCANNER = Psych::ScalarScanner.new(Psych::ClassLoader::Restricted.new([], []))
      WORKFLOW_PATH = %r{\.github/workflows/[^/\s@]+\.ya?ml}
      REUSABLE = %r{\A(?:\./#{WORKFLOW_PATH}|[\w.-]+/[\w.-]+/#{WORKFLOW_PATH}@[^\s@]+)\z}

      def mapping_entries(node)
        node.children.each_slice(2).each_with_object({}) do |(key, value), entries|
          abort "expected a scalar mapping key at line #{key.start_line + 1}" unless key.scalar?
          abort "duplicate key #{key.value.inspect} at line #{key.start_line + 1}" if entries.key?(key.value)
          entries[key.value] = value
        end
      end

      def nonempty_string?(node)
        return false unless node.is_a?(Psych::Nodes::Scalar) && !node.value.strip.empty?
        return node.tag == STRING_TAG if node.tag
        !node.plain || SCANNER.tokenize(node.value).is_a?(String)
      rescue Psych::DisallowedClass
        false
      end

      def runner_labels?(node, resolve)
        node = resolve.call(node)
        return nonempty_string?(node) unless node.is_a?(Psych::Nodes::Sequence)
        !node.children.empty? && node.children.all? { |label| nonempty_string?(resolve.call(label)) }
      end

      def runner_declaration?(node, mappings, resolve)
        node = resolve.call(node)
        entries = mappings[node]
        return runner_labels?(node, resolve) unless entries
        !entries.empty? && entries.all? do |key, value|
          case key
          when "group" then nonempty_string?(resolve.call(value))
          when "labels" then runner_labels?(value, resolve)
          else false
          end
        end
      end

      documents = YAML.parse_stream(STDIN.read).children
      abort "expected a single YAML document" unless documents.length == 1
      root = documents.first.root
      abort "expected a workflow mapping" unless root.is_a?(Psych::Nodes::Mapping)
      mappings = root.grep(Psych::Nodes::Mapping).to_h { |node| [node, mapping_entries(node)] }
      anchors = {}
      alias_targets = {}
      root.each do |node|
        if node.is_a?(Psych::Nodes::Alias)
          alias_targets[node] = anchors.fetch(node.anchor) do
            abort "unknown alias #{node.anchor.inspect} at line #{node.start_line + 1}"
          end
        elsif node.respond_to?(:anchor) && node.anchor
          anchors[node.anchor] = node
        end
      end
      resolve = ->(node) { alias_targets.fetch(node, node) }
      jobs = mappings[resolve.call(mappings.fetch(root)["jobs"])]
      abort "expected a jobs mapping" unless jobs
      jobs.each do |id, node|
        abort "invalid job id #{id.inspect}" unless id.match?(/\A[A-Za-z_][A-Za-z0-9_-]*\z/)
        job = mappings[resolve.call(node)]
        abort "expected job #{id.inspect} to be a mapping" unless job
        unless job.key?("runs-on") ^ job.key?("uses")
          abort "expected job #{id.inspect} to declare exactly one of runs-on or uses"
        end
        if job.key?("runs-on")
          unless runner_declaration?(job["runs-on"], mappings, resolve)
            abort "invalid runs-on declaration in job #{id.inspect}"
          end
          steps = resolve.call(job["steps"])
          unless steps.is_a?(Psych::Nodes::Sequence) && !steps.children.empty?
            abort "expected a nonempty steps sequence in job #{id.inspect}"
          end
          steps.children.each_with_index do |step, index|
            entry = mappings[resolve.call(step)] || {}
            actions = entry.keys & %w[run uses]
            unless actions.length == 1 && nonempty_string?(resolve.call(entry[actions.first]))
              abort "expected step #{index + 1} to be a mapping with one nonempty run or uses in job #{id.inspect}"
            end
          end
        else
          reference = resolve.call(job["uses"])
          unless nonempty_string?(reference) && REUSABLE.match?(reference.value)
            abort "invalid reusable workflow reference in job #{id.inspect}"
          end
        end
      end
      puts JSON.generate(jobs.keys)
    """
    try:
        result = subprocess.run(
            ["ruby", "-ryaml", "-rjson", "-e", parser], input=text,
            capture_output=True, text=True, check=True,
        )
    except OSError as error:
        raise Error(f"cannot run the Ruby YAML parser for {workflow}: {error}") from error
    except subprocess.CalledProcessError as error:
        raise Error(f"cannot read jobs in {workflow}: {error.stderr.strip()}") from error
    return {key for key in json.loads(result.stdout) if isinstance(key, str)}


def load(path: Path, root: Path = ROOT) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Error(f"cannot read YAML source {path}: {error}") from error
    if not isinstance(value, dict) or set(value) != {"schema", "rows"}:
        raise Error("status source must contain exactly schema and rows")
    if value["schema"] != SCHEMA or not isinstance(value["rows"], list):
        raise Error(f"status source must use {SCHEMA} with an array of rows")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(value["rows"]):
        context = f"rows[{index}]"
        if not isinstance(raw, dict) or set(raw) != {
            "id", "label", "status", "ships", "missing", "evidence",
        }:
            raise Error(f"{context} fields differ")
        identifier = raw["id"]
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise Error(f"{context}.id is invalid")
        if identifier in seen:
            raise Error(f"duplicate status id: {identifier}")
        seen.add(identifier)
        if raw["status"] not in STATUSES:
            raise Error(f"{context}.status is invalid")
        if not all(isinstance(raw[name], str) and raw[name].strip()
                   for name in ("label", "ships", "missing")):
            raise Error(f"{context} label, ships and missing must be non-empty")
        for name in ("label", "ships", "missing"):
            if CELL_FORBIDDEN.search(raw[name]):
                raise Error(f"{context}.{name} contains a pipe or line break")
        evidence = raw["evidence"]
        if (not isinstance(evidence, list)
                or not all(isinstance(item, str) and item.strip() for item in evidence)):
            raise Error(f"{context}.evidence must be an array of check names")
        if raw["status"] in NEEDS_EVIDENCE and not evidence:
            raise Error(f"{context}: {raw['status']} requires a named evidence check")
        if raw["status"] in NO_EVIDENCE and evidence:
            raise Error(f"{context}: {raw['status']} cannot name an evidence check")
        for item in evidence:
            match = EVIDENCE.fullmatch(item)
            if match is None:
                raise Error(f"{context}.evidence {item!r} is not <workflow>.yml:<job>")
            if match["job"] not in workflow_jobs(root, match["workflow"]):
                raise Error(f"{context}.evidence {item!r}: no such job in {match['workflow']}")
        rows.append(raw)
    if not rows:
        raise Error("status source must contain at least one row")
    return rows


def render(rows: list[dict[str, Any]], link_prefix: str = "../../") -> str:
    lines = [
        START,
        "| Platform | Status | What ships | Not yet | CI check |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        evidence = ", ".join(
            f"[`{job}`]({link_prefix}{WORKFLOWS.as_posix()}/{workflow})"
            for workflow, job in (item.split(":", 1) for item in row["evidence"])
        ) or ("none yet" if row["status"] == "in progress" else "none")
        lines.append(
            f"| {row['label']} | {row['status']} | {row['ships']} | "
            f"{row['missing']} | {evidence} |"
        )
    lines.append(END)
    return "\n".join(lines)


def replace(text: str, generated: str) -> str:
    if text.count(START) != 1 or text.count(END) != 1:
        raise Error("the status page must contain exactly one ordered docs-sync marker pair")
    start = text.index(START)
    end = text.index(END)
    if end <= start:
        raise Error("the status page docs-sync markers are reversed")
    return text[:start] + generated + text[end + len(END):]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--target", type=Path, default=TARGET)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    try:
        prefix = Path(os.path.relpath(ROOT, args.target.resolve().parent)).as_posix() + "/"
        generated = render(load(args.source), prefix)
        current = args.target.read_text(encoding="utf-8")
        expected = replace(current, generated)
        if args.check:
            if current != expected:
                raise Error(
                    "platform status table is stale; run "
                    "python3 scripts/docs_sync.py --write"
                )
            print(f"docs-sync: OK ({args.source})")
            return 0
        args.target.write_text(expected, encoding="utf-8")
        print(f"docs-sync: wrote {args.target}")
        return 0
    except (OSError, Error) as error:
        print(f"docs-sync: FAIL: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
