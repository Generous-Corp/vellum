"""Build as the release does, and write down a hash of every object that dsymutil reads."""
import hashlib, os, re, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
import build_sdk_artifact as b
out = Path(sys.argv[2]).resolve(); out.mkdir(parents=True); orig = b.emit_provider_dsym
def emit(tree, output, version, target):
    provider = next(p for p in tree.rglob("libvellum-skia-dawn-provider*.dylib") if not p.is_symlink())
    root = re.search(rb"vellum-sdk-artifact-[a-z0-9_]{8}", str(tree).encode())[0]; rows = []
    for line in subprocess.run(["nm", "-ap", str(provider)], capture_output=True, text=True, check=True).stdout.splitlines():
        m = re.match(r"([0-9a-f]+) .* OSO (.*?)(?:\((.*)\))?$", line)
        if not m: continue
        path = Path(m[2])
        data = path.read_bytes().replace(root, b"vellum-sdk-artifact-XXXXXXXX")
        rows.append(f"{hashlib.sha256(data).hexdigest()} {len(data)} late={int(path.stat().st_mtime) - int(m[1], 16) if not m[3] else 'archive'} {m[2].replace(root.decode(), 'R')} {m[3] or ''}")
    (output / "objects.txt").write_text("\n".join(sorted(set(rows), key=lambda r: r.split(' ', 3)[3])) + "\n"); print("OBJECTS", len(rows), flush=True)
    r = subprocess.run(["dsymutil", "--num-threads=1", str(provider), "-o", str(output / "old.dSYM")], capture_output=True, text=True); print("OLD", r.returncode, (r.stdout + r.stderr)[:500], flush=True)
    r = orig(tree, output, version, target); print("SIDECAR", hashlib.sha256(r.read_bytes()).hexdigest(), flush=True); return r
b.emit_provider_dsym = emit
sys.argv = ["build", "--skia-archive", sys.argv[1], "--output-dir", str(out)]; sys.exit(b.main())
