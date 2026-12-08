#!/usr/bin/env python3
from __future__ import annotations
import importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock
P=Path(__file__).with_name("readme_exec.py"); S=importlib.util.spec_from_file_location("r",P)
assert S and S.loader
r=importlib.util.module_from_spec(S); S.loader.exec_module(r)
class Tests(unittest.TestCase):
    def temp(self,text):
        path=Path(tempfile.mkdtemp())/"README.md"; path.write_text(text); return path
    def test_repository_readme(self):
        blocks=r.parse(r.README)
        self.assertEqual([b["id"] for b in blocks if b.get("profile")=="clean-release"],
                         ["release-prerequisites","release-install-create-run"])
        workflow=(r.ROOT/".github/workflows/readme-quick-start.yml").read_text()
        self.assertIn("  attestations: read\n",workflow)
        self.assertIn("  contents: read\n",workflow)
        self.assertIn(
            "if: (github.event_name == 'pull_request' || github.event_name == 'merge_group') && "
            "steps.classify.outputs.unaffected != 'true'\n"
            "        run: |\n"
            "          python3 scripts/test_readme_exec.py\n"
            "          python3 scripts/readme_exec.py --lint",
            workflow,
        )
        trusted_expression = (
            "github.event_name != 'pull_request' && "
            "github.event_name != 'merge_group' && "
            "github.ref == 'refs/heads/main'"
        )
        self.assertEqual(workflow.count(trusted_expression), 2)
        secret_position = workflow.index(
            "secrets.VELLUM_CANONICAL_READ_TOKEN || github.token"
        )
        self.assertLess(workflow.index(trusted_expression), secret_position)
        pull_request_step = workflow[
            workflow.index("Validate the README release contract without credentials"):
            workflow.index("Refuse authenticated execution outside trusted main")
        ]
        self.assertNotIn("VELLUM_CANONICAL_READ_TOKEN", pull_request_step)
    def test_unclassified_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"every sh"):
            r.parse(self.temp("```sh\ntrue\n```\n"))
    def test_non_adjacent_marker_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"every sh"):
            r.parse(self.temp("<!-- readme-exec: id=x manual=requires-user-supplied-export -->\ntext\n```sh\ntrue\n```\n"))
    def test_profile_xor_manual(self):
        with self.assertRaisesRegex(r.Error,"exactly one"):
            r.parse(self.temp("<!-- readme-exec: id=x profile=p manual=requires-user-supplied-export -->\n```sh\ntrue\n```\n"))
    def test_arbitrary_manual_reason_fails_closed(self):
        with self.assertRaisesRegex(r.Error,"unknown manual reason"):
            r.parse(self.temp("<!-- readme-exec: id=x manual=whatever -->\n```sh\ntrue\n```\n"))
    def test_auth_required(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"","GITHUB_TOKEN":""}):
            with self.assertRaisesRegex(r.Error,"requires"):
                r.execute([{"id":"x","profile":"p","language":"sh","command":"true"}],"p",Path(d))
    def test_evidence_and_failure(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"x"}):
            path=Path(d); code=r.execute([{"id":"x","profile":"p","language":"sh",
                "command":"printf output; exit 7"}],"p",path)
            self.assertEqual(code,1)
            self.assertIn("output",(path/"transcript.log").read_text())
            self.assertIn('"exitCode": 7',(path/"timings.json").read_text())
            self.assertTrue((path/"environment.json").is_file())
    def test_manual_annotations_are_retained(self):
        blocks=[
            {"id":"x","profile":"p","language":"sh","command":"true"},
            {"id":"y","manual":"requires-user-supplied-export",
             "language":"sh","command":"false"},
        ]
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ,{"GH_TOKEN":"x"}):
            path=Path(d)
            self.assertEqual(r.execute(blocks,"p",path),0)
            evidence=(path/"timings.json").read_text()
            self.assertIn('"manualBlockCount": 1',evidence)
            self.assertIn('"requires-user-supplied-export"',evidence)
    def run_quick_start(self, *, tag, verify_ok, shell):
        """Run the README install block against a stub gh and vellum.

        The stub download writes an install.sh that records that it ran.
        """
        block=next(b for b in r.parse(r.README) if b["id"]=="release-install-create-run")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); bin_dir=root/"bin"; bin_dir.mkdir(); marker=root/"installer-ran"
            calls=root/"gh-calls"
            (bin_dir/"gh").write_text(
                "#!/bin/sh\n"
                f"echo \"$*\" >> '{calls}'\n"
                "case \"$1 $2\" in\n"
                f"  'release list') printf '%s\\n' '{tag}' ;;\n"
                "  'release download')\n"
                "    while [ $# -gt 0 ]; do [ \"$1\" = --dir ] && dir=$2; shift; done\n"
                f"    printf 'touch %s\\n' '{marker}' > \"$dir/install.sh\" ;;\n"
                f"  'release verify-asset') exit {0 if verify_ok else 1} ;;\n"
                "  *) exit 2 ;;\n"
                "esac\n")
            (bin_dir/"vellum").write_text(
                "#!/bin/sh\n[ \"$1\" = create ] && mkdir -p \"$4\"\nexit 0\n")
            for name in ("gh","vellum"): (bin_dir/name).chmod(0o755)
            env={"PATH":f"{bin_dir}:/usr/bin:/bin","HOME":str(root),"TMPDIR":str(root)}
            args=["bash","-euo","pipefail","-c",block["command"]] if shell=="exec" else ["bash","-c",block["command"]]
            run=subprocess.run(args,cwd=root,env=env,capture_output=True,text=True)
            return run.returncode, marker.exists(), calls.read_text() if calls.exists() else ""
    def test_quick_start_installs_after_verification(self):
        for shell in ("exec","interactive"):
            with self.subTest(shell=shell):
                code,ran,calls=self.run_quick_start(tag="v9.9.9",verify_ok=True,shell=shell)
                self.assertEqual(code,0); self.assertTrue(ran)
                self.assertIn("release list --repo Generous-Corp/vellum --exclude-drafts",calls)
                self.assertIn("release download v9.9.9",calls)
    def test_failed_verification_never_runs_the_installer(self):
        for shell in ("exec","interactive"):
            with self.subTest(shell=shell):
                code,ran,_=self.run_quick_start(tag="v9.9.9",verify_ok=False,shell=shell)
                self.assertNotEqual(code,0); self.assertFalse(ran)
    def test_missing_tag_downloads_nothing(self):
        for shell in ("exec","interactive"):
            with self.subTest(shell=shell):
                code,ran,calls=self.run_quick_start(tag="",verify_ok=True,shell=shell)
                self.assertNotEqual(code,0); self.assertFalse(ran)
                self.assertNotIn("release download",calls)
if __name__=="__main__": unittest.main(verbosity=2)
