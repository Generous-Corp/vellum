"""Allowlisted offline commands for the immutable install.sh contract test."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

root = Path(os.environ["HOME"]).resolve()
name = Path(sys.argv[0]).name
args = sys.argv[1:]


def confined(value):
    path = Path(value).resolve()
    assert path != root and root in path.parents, value
    return path


def download(destination, asset):
    assert asset in {"SHA256SUMS", "install_core.py", "vellum-sdk-0.1.6-darwin-arm64.tar.gz"}
    confined(destination).write_bytes((root / "payload" / asset).read_bytes())


with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps([name, *args]) + "\n")
if name == "uname":
    assert args in (["-s"], ["-m"])
    print("Darwin" if args == ["-s"] else "arm64")
elif name == "sw_vers":
    assert args == ["-productVersion"]
    print("15.0")
elif name == "mktemp":
    assert args[0] == "-d" and len(args) == 2
    parent = confined(args[1]).parent
    print(tempfile.mkdtemp(prefix="vellum-release.", dir=parent))
elif name == "rm":
    assert len(args) == 2 and args[0] == "-rf"
    path = confined(args[1])
    assert path.name.startswith("vellum-release.")
    shutil.rmtree(path)
elif name == "sha256sum":
    assert len(args) == 1
    print(hashlib.sha256(confined(args[0]).read_bytes()).hexdigest(), args[0])
elif name == "gh":
    assert os.environ["GH_HOST"] == "github.com"
    if args == ["--version"]:
        print("gh version 2.75.0")
    elif args == ["release", "verify-asset", "--help"]:
        pass
    elif args[:3] == ["release", "download", "v0.1.6"]:
        assert args[3:11] == ["--repo", "Generous-Corp/vellum", "--pattern", "SHA256SUMS",
                               "--pattern", "install_core.py", "--pattern", "vellum-sdk-0.1.6-darwin-arm64.tar.gz"]
        assert args[11] == "--dir" and args[13:] == ["--clobber"]
        for asset in args[6:11:2]:
            download(confined(args[12]) / asset, asset)
    else:
        assert args[:3] == ["release", "verify-asset", "v0.1.6"]
        assert args[4:] == ["--repo", "Generous-Corp/vellum"]
        assert confined(args[3]).is_file()
elif name == "curl":
    assert args[:6] == ["-q", "--proto", "=https,file", "--proto-redir", "=https,file", "-fsSL"]
    assert args[7] == "-o" and len(args) == 9
    assert args[6].startswith(os.environ["EXPECTED_BASE"] + "/v0.1.6/")
    download(args[8], args[6].rsplit("/", 1)[1])
else:
    raise AssertionError(f"forbidden command: {name}")
