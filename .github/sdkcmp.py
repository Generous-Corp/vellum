"""What differs between two installed Linux SDKs: files, text, libraries needed, symbol versions, exports."""
import difflib, os, re, subprocess, sys
from pathlib import Path

def files(root):
    return {str(p.relative_to(root)): p for p in sorted(root.rglob("*")) if p.is_file() or p.is_symlink()}

def run(*a):
    return subprocess.run(a, check=True, capture_output=True, text=True).stdout

def elf(p):
    with open(p, "rb") as f: return f.read(4) == b"\x7fELF"

def facts(p):
    d = run("readelf", "-dW", str(p)); s = run("readelf", "--dyn-syms", "-W", str(p))
    defined, undefined = set(), set()
    for line in s.splitlines():
        c = line.split()
        if len(c) < 8 or not c[0].endswith(":") or not c[0][:-1].isdigit(): continue
        name = c[7]
        if c[6] == "UND": undefined.add(name)
        elif c[4] in ("GLOBAL", "WEAK", "UNIQUE") and c[5] in ("DEFAULT", "PROTECTED"): defined.add(re.sub(r"@.*", "", name))
    return {"needed": set(re.findall(r"\(NEEDED\).*\[(.+)\]", d)), "path": set(re.findall(r"\((?:RUNPATH|RPATH|SONAME)\).*\[(.*)\]", d)),
            "versions": set(re.findall(r"\b((?:GLIBC|GLIBCXX|CXXABI|GCC)_[0-9.]+)\b", run("readelf", "-VW", str(p)))),
            "exports": defined, "imports": undefined}

def show(label, a, b):
    for sign, names in (("-", a - b), ("+", b - a)):
        names = sorted(names)
        if not names: continue
        plain = run("c++filt", *names).splitlines() if len(names) < 3000 else names
        print(f"    {label}: {len(names)} {'removed' if sign == '-' else 'added'}")
        for n in plain[:60]: print("      " + sign, n[:220])

a, b = files(Path(sys.argv[1])), files(Path(sys.argv[2]))
norm = lambda k: re.sub(r"[0-9a-f]{12,40}", "ID", k)
A, B = {norm(k): v for k, v in a.items()}, {norm(k): v for k, v in b.items()}
print(f"== files: {len(a)} before, {len(b)} after")
for k in sorted(A.keys() - B.keys()): print("  - ", k)
for k in sorted(B.keys() - A.keys()): print("  + ", k)
same = 0; elfs = 0
for k in sorted(A.keys() & B.keys()):
    p, q = A[k], B[k]
    if p.is_symlink() or q.is_symlink():
        if not (p.is_symlink() and q.is_symlink() and norm(os.readlink(p)) == norm(os.readlink(q))): print("LINK CHANGED", k)
        continue
    x, y = p.read_bytes(), q.read_bytes()
    if elf(p):
        elfs += 1; f, g = facts(p), facts(q)
        print(f"== {k}: exports {len(f['exports'])} -> {len(g['exports'])}, bytes {len(x)} -> {len(y)}")
        for key in ("needed", "path", "versions", "exports", "imports"): show(key, f[key], g[key])
    elif x == y: same += 1
    else:
        print("== differs:", k, len(x), "->", len(y))
        try: t, u = x.decode().splitlines(), y.decode().splitlines()
        except UnicodeDecodeError: print("   (binary)"); continue
        for line in list(difflib.unified_diff(t, u, lineterm="", n=0))[2:42]: print("   ", line[:240])
print(f"== {same} other files are byte-identical; {elfs} ELF files compared")
