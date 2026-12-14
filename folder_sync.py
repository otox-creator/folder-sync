#!/usr/bin/env python3
"""Serve the Folder Sync interface and run macOS folder operations."""

import argparse
import ctypes
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4


PAGE = Path(__file__).with_name("index.html")
OPERATION = threading.Lock()
MAX_REQUEST_BYTES = 32_768
CHUNK_SIZE = 1024 * 1024
CONFLICT_NAME = re.compile(r" \(conflict [0-9a-f]{12}(?:-\d+)?\)(?:\.[^.]+)?$")
TEMP_COPY_NAME = re.compile(r"\.folder-sync-[0-9a-f]{32}\.partial$")
NATIVE_NO_REPLACE = {
    "darwin": ("renameatx_np", 0x00000004),  # RENAME_EXCL
    "linux": ("renameat2", 1),              # RENAME_NOREPLACE
}.get(sys.platform)
if NATIVE_NO_REPLACE:
    symbol, no_replace_flag = NATIVE_NO_REPLACE
    rename_no_replace = getattr(ctypes.CDLL(None, use_errno=True), symbol, None)
    if rename_no_replace is not None:
        rename_no_replace.argtypes = (
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
        )
        rename_no_replace.restype = ctypes.c_int
else:
    rename_no_replace = None


def folder_path(value):
    if not isinstance(value, str) or not value:
        raise ValueError("Enter or choose both folders.")
    if not value.startswith(("/", "~")):
        raise ValueError("Enter a full macOS folder path, such as /Users/me/Documents.")
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"This path is not a folder: {path}")
    return path


def choose_folder():
    result = subprocess.run(
        [
            "/usr/bin/osascript", "-e", "activate", "-e",
            'POSIX path of (choose folder with prompt "Choose a folder for Folder Sync")',
        ],
        capture_output=True, text=True, errors="replace", check=False,
    )
    if result.returncode and "(-128)" in result.stderr:
        return {"path": None}
    if result.returncode:
        raise ValueError("Could not open the folder picker. You can paste a folder path instead.")
    return {"path": result.stdout.removesuffix("\n")}


def sync_settings(data):
    checksum = data.get("checksum", True)
    if not isinstance(checksum, bool):
        raise ValueError("Compare file contents must be on or off.")
    left = folder_path(data.get("left"))
    right = folder_path(data.get("right"))
    # Compare filesystem identity so aliases such as APFS case variants are caught.
    if any(left.samefile(path) for path in (right, *right.parents)) or any(
        right.samefile(parent) for parent in left.parents
    ):
        raise ValueError("Choose two separate folders. Neither can contain the other.")
    return left, right, checksum


@contextmanager
def open_directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def entry_stat(parent, name):
    if parent is not None:
        try:
            return os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
    return None


def file_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_version(fd, expected, name):
    current = os.fstat(fd)
    if not stat.S_ISREG(current.st_mode) or file_version(current) != file_version(expected):
        raise OSError(f"File changed during the operation: {name!r}. Run Preview again.")


@contextmanager
def open_file(parent, name, expected):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as file:
        check_version(fd, expected, name)
        yield file
        check_version(fd, expected, name)


def file_checksum(parent, name, info):
    checksum = hashlib.sha256()
    with open_file(parent, name, info) as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE), b""):
            checksum.update(chunk)
    return checksum.digest()


def publish_new_file(parent, staged_name, target_name):
    if rename_no_replace is not None:
        result = rename_no_replace(
            parent, os.fsencode(staged_name), parent, os.fsencode(target_name), no_replace_flag,
        )
        if result == 0:
            return
        error = ctypes.get_errno()
        if error not in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            raise OSError(error, os.strerror(error), target_name)

    # Creating a second name for the completed file is also atomic and exclusive.
    # The caller removes the staging name. Both names are in the same directory.
    os.link(staged_name, target_name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)


def copy_file(source, destination, name, info, progress, *, target_name=None, replace=None):
    target_name = name if target_name is None else target_name
    output_name = f".folder-sync-{uuid4().hex}.partial"
    fd = os.open(output_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=destination)
    created = os.fstat(fd)
    identity = created.st_dev, created.st_ino
    try:
        with os.fdopen(fd, "wb") as target:
            with open_file(source, name, info) as original:
                copied = 0
                last_update = time.monotonic()
                for chunk in iter(lambda: original.read(CHUNK_SIZE), b""):
                    target.write(chunk)
                    copied += len(chunk)
                    now = time.monotonic()
                    if now - last_update >= 0.25:
                        progress(copied, info.st_size)
                        last_update = now
            target.flush()
            os.fchmod(fd, stat.S_IMODE(info.st_mode))
            os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
        if replace is None:
            publish_new_file(destination, output_name, target_name)
        else:
            check_entry(destination, target_name, replace)
            os.replace(output_name, target_name, src_dir_fd=destination, dst_dir_fd=destination)
    finally:
        # A failed copy or a successful hard-link publication can leave staging behind.
        current = entry_stat(destination, output_name)
        if current and (current.st_dev, current.st_ino) == identity:
            os.unlink(output_name, dir_fd=destination)


