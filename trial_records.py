"""Throwaway: make this checkout name another Skia archive for one platform. Never merge."""
import hashlib, json, pathlib, sys, zipfile
platform, archive = sys.argv[1], sys.argv[2]
sha = lambda data: hashlib.sha256(data).hexdigest()
lock_path = pathlib.Path("gpu-runtime/renderer-lock.json")
lock = json.loads(lock_path.read_text(encoding="utf-8"))
row = lock["platforms"][platform]
swap = {}
def change(table, key, new, label):
    print(label, "changed" if new != table[key] else "SAME")
    swap[table[key]] = new
    table[key] = new
change(row, "sha256", sha(pathlib.Path(archive).read_bytes()), "asset")
with zipfile.ZipFile(archive) as z:
    for name in row["archives"]:
        change(row["archives"], name, sha(z.read(row["archive_root"] + "/" + name)), name)
lock_path.write_bytes((json.dumps(lock, indent=2) + "\n").encode())
# The records name the archive and its libraries by digest, and each other too.
files = sorted(pathlib.Path("provenance/framework/platforms").rglob("*.json"))
for _ in range(6):
    again = {}
    for path in files:
        old = path.read_bytes(); new = old
        for before, after in swap.items():
            new = new.replace(before.encode(), after.encode())
        if new != old:
            path.write_bytes(new); again[sha(old)] = sha(new); print("rewrote", path)
    if not again:
        break
    swap = again
sys.path.insert(0, "tools/mirror")
import platform_closures
record = pathlib.Path("provenance/framework/platforms", platform, "record.json")
data = record.read_text(encoding="utf-8"); parsed = json.loads(data)
export = parsed["export"]
record.write_bytes(data.replace(export["manifest_sha256"], platform_closures.manifest_binding_sha256(
    export["artifact_sha256"], parsed["units"])).encode())
