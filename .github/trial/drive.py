"""Build the Intel SDK once, keep its objects, then run dsymutil again and again with both spellings."""
import contextlib, hashlib, os, shutil, subprocess, sys, tempfile
from pathlib import Path
repo = Path.cwd(); out = Path(sys.argv[2]).resolve(); out.mkdir(parents=True)
sys.path.insert(0, str(repo / "scripts"))
import build_sdk_artifact as b
work = Path(tempfile.mkdtemp(prefix="keep-", dir=os.environ["RUNNER_TEMP"]))
real_root = b.build_root
@contextlib.contextmanager
def keep(target):
    with real_root(target) as root:
        yield root
b.build_root = keep
orig = b.emit_provider_dsym
def digest(bundle):
    shutil.rmtree(bundle / "Contents/Resources/Relocations", ignore_errors=True)
    h = hashlib.sha256()
    for p in sorted(bundle.rglob("*")):
        if p.is_file():
            b.canonicalize_macho_temp_root(p); h.update(p.relative_to(bundle).as_posix().encode() + b"\0" + p.read_bytes())
    return h.hexdigest()
def emit(tree, output, version, target):
    provider = next(p for p in tree.rglob("libvellum-skia-dawn-provider*.dylib") if not p.is_symlink())
    print("PROVIDER", hashlib.sha256(provider.read_bytes()).hexdigest(), flush=True)
    seen = {}
    for form in (["--num-threads=1"], ["--num-threads", "1"], ["--num-threads", "4"]):
        for n in range(12):
            bundle = work / "x.dSYM"; shutil.rmtree(bundle, ignore_errors=True)
            r = subprocess.run(["dsymutil", *form, str(provider), "-o", str(bundle)], capture_output=True, text=True)
            d = digest(bundle); said = (r.stdout + r.stderr).strip().replace("\n", " | ")[:300]
            print("RUN", " ".join(form), n, d, said, flush=True)
            if d not in seen:
                seen[d] = 1; shutil.copytree(bundle, out / f"dsym-{len(seen)}.dSYM")
    print("DISTINCT", len(seen), flush=True)
    r = orig(tree, output, version, target)
    print("SIDECAR", hashlib.sha256(r.read_bytes()).hexdigest(), flush=True); return r
b.emit_provider_dsym = emit
sys.argv = ["build", "--skia-archive", sys.argv[1], "--output-dir", str(out)]
sys.exit(b.main())