def check_entry(parent, name, expected):
    current = entry_stat(parent, name)
    if current is None or file_version(current) != file_version(expected):
        raise OSError(f"File changed during the operation: {name!r}. Run Preview again.")


def conflict_filename(name, digest, attempt=0, limit=255):
    stem, extension = os.path.splitext(name)
    serial = f"-{attempt + 1}" if attempt else ""
    label = f" (conflict {digest.hex()[:12]}{serial})"
    if len(os.fsencode(extension + label)) >= limit:
        extension = ""
    while stem and len(os.fsencode(stem + label + extension)) > limit:
        stem = stem[:-1]
    return stem + label + extension


class FolderSync:
    def __init__(self, *, preview, checksum, send):
        self.preview = preview
        self.checksum = checksum
        self.send = send
        self.counts = {"files": 0, "directories": 0, "conflicts": 0, "skipped": 0}
        self.failed = False

    def report(self, category, line):
        self.counts[category] += 1
        self.send({"line": line})

    def report_error(self, error, relative=None):
        self.failed = True
        path = f" at {relative!r}" if relative is not None else ""
        self.send({"line": f"Error{path}: {error}"})

    def walk(self, left, right, prefix=""):
        left_names = set(os.listdir(left)) if left is not None else set()
        right_names = set(os.listdir(right)) if right is not None else set()
        shared_names = left_names & right_names
        aliases_seen = set()
        handled_conflicts = set()
        # Process originals first. Their existing recovery copies may already
        # be listed because a previous run saved them before it stopped.
        for name in sorted(left_names | right_names, key=lambda item: (bool(CONFLICT_NAME.search(item)), item)):
            if name in handled_conflicts:
                continue
            relative = f"{prefix}{name}"
            try:
                if TEMP_COPY_NAME.fullmatch(name):
                    self.report("skipped", f"Skipped unfinished temporary copy {relative!r}")
                    continue
                # Resolve names on both volumes. Two spellings can point to the
                # same pair of entries on case- or normalization-insensitive volumes.
                a = entry_stat(left, name)
                b = entry_stat(right, name)
                if a and b and name not in shared_names:
                    pair = (a.st_dev, a.st_ino, b.st_dev, b.st_ino)
                    if pair in aliases_seen:
                        continue
                    aliases_seen.add(pair)
                self.visit(left, right, name, relative, a, b, handled_conflicts)
            except OSError as error:
                self.report_error(error, relative)

    def visit(self, left, right, name, relative, a, b, handled_conflicts):
        types = {stat.S_IFMT(info.st_mode) for info in (a, b) if info is not None}
        if stat.S_IFLNK in types:
            self.report("skipped", f"Skipped symlink path {relative!r}")
        elif not types:
            return
        elif types == {stat.S_IFDIR, stat.S_IFREG}:
            file_on_left = stat.S_ISREG(a.st_mode)
            file_side, info = (left, a) if file_on_left else (right, b)
            self.save_conflict(left, right, name, relative, file_side, info, "file and folder", handled_conflicts)
            if not self.preview:
                check_entry(file_side, name, info)
                os.unlink(name, dir_fd=file_side)
            self.copy_missing(left, right, name, relative, None if file_on_left else a, b if file_on_left else None)
        elif types == {stat.S_IFDIR} and a and b:
            with open_directory(name, left) as left_child, open_directory(name, right) as right_child:
                self.walk(left_child, right_child, f"{relative}/")
        elif types == {stat.S_IFREG} and a and b:
            difference, digest = self.file_difference(left, right, name, a, b)
            if difference:
                self.save_conflict(left, right, name, relative, right, b, difference, handled_conflicts, digest=digest)
                self.transfer(left, right, name, name, a, "Left → Right", relative, replace=b)
        elif types <= {stat.S_IFREG, stat.S_IFDIR}:
            self.copy_missing(left, right, name, relative, a, b)
        else:
            self.report("skipped", f"Skipped special entry {relative!r}")

    def file_difference(self, left, right, name, a, b):
        if a.st_size != b.st_size:
            return "different sizes", None
        if self.checksum or a.st_mtime_ns // 10**9 != b.st_mtime_ns // 10**9:
            right_digest = file_checksum(right, name, b)
            if file_checksum(left, name, a) != right_digest:
                return "different contents", right_digest
        return None, None

    def save_conflict(self, left, right, name, relative, source, info, reason, handled_conflicts, *, digest=None):
        if digest is None:
            digest = file_checksum(source, name, info)
        limit = min(os.fpathconf(parent, "PC_NAME_MAX") for parent in (left, right))
        attempt = 0
        while True:
            backup = conflict_filename(name, digest, attempt, limit)
            existing = (entry_stat(left, backup), entry_stat(right, backup))
            if backup not in handled_conflicts and all(
                saved is None or (stat.S_ISREG(saved.st_mode) and saved.st_size == info.st_size
                                  and file_checksum(parent, backup, saved) == digest)
                for parent, saved in zip((left, right), existing)
            ):
                break
            attempt += 1

        backup_path = relative[:-len(name)] + backup
        self.report("conflicts", f"Conflict ({reason}) {relative!r} · Keep both versions using {backup_path!r}")
        source_label = "Left" if source == left else "Right"
        for parent, label, saved in zip((left, right), ("Left", "Right"), existing):
            if saved is None:
                direction = f"{source_label} → {label}" if parent != source else f"{label} (save conflict copy)"
                self.transfer(source, parent, name, backup, info, direction, backup_path)
        handled_conflicts.add(backup)

    def transfer(self, source, destination, name, target_name, info, direction, relative, *, replace=None):
        if not self.preview:
            def progress(copied, size):
                self.send({"progress": f"{direction} {relative!r} · {copied:,} / {size:,} bytes"})

            try:
                if target_name == name and replace is None:
                    copy_file(source, destination, name, info, progress)
                else:
                    copy_file(source, destination, name, info, progress, target_name=target_name, replace=replace)
            finally:
                self.send({"progress": ""})
        symbol = ">fc......" if replace is not None else ">f+++++++"
        self.report("files", f"{symbol} {direction} {relative!r}")

    def copy_missing(self, left, right, name, relative, a, b):
        source, destination, info, direction = (left, right, a, "Left → Right") if a else (
            right, left, b, "Right → Left"
        )
        if stat.S_ISREG(info.st_mode):
            self.transfer(source, destination, name, name, info, direction, relative)
            return

        if self.preview:
            self.report("directories", f"cd+++++++ {direction} {relative!r}")
            with open_directory(name, source) as child:
                first, second = (child, None) if a else (None, child)
                self.walk(first, second, f"{relative}/")
            return

        os.mkdir(name, 0o700, dir_fd=destination)
        self.report("directories", f"cd+++++++ {direction} {relative!r}")
        with open_directory(name, source) as original, open_directory(name, destination) as new:
            first, second = (original, new) if a else (new, original)
            self.walk(first, second, f"{relative}/")
            os.fchmod(new, stat.S_IMODE(info.st_mode))
            os.utime(new, ns=(info.st_atime_ns, info.st_mtime_ns))


