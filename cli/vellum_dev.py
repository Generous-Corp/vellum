#!/usr/bin/env python3
"""Deterministic watch/build/reload supervision for ``vellum dev``."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
import ctypes
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import secrets
import stat
import sys
import threading
import time
from typing import Any, Callable
import webbrowser

from vellum_manifest import APP_MANIFEST_NAME, LOCK_NAME, ManifestError, imported_materialized_design, load_app_manifest


TRANSCRIPT_SCHEMA = "vellum.dev.transcript.v1"
EXCLUDED_DIRECTORIES = {".git", ".vellum", "artifacts", "dist", "node_modules"}
SOURCE_DIRECTORIES = {
    "assets", "components", "design", "native", "platforms", "src", "tokens", "ui",
}
ROOT_FILES = {
    APP_MANIFEST_NAME, LOCK_NAME, "package.json", "package-lock.json", "tsconfig.json",
}
BackendInvoker = Callable[
    [str, Path, dict[str, Any], list[str]], tuple[dict[str, Any], int]
]
ResultFactory = Callable[..., dict[str, Any]]


class DevError(ValueError):
    def __init__(self, message: str, *, status: str, exit_code: int = 1):
        super().__init__(message)
        self.status = status
        self.exit_code = exit_code


def source_files(root: Path) -> list[Path]:
    files = [root / name for name in sorted(ROOT_FILES) if (root / name).is_file()]
    for directory_name in sorted(SOURCE_DIRECTORIES):
        directory = root / directory_name
        if not directory.is_dir():
            continue
        files.extend(
            path for path in sorted(directory.rglob("*"))
            if path.is_file()
            and not any(
                part in EXCLUDED_DIRECTORIES for part in path.relative_to(root).parts
            )
        )
    return files


def snapshot(root: Path) -> tuple[str, dict[str, str]]:
    records: dict[str, str] = {}
    digest = hashlib.sha256()
    for path in source_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            # Editors commonly replace a file atomically between enumeration
            # and read. The next poll observes the settled replacement.
            continue
        file_digest = hashlib.sha256(content).hexdigest()
        records[relative] = file_digest
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(file_digest.encode("ascii") + b"\n")
    return digest.hexdigest(), records


# The digest a build records and `--no-build` checks it against. Kept here, in
# a module every install already ships, beside the fingerprint it records.
# Unlike the watcher's allowlist, it covers every file under the project: both
# backends accept any project-relative entry and component manifest path, and
# the bundler follows imports anywhere, so an allowlist would miss inputs.
SOURCE_DIGEST_NAME = "source-digest.json"
SOURCE_DIGEST_SCHEMA = "vellum.build-source-digest.v1"
BUILD_INPUT_EXCLUDED_DIRECTORIES = {".git", ".vellum", "node_modules"}
# Directories the CLI itself writes into the project (`package` defaults to
# dist, a second package to e.g. dist-b; `capture` to artifacts). They are
# outputs, not inputs: hashing them made the digest move after every package
# or capture, which broke reproducible packaging and flagged fresh builds stale.
BUILD_OUTPUT_DIRECTORIES = {"dist", "artifacts"}
BUILD_OUTPUT_DIRECTORY_PREFIXES = ("dist-", "dist_")


def is_build_output_directory(name: str) -> bool:
    return name in BUILD_OUTPUT_DIRECTORIES or name.startswith(BUILD_OUTPUT_DIRECTORY_PREFIXES)


def build_input_digest(project: Path) -> str:
    digest = hashlib.sha256()
    for directory, names, files in os.walk(project):
        names[:] = sorted(
            name for name in names
            if name not in BUILD_INPUT_EXCLUDED_DIRECTORIES
            and not is_build_output_directory(name)
        )
        for name in sorted(files):
            path = Path(directory) / name
            try:
                content = regular_hash(path)
                if content is None:
                    continue
            except OSError:
                continue
            digest.update(path.relative_to(project).as_posix().encode("utf-8") + b"\0")
            digest.update(content.encode("ascii") + b"\n")
    return digest.hexdigest()


def regular_hash(path: Path) -> str | None:
    # The entry may have become a FIFO since stat. Open nonblocking and
    # classify the opened object before consuming even one byte.
    if not stat.S_ISREG(path.stat().st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


@contextmanager
def bundle_inputs(project: Path, context: dict[str, Any], parse_context: Callable):
    digest = build_input_digest(project)
    if parse_context(str(project)) != context:
        raise DevError("Project configuration changed before bundling", status="source_changed")
    try:
        design = imported_materialized_design(project)
    except ManifestError as error:
        raise DevError(str(error), status="invalid_imported_design") from error
    yield digest, [str(design)] if design else []


def write_source_digest(directory: Path, digest: str) -> None:
    (directory / SOURCE_DIGEST_NAME).write_text(json.dumps({
        "schema": SOURCE_DIGEST_SCHEMA, "digest": digest,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_record(path: Path) -> bytes:
    expected = path.lstat()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        raise OSError("Expected an unlinked regular record")
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or not os.path.samestat(expected, info)
                or info.st_nlink != 1 or info.st_size > 4096):
            raise OSError("Invalid or replaced build record")
        data = stream.read(4097)
        if len(data) != info.st_size:
            raise OSError("Build record changed during read")
        return data


def _unsafe(app: Path) -> DevError:
    return DevError(f"Refusing to replace an unverified app at {app}. Move it aside first.",
                    status="unsafe_destination")


def _checked_entry(path: Path) -> os.stat_result:
    info = path.lstat()
    # Windows junctions are directory reparse points even before Python 3.12.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise DevError(f"Refusing a linked app path at {path}", status="unsafe_destination")
    return info


def _inventory(app: Path, identity: str, name: str, entries=None) -> bytes:
    # Include directory identities, empty directories and every file. Restoring
    # an old copy with the same Info.plist does not restore our ownership.
    digest = hashlib.sha256()

    def visit(path: Path) -> None:
        info = _checked_entry(path)
        content = None
        digest.update(os.fsencode(path.relative_to(app)) + b"\0")
        digest.update(f"{info.st_dev}:{info.st_ino}:{info.st_mode}\0".encode())
        if stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir()):
                visit(child)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            content = regular_hash(path)
            if content is None:
                raise _unsafe(app)
            digest.update(content.encode())
        else:
            raise _unsafe(app)
        if entries is not None:
            entries[path] = (info, content)

    visit(app)
    return json.dumps([identity, name, digest.hexdigest()]).encode()


class _Directories(ExitStack):
    """Keep build directories open and reject changes to their original names."""

    def __init__(self):
        super().__init__()
        self.bound = {}

    def check(self, *, destination: Path | None = None):
        for path, (info, _) in self.bound.items():
            if destination is not None and path not in destination.parents:
                continue
            if not os.path.samestat(info, _checked_entry(path)):
                raise _unsafe(path)

    def fd(self, path):
        return self.bound[path][1]

    def child(self, path):
        return path if os.name == "nt" else path.name

    def bind(self, path, *, create=False, exclusive=False):
        self.check()
        parent = self.fd(path.parent) if path.parent in self.bound else None
        name = path.name if parent is not None else path
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                if exclusive:
                    raise
        info = _checked_entry(path)
        if not stat.S_ISDIR(info.st_mode):
            raise _unsafe(path)
        if os.name == "nt":
            # FILE_SHARE_READ | FILE_SHARE_WRITE deliberately excludes DELETE.
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create_file = kernel.CreateFileW
            create_file.restype = ctypes.c_void_p
            handle = create_file(str(path), 0, 3, None, 3, 0x02200000, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            self.callback(kernel.CloseHandle, ctypes.c_void_p(handle))
            fd = None
        else:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            self.callback(os.close, fd)
            if not os.path.samestat(info, os.fstat(fd)):
                raise _unsafe(path)
        self.bound[path] = info, fd
        self.check()


_TWO_RENAMES = os.name == "nt"


def _previous(app: Path) -> Path:
    return app.with_name(f".{app.name}.previous")


def publish_app(staging: Path, app: Path, *, replace: bool, dirs: _Directories) -> None:
    """Publish only after validating the destination under the build lock."""
    dirs.check()
    if _TWO_RENAMES:
        # The fixed sibling and its inode-bound receipt survive process loss.
        old = _previous(app)
        if replace:
            app.rename(old)
        try:
            dirs.check()
            staging.rename(app)
        except BaseException:
            dirs.check()
            if replace and not os.path.lexists(app):
                old.rename(app)
            raise
        return
    library = ctypes.CDLL(None, use_errno=True)
    source = dirs.fd(staging.parent), os.fsencode(staging.name)
    destination = dirs.fd(app.parent), os.fsencode(app.name)
    if sys.platform == "darwin":
        exchange = getattr(library, "renameatx_np", None)
        flags = 2 if replace else 4  # RENAME_SWAP or RENAME_EXCL
    else:
        exchange = getattr(library, "renameat2", None)
        flags = 2 if replace else 1
    if exchange is None:
        raise DevError("Atomic app exchange unavailable", status="exchange_unavailable")
    dirs.check()
    if exchange(*source, *destination, flags) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(app))


@contextmanager
def _build_lock(state: Path, dirs: _Directories):
    dirs.check()
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(dirs.child(state / ".publish.lock"), flags, 0o600, dir_fd=dirs.fd(state))
    with os.fdopen(fd, "r+b") as lock:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        dirs.check()
        yield


class _Publication:
    def __init__(self, context: dict[str, Any], app: Path, scratch: Path, dirs: _Directories):
        self.dirs = dirs
        self.identity = context["lock"]["project"].get("id")
        if not isinstance(self.identity, str) or not re.fullmatch(r"[0-9a-f]{24}", self.identity):
            raise DevError("Invalid project id for publication", status="invalid_project_lock")
        self.state = context["root"] / ".vellum/build"
        self.app = app
        self.scratch = scratch
        self.old = _previous(app)

    def receipt(self, info: os.stat_result) -> Path:
        return self.state / f".{self.app.name}.{info.st_dev}.{info.st_ino}.owner"

    def verified(self, path: Path, entries=None) -> Path:
        self.dirs.check()
        info = _checked_entry(path)
        owner = self.receipt(info)
        try:
            if stat.S_ISDIR(info.st_mode) and read_record(owner) == _inventory(path, self.identity, self.app.name, entries):
                return owner
        except OSError as error:
            raise _unsafe(path) from error
        raise _unsafe(path)

    def discard(self, path: Path, owner: Path) -> None:
        entries = {}
        receipt = _checked_entry(owner)
        if self.verified(path, entries) != owner:
            raise _unsafe(path)
        # Only visit recorded names, children first. A late addition prevents
        # rmdir and remains in place even if written through an open handle.
        for child, (expected, digest) in entries.items():
            self.dirs.check()
            parent = child.parent
            while parent in entries:
                if not os.path.samestat(entries[parent][0], _checked_entry(parent)):
                    raise _unsafe(parent)
                parent = parent.parent
            if not os.path.samestat(expected, _checked_entry(child)):
                raise _unsafe(child)
            with _Directories() as parent_dirs:
                parent_dirs.bind(child.parent)
                if child != path and not os.path.samestat(entries[child.parent][0], _checked_entry(child.parent)):
                    raise _unsafe(child.parent)
                self.dirs.check()
                source = parent_dirs.fd(child.parent)
                if digest is None:
                    os.rmdir(self.dirs.child(child), dir_fd=source)
                    continue
                # Detach from writers holding the old directory, then check
                # the moved file again before unlinking it from scratch.
                moved = self.scratch / secrets.token_hex(16)
                target = self.dirs.fd(self.scratch)
                os.rename(self.dirs.child(child), self.dirs.child(moved), src_dir_fd=source, dst_dir_fd=target)
                self.dirs.check()
                info = _checked_entry(moved)
                if not os.path.samestat(expected, info) or info.st_nlink != 1 or regular_hash(moved) != digest:
                    raise _unsafe(moved)
                os.unlink(self.dirs.child(moved), dir_fd=target)
        if os.path.samestat(receipt, _checked_entry(owner)):
            os.unlink(self.dirs.child(owner), dir_fd=self.dirs.fd(self.state))

    def retire(self, path: Path, owner: Path) -> None:
        self.dirs.check()
        if _TWO_RENAMES:
            path = path.rename(self.scratch / "retired")
        self.discard(path, owner)

    def recover(self) -> None:
        self.dirs.check()
        if _TWO_RENAMES and os.path.lexists(self.old):
            previous = self.verified(self.old)
            if os.path.lexists(self.app):
                self.verified(self.app)
                self.retire(self.old, previous)
            else:
                self.dirs.check()
                self.old.rename(self.app)

    def check_stage(self, staging: Path) -> None:
        self.dirs.check()
        if staging != self.scratch / self.app.name or not os.path.samestat(self.candidate, _checked_entry(staging)):
            raise _unsafe(staging)

    def replace(self, staging: Path) -> None:
        self.check_stage(staging)
        candidate = self.candidate
        owner = self.verified(self.app) if os.path.lexists(self.app) else None
        pending = self.receipt(candidate)
        proof = _inventory(staging, self.identity, self.app.name)
        self.dirs.check()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(self.dirs.child(pending), flags, 0o600, dir_fd=self.dirs.fd(self.state))
        with os.fdopen(fd, "wb") as stream:
            stream.write(proof)
        try:
            self.check_stage(staging)
            publish_app(staging, self.app, replace=owner is not None, dirs=self.dirs)
        finally:
            # Retirement may leave a verified build in place with old files
            # retained for inspection. Check publication separately below.
            try:
                self.dirs.check()
                if staging.exists() and os.path.samestat(candidate, staging.lstat()):
                    self.discard(staging, pending)
                elif owner and self.verified(self.app) == pending:
                    self.retire(self.old if _TWO_RENAMES else staging, owner)
            except (OSError, DevError) as error:
                with suppress(OSError, ValueError):
                    print(f"Build cleanup incomplete under {self.app.parent}: {error}", file=sys.stderr)

        # A descriptor-relative exchange can succeed in a detached build tree.
        # Under the lock, require the public name to still reach our candidate.
        try:
            self.dirs.check(destination=self.app)
            if not os.path.samestat(candidate, _checked_entry(self.app)):
                raise _unsafe(self.app)
        except (OSError, DevError) as error:
            raise DevError(f"Published build is no longer at {self.app}", status="unsafe_destination") from error


def commit_build(context: dict[str, Any], staging: Path, publication: _Publication, source_digest: str) -> None:
    publication.check_stage(staging)
    with _build_lock(publication.state, publication.dirs):
        publication.recover()
        if build_input_digest(context["root"]) != source_digest:
            raise DevError("Project sources changed during the build; run vellum build again",
                           status="source_changed")
        publication.replace(staging)


@contextmanager
def stage_build(context: dict[str, Any], relative: Path, failure: type[Exception]):
    app = context["root"] / ".vellum/build" / relative
    build_root = context["root"]
    try:
        with _Directories() as dirs:
            dirs.bind(build_root)
            for part in app.parent.relative_to(build_root).parts:
                build_root /= part
                dirs.bind(build_root, create=True)
            scratch = build_root / f".{app.name}.{secrets.token_hex(16)}"
            dirs.bind(scratch, create=True, exclusive=True)
            staging = scratch / app.name
            publication = _Publication(context, app, scratch, dirs)
            if _TWO_RENAMES and os.path.lexists(publication.old):
                with _build_lock(publication.state, dirs):
                    publication.recover()
            dirs.check()
            # Scratch is private. The published tree uses normal mkdir permissions under the caller's umask.
            os.mkdir(dirs.child(staging), dir_fd=dirs.fd(scratch))
            publication.candidate = _checked_entry(staging)
            try:
                yield staging, publication
            finally:
                # Without a complete receipt even a failed build may contain
                # unrelated files. Only remove empty directories in that case.
                with suppress(OSError, DevError):
                    dirs.check()
                    if os.path.samestat(publication.candidate, staging.lstat()):
                        staging.rmdir()
                with suppress(OSError, DevError):
                    dirs.check()
                    dirs.close()
                    scratch.rmdir()
    except DevError as error:
        raise failure(str(error), status=error.status) from error


def staleness(directory: Path, project: Path) -> str | None:
    """Why the build in `directory` cannot be proven fresh for `project`, or
    None when its recorded digest matches the current sources."""
    try:
        recorded = json.loads(read_record(directory / SOURCE_DIGEST_NAME))
        built = recorded["digest"]
        valid = recorded["schema"] == SOURCE_DIGEST_SCHEMA and isinstance(built, str)
    except (OSError, ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        return ("Build records no source digest, so its freshness cannot be proven; "
                "run vellum build")
    current = build_input_digest(project)
    if built != current:
        return (f"Build is stale: it was built from source digest {built[:12]} but the "
                f"project is now {current[:12]}; run vellum build")
    return None


def changed(previous: dict[str, str], current: dict[str, str]) -> list[str]:
    return sorted(
        name for name in set(previous) | set(current)
        if previous.get(name) != current.get(name)
    )


class Transcript:
    def __init__(self, path: Path, *, human_output: bool = False):
        self.path = path
        self.sequence = 0
        self.human_output = human_output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    def append(self, event: str, **data: Any) -> None:
        self.sequence += 1
        record = {
            "schema": TRANSCRIPT_SCHEMA,
            "sequence": self.sequence,
            "event": event,
            "data": data,
        }
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            )
        if self.human_output:
            detail = data.get("status") or data.get("reason") or ""
            print(
                f"[vellum dev {self.sequence}] {event}"
                + (f": {detail}" if detail else ""),
                file=sys.stderr, flush=True,
            )


class WebReloadServer:
    CLIENT = (
        "<script data-vellum-dev>"
        "const k='vellum.dev.state.v1';"
        "addEventListener('load',()=>{"
        "const s=sessionStorage.getItem(k);"
        "if(s&&globalThis.__vellum?.restoreStateJSON){"
        "sessionStorage.removeItem(k);globalThis.__vellum.restoreStateJSON(s);}});"
        "new EventSource('/__vellum_dev_events').addEventListener('reload',()=>{"
        "try{if(globalThis.__vellum?.snapshotStateJSON)"
        "sessionStorage.setItem(k,globalThis.__vellum.snapshotStateJSON());}"
        "finally{location.reload();}});</script>"
    ).encode("utf-8")

    def __init__(self, build_root: Path, port: int):
        self.build_root = build_root
        self.events: queue.Queue[str] = queue.Queue()
        controller = self

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args: object, **kwargs: object):
                super().__init__(*args, directory=str(controller.build_root), **kwargs)

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/__vellum_dev_events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    try:
                        value = controller.events.get(timeout=25)
                        self.wfile.write(
                            f"event: reload\ndata: {value}\n\n".encode("utf-8")
                        )
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    return
                if self.path.split("?", 1)[0] in {"/", "/index.html"}:
                    content = (controller.build_root / "index.html").read_bytes()
                    content = content.replace(b"</body>", controller.CLIENT + b"</body>")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                    return
                super().do_GET()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.server.block_on_close = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/"

    def start(self, *, open_browser: bool) -> None:
        self.thread.start()
        if open_browser:
            webbrowser.open(self.url)

    def reload(self, digest: str) -> None:
        self.events.put(digest)

    def close(self) -> None:
        self.server.shutdown()
        self.thread.join(5)
        self.server.server_close()


def _failure(
    make_result: ResultFactory, status: str, message: str, root: Path,
    target: str, transcript: Path, backend: dict[str, Any],
) -> dict[str, Any]:
    return make_result(
        "dev", ok=False, status=status, message=message,
        data={
            "project_root": str(root), "target": target,
            "transcript": str(transcript), "backend": backend,
        },
        diagnostics=backend.get("diagnostics", []),
    )


def run(
    args: Any, root: Path, lock: dict[str, Any],
    sdk: tuple[Path, dict[str, Any], dict[str, Any]] | None,
    invoke_backend: BackendInvoker, make_result: ResultFactory,
    *, unavailable_exit: int,
) -> dict[str, Any]:
    target_commands = (
        sdk[1]["capabilities"].get("targets", {}).get(args.target, {}).get("commands", {})
        if sdk else {}
    )
    if target_commands.get("build") is not True or target_commands.get("run") is not True:
        raise DevError(
            f"The installed SDK does not provide the build/run dev loop for '{args.target}'.",
            status="capability_unavailable", exit_code=unavailable_exit,
        )
    transcript_path = (
        Path(args.transcript).expanduser().resolve()
        if args.transcript else root / ".vellum/state/dev-transcript.jsonl"
    )
    transcript = Transcript(transcript_path, human_output=not args.json)
    persistence = load_app_manifest(root)["capabilities"].get("persistence")
    continuity = (
        "persisted-state-v1"
        if args.target == "macos" and persistence == "state-v1" else "none"
    )
    digest, files = snapshot(root)
    transcript.append(
        "session-started", target=args.target, digest=digest,
        watched_files=sorted(files), continuity=continuity,
        adapter="verification" if args.test_mode else args.target,
    )
    built, code = invoke_backend("build", root, lock, ["--target", args.target])
    build_ok = code == 0 and bool(built.get("ok"))
    transcript.append(
        "build-finished", generation=0, ok=build_ok, status=built.get("status")
    )
    if not build_ok:
        return _failure(
            make_result, "initial_build_failed",
            "Vellum dev could not complete the initial build.",
            root, args.target, transcript_path, built,
        )

    server: WebReloadServer | None = None
    generation = 0
    reloads = 0
    try:
        if args.test_mode:
            transcript.append(
                "adapter-ready", generation=0, adapter="verification",
                detail="no-window scenario runs after each successful rebuild",
            )
        elif args.target == "web":
            build_root = Path(
                built.get("data", {}).get("root", root / ".vellum/build/web")
            )
            server = WebReloadServer(build_root, args.port)
            server.start(open_browser=not args.no_open)
            transcript.append(
                "adapter-ready", generation=0, adapter="web-page-reload",
                url=server.url, continuity="none",
            )
        else:
            launched, launch_code = invoke_backend(
                "run", root, lock, ["--target", args.target, "--no-build"]
            )
            if launch_code != 0 or not launched.get("ok"):
                transcript.append(
                    "adapter-failed", generation=0, adapter="native-restart",
                    status=launched.get("status"),
                )
                return _failure(
                    make_result, "initial_launch_failed",
                    "Vellum dev built the app but could not launch it.",
                    root, args.target, transcript_path, launched,
                )
            transcript.append(
                "adapter-ready", generation=0, adapter="native-restart",
                continuity=continuity,
            )

        deadline = time.monotonic() + args.timeout if args.timeout is not None else None
        while args.max_reloads is None or reloads < args.max_reloads:
            if deadline is not None and time.monotonic() >= deadline:
                transcript.append("session-stopped", reason="timeout", reloads=reloads)
                return make_result(
                    "dev", ok=False, status="dev_timeout",
                    message="Vellum dev reached its bounded timeout before the requested reloads.",
                    data={
                        "project_root": str(root), "target": args.target,
                        "reloads": reloads, "transcript": str(transcript_path),
                        "continuity": continuity,
                    },
                )
            time.sleep(args.poll_interval)
            current_digest, current = snapshot(root)
            if current_digest == digest:
                continue
            paths = changed(files, current)
            time.sleep(args.debounce)
            settled_digest, settled = snapshot(root)
            if settled_digest != current_digest:
                paths = changed(files, settled)
                current_digest, current = settled_digest, settled
            generation += 1
            transcript.append(
                "change-detected", generation=generation,
                digest=current_digest, paths=paths,
            )
            if LOCK_NAME in paths:
                transcript.append(
                    "session-stopped", reason="project-lock-changed",
                    reloads=reloads,
                )
                return make_result(
                    "dev", ok=False, status="dev_restart_required",
                    message="framework.lock changed; restart vellum dev to validate the new SDK pin.",
                    data={
                        "project_root": str(root), "target": args.target,
                        "reloads": reloads, "transcript": str(transcript_path),
                        "continuity": continuity,
                    },
                )
            rebuilt, rebuild_code = invoke_backend(
                "build", root, lock, ["--target", args.target]
            )
            rebuild_ok = rebuild_code == 0 and bool(rebuilt.get("ok"))
            transcript.append(
                "build-finished", generation=generation, ok=rebuild_ok,
                status=rebuilt.get("status"),
            )
            digest, files = current_digest, current
            if not rebuild_ok:
                transcript.append(
                    "reload-skipped", generation=generation, reason="build-failed"
                )
                continue

            if args.test_mode:
                adapter = "verification"
                loaded, load_code = invoke_backend(
                    "run", root, lock,
                    ["--target", args.target, "--no-build", "--no-window"],
                )
            elif server is not None:
                server.reload(current_digest)
                adapter, loaded, load_code = "web-page-reload", {"ok": True}, 0
            else:
                adapter = "native-restart"
                loaded, load_code = invoke_backend(
                    "run", root, lock,
                    ["--target", args.target, "--no-build", "--dev-reload"],
                )
            load_ok = load_code == 0 and bool(loaded.get("ok"))
            transcript.append(
                "reload-completed", generation=generation, adapter=adapter,
                ok=load_ok, status=loaded.get("status"), continuity=continuity,
            )
            if not load_ok:
                return _failure(
                    make_result,
                    "reload_verification_failed" if args.test_mode else "reload_failed",
                    "The changed source rebuilt, but the reload adapter failed.",
                    root, args.target, transcript_path, loaded,
                )
            reloads += 1

        transcript.append("session-stopped", reason="reload-limit", reloads=reloads)
        return make_result(
            "dev", ok=True, status="dev_completed",
            message=f"Vellum dev completed {reloads} verified reload(s).",
            data={
                "project_root": str(root), "project_id": lock["project"]["id"],
                "target": args.target, "reloads": reloads,
                "transcript": str(transcript_path), "continuity": continuity,
            },
        )
    except KeyboardInterrupt:
        transcript.append("session-stopped", reason="interrupt", reloads=reloads)
        return make_result(
            "dev", ok=True, status="dev_stopped", message="Vellum dev stopped.",
            data={
                "project_root": str(root), "project_id": lock["project"]["id"],
                "target": args.target, "reloads": reloads,
                "transcript": str(transcript_path), "continuity": continuity,
            },
        )
    finally:
        if server is not None:
            server.close()
