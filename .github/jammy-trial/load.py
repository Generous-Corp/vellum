"""Load every shared library of an SDK with all symbols bound, and name what is missing."""
import ctypes, os, pathlib, subprocess, sys
root = pathlib.Path(sys.argv[1]); bad = 0
for lib in sorted(p for p in root.rglob("*.so") if p.is_file() and not p.is_symlink()):
    r = subprocess.run([sys.executable, "-c", "import ctypes,os,sys; ctypes.CDLL(sys.argv[1], mode=os.RTLD_NOW)", str(lib)],
                       capture_output=True, text=True)
    print("ok  " if r.returncode == 0 else "FAIL", lib.relative_to(root), r.stderr.strip().splitlines()[-1:] or "")
    bad += r.returncode != 0
sys.exit(bool(bad))