class Handler(BaseHTTPRequestHandler):
    page = PAGE
    operation_type = FolderSync

    @property
    def local_host(self):
        return f"127.0.0.1:{self.server.server_port}"

    def reply_headers(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def reply(self, status, content, content_type="application/json; charset=utf-8"):
        body = json.dumps(content).encode() if isinstance(content, dict) else content
        self.reply_headers(status, content_type, len(body))
        self.wfile.write(body)

    def stream_sync(self, left, right, checksum, *, preview):
        connected = True

        def send_event(event):
            nonlocal connected
            if connected:
                try:
                    self.wfile.write((json.dumps(event) + "\n").encode())
                except OSError:
                    # Keep the operation running and hold the lock until it finishes.
                    connected = False

        try:
            self.reply_headers(200, "application/x-ndjson; charset=utf-8")
        except OSError:
            connected = False
        send_event({"started": True})
        operation = self.operation_type(preview=preview, checksum=checksum, send=send_event)
        try:
            with open_directory(left) as left_fd, open_directory(right) as right_fd:
                operation.walk(left_fd, right_fd)
        except (OSError, RuntimeError) as error:
            operation.report_error(error)
        send_event({"summary": operation.counts, "failed": operation.failed})

    def do_GET(self):
        if self.headers.get("Host") != self.local_host:
            self.reply(403, {"error": "Open the app using the local address printed in Terminal."})
        elif self.path == "/":
            self.reply(200, self.page.read_bytes(), "text/html; charset=utf-8")
        else:
            self.reply(404, {"error": "Page not found."})

    def do_POST(self):
        if self.headers.get("Host") != self.local_host or self.headers.get("Origin") != f"http://{self.local_host}":
            self.reply(403, {"error": "This action must come from the local Folder Sync page."})
            return
        if self.path not in ("/choose", "/preview", "/sync"):
            self.reply(404, {"error": "Unknown action."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < size <= MAX_REQUEST_BYTES:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            self.reply(400, {"error": "Invalid request."})
            return

        if not OPERATION.acquire(blocking=False):
            self.reply(409, {"error": "Another action is running. Wait for it to finish."})
            return
        try:
            try:
                if self.path == "/choose":
                    result = choose_folder()
                else:
                    settings = sync_settings(data)
            except (OSError, ValueError, RuntimeError) as error:
                self.reply(400, {"error": str(error)})
                return
            if self.path == "/choose":
                self.reply(200, result)
            else:
                self.stream_sync(*settings, preview=self.path == "/preview")
        finally:
            OPERATION.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Print the local address without opening the browser.")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print(f"Folder Sync is running at {address}  (Ctrl-C to stop)", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
