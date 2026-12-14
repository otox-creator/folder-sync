import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import patch

import folder_sync


def write(folder, name, content, modified=1_700_000_000):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (modified, modified))
    return path


def backup_name(name, content, attempt=0):
    return folder_sync.conflict_filename(name, hashlib.sha256(content).digest(), attempt)


class TreeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.left = self.root / "left"
        self.right = self.root / "right"
        self.left.mkdir()
        self.right.mkdir()

    def walk(self, *, preview=True, checksum=True):
        events = []
        operation = folder_sync.FolderSync(preview=preview, checksum=checksum, send=events.append)
        with folder_sync.open_directory(self.left) as a, folder_sync.open_directory(self.right) as b:
            operation.walk(a, b)
        return operation, [item["line"] for item in events if "line" in item]

    def test_preview_copy_both_ways_and_repeat(self):
        original = write(self.left, "Kit/kick.wav", b"kick")
        original.chmod(0o640)
        (self.left / "empty").mkdir()
        write(self.right, "snare.wav", b"snare")
        preview, lines = self.walk()
        self.assertEqual(preview.counts, dict(files=2, directories=2, conflicts=0, skipped=0))
        self.assertTrue(any("Left → Right" in line for line in lines))
        self.assertTrue(any("Right → Left" in line for line in lines))
        self.assertFalse((self.right / "Kit").exists())
        self.assertFalse((self.left / "snare.wav").exists())

        sync, _ = self.walk(preview=False)
        self.assertFalse(sync.failed)
        self.assertEqual(sync.counts, preview.counts)
        copy = self.right / "Kit/kick.wav"
        self.assertEqual(copy.read_bytes(), b"kick")
        self.assertFalse(original.samefile(copy))
        self.assertEqual(copy.stat().st_mtime_ns, original.stat().st_mtime_ns)
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o640)
        self.assertEqual((self.left / "snare.wav").read_bytes(), b"snare")
        self.assertTrue((self.right / "empty").is_dir())
        self.assertEqual(self.walk(preview=False)[0].counts, dict(files=0, directories=0, conflicts=0, skipped=0))

        copy.unlink()
        self.assertEqual(self.walk(preview=False)[0].counts["files"], 1)
        self.assertEqual(copy.read_bytes(), b"kick")

    def test_checksums_and_fast_comparison_report_correct_reasons(self):
        original = write(self.left, "same-size", b"old")
        changed = write(self.right, "same-size", b"new")
        write(self.left, "size", b"a")
        write(self.right, "size", b"ab")
        write(self.left, "timestamp", b"a")
        write(self.right, "timestamp", b"a", modified=1_700_000_001)

        checked, lines = self.walk()
        self.assertEqual((checked.counts["conflicts"], checked.counts["files"]), (2, 6))
        self.assertTrue(any("Conflict (different contents) 'same-size'" in line for line in lines))
        self.assertTrue(any("Conflict (different sizes) 'size'" in line for line in lines))
        self.assertFalse((self.right / backup_name("same-size", b"new")).exists())
        self.assertEqual((original.read_bytes(), changed.read_bytes()), (b"old", b"new"))
        quick, lines = self.walk(checksum=False)
        self.assertEqual(quick.counts["conflicts"], 1)
        self.assertTrue(any("Conflict (different sizes) 'size'" in line for line in lines))

        sync, _ = self.walk(preview=False)
        self.assertFalse(sync.failed)
        self.assertEqual(sync.counts, checked.counts)
        for folder in (self.left, self.right):
            self.assertEqual((folder / "same-size").read_bytes(), b"old")
            self.assertEqual((folder / backup_name("same-size", b"new")).read_bytes(), b"new")
            self.assertEqual((folder / "size").read_bytes(), b"a")
            self.assertEqual((folder / backup_name("size", b"ab")).read_bytes(), b"ab")
        self.assertEqual(self.walk()[0].counts, dict(files=0, directories=0, conflicts=0, skipped=0))

    def test_existing_conflict_name_remains_untouched(self):
        write(self.left, "clip.wav", b"left")
        write(self.right, "clip.wav", b"right")
        occupied = backup_name("clip.wav", b"right")
        write(self.left, occupied, b"unrelated")
        expected = backup_name("clip.wav", b"right", attempt=1)
        preview, lines = self.walk()
        self.assertEqual(preview.counts["files"], 4)
        self.assertTrue(any(expected in line for line in lines))
        self.assertEqual(self.walk(preview=False)[0].counts, preview.counts)
        for folder in (self.left, self.right):
            self.assertEqual((folder / "clip.wav").read_bytes(), b"left")
            self.assertEqual((folder / occupied).read_bytes(), b"unrelated")
            self.assertEqual((folder / expected).read_bytes(), b"right")

    def test_failed_conflict_replacement_keeps_originals_and_reuses_backups(self):
        write(self.left, "clip.wav", b"left")
        write(self.right, "clip.wav", b"right")
        backup = backup_name("clip.wav", b"right")
        with patch.object(folder_sync.os, "replace", side_effect=OSError("replacement failed")):
            failed, lines = self.walk(preview=False)
        self.assertTrue(failed.failed)
        self.assertTrue(any("replacement failed" in line for line in lines))
        self.assertEqual((self.left / "clip.wav").read_bytes(), b"left")
        self.assertEqual((self.right / "clip.wav").read_bytes(), b"right")
        for folder in (self.left, self.right):
            self.assertEqual(sorted(path.name for path in folder.iterdir()), sorted(("clip.wav", backup)))
            self.assertEqual((folder / backup).read_bytes(), b"right")

        (self.right / backup).unlink()  # A retry may find a saved copy on only one side.
        preview, _ = self.walk()
        self.assertEqual(preview.counts["files"], 2)
        self.assertEqual(self.walk(preview=False)[0].counts, preview.counts)
        self.assertEqual((self.right / "clip.wav").read_bytes(), b"left")
        self.assertEqual((self.right / backup).read_bytes(), b"right")

    def test_symlinks_block_both_sides_including_subtrees(self):
        outside = write(self.root, "outside/untouched", b"outside")
        (self.left / "outside-link").symlink_to(outside.parent, target_is_directory=True)
        write(self.right, "outside-link/nested", b"real directory")
        (self.right / "broken").symlink_to("missing")
        write(self.left, "broken", b"real file")
        (self.left / "relative-link").symlink_to("broken")
        sync, lines = self.walk(preview=False)
        self.assertFalse(sync.failed)
        self.assertEqual(sync.counts, dict(files=0, directories=0, conflicts=0, skipped=3))
        self.assertTrue(all(line.startswith("Skipped symlink path") for line in lines))
        self.assertEqual(list(outside.parent.iterdir()), [outside])
        self.assertEqual((self.right / "outside-link/nested").read_bytes(), b"real directory")
        self.assertEqual((self.left / "broken").read_bytes(), b"real file")
        self.assertTrue((self.right / "broken").is_symlink())
        self.assertFalse((self.right / "relative-link").exists())
        self.assertFalse((self.right / "relative-link").is_symlink())

    def test_file_and_directory_collision_preserves_both(self):
        write(self.left, "collision", b"file")
        write(self.right, "collision/child", b"child")
        write(self.left, "other/child", b"directory wins")
        write(self.right, "other", b"other file")
        before, _ = self.walk()
        self.assertEqual(before.counts, dict(files=6, directories=2, conflicts=2, skipped=0))
        sync, lines = self.walk(preview=False)
        self.assertFalse(sync.failed)
        self.assertEqual(sync.counts, before.counts)
        self.assertTrue(any("Conflict (file and folder) 'collision'" in line for line in lines))
        for folder in (self.left, self.right):
            self.assertEqual((folder / "collision/child").read_bytes(), b"child")
            self.assertEqual((folder / backup_name("collision", b"file")).read_bytes(), b"file")
            self.assertEqual((folder / "other/child").read_bytes(), b"directory wins")
            self.assertEqual((folder / backup_name("other", b"other file")).read_bytes(), b"other file")
        self.assertEqual(self.walk()[0].counts, dict(files=0, directories=0, conflicts=0, skipped=0))

    def test_case_alias_visits_same_directory_pair_once(self):
        write(self.left, "Mix/clip", b"sound")
        (self.right / "mix").mkdir()
        if not (self.right / "Mix").is_dir():
            self.skipTest("This case requires a case-insensitive filesystem")
        preview, _ = self.walk()
        sync, _ = self.walk(preview=False)
        self.assertEqual(preview.counts, dict(files=1, directories=0, conflicts=0, skipped=0))
        self.assertEqual(sync.counts, preview.counts)
        self.assertEqual((self.right / "mix/clip").read_bytes(), b"sound")

    def test_failed_copy_removes_partial_output_and_continues(self):
        write(self.left, "a-fails", b"must never stay partially copied")
        write(self.left, "b-works", b"keep going")
        real_open = folder_sync.open_file

        class BadRead:
            calls = 0

            def read(self, size):
                self.calls += 1
                if self.calls == 1:
                    return b"partial"
                raise OSError("simulated read failure")

        @contextmanager
        def faulty_open(parent, name, info):
            if name == "a-fails":
                yield BadRead()
            else:
                with real_open(parent, name, info) as file:
                    yield file

        with patch.object(folder_sync, "open_file", faulty_open):
            run, lines = self.walk(preview=False)
        self.assertTrue(run.failed)
        self.assertIn("simulated read failure", lines[0])
        self.assertFalse((self.right / "a-fails").exists())
        self.assertEqual(list(self.right.iterdir()), [self.right / "b-works"])
        self.assertEqual((self.right / "b-works").read_bytes(), b"keep going")
        self.assertFalse(self.walk(preview=False)[0].failed)
        self.assertEqual((self.right / "a-fails").read_bytes(), (self.left / "a-fails").read_bytes())

    def test_destination_created_after_staging_began_wins(self):
        write(self.left, "track", b"original")
        real_open = folder_sync.open_file

        @contextmanager
        def late_destination(parent, name, info):
            self.assertFalse((self.right / "track").exists())
            write(self.right, "track", b"arrived during sync")
            with real_open(parent, name, info) as file:
                yield file

        with folder_sync.open_directory(self.left) as a, folder_sync.open_directory(self.right) as b:
            with patch.object(folder_sync, "open_file", late_destination), self.assertRaises(FileExistsError):
                folder_sync.copy_file(a, b, "track", folder_sync.entry_stat(a, "track"), lambda *_: None)
        other = self.right / "track"
        self.assertEqual(other.read_bytes(), b"arrived during sync")
        self.assertEqual(list(self.right.iterdir()), [other])

    def test_hard_link_publication_fallback_is_exclusive_and_cleans_up(self):
        write(self.left, "track", b"original")
        with patch.object(folder_sync, "rename_no_replace", None):
            sync, _ = self.walk(preview=False)
            self.assertFalse(sync.failed)
            self.assertEqual(sync.counts["files"], 1)
            with folder_sync.open_directory(self.left) as a, folder_sync.open_directory(self.right) as b:
                with self.assertRaises(FileExistsError):
                    folder_sync.copy_file(a, b, "track", folder_sync.entry_stat(a, "track"), lambda *_: None)
        self.assertEqual(list(self.right.iterdir()), [self.right / "track"])
        self.assertEqual((self.right / "track").read_bytes(), b"original")

    def test_abrupt_exit_leaves_only_staging_for_copy_and_conflict_backup(self):
        content = b"wave" * 2_048
        write(self.left, "track", content)
        crash_during_copy = dedent('''
            import os
            import sys
            from contextlib import contextmanager
            import folder_sync

            class InterruptedReader:
                def __init__(self, file):
                    self.file = file
                    self.started = False

                def read(self, size):
                    if self.started:
                        os._exit(73)
                    self.started = True
                    return self.file.read(size)

            original_open = folder_sync.open_file

            @contextmanager
            def open_interrupted(*args):
                with original_open(*args) as file:
                    yield InterruptedReader(file)

            folder_sync.open_file = open_interrupted
            folder_sync.CHUNK_SIZE = 4_096
            with folder_sync.open_directory(sys.argv[1]) as source, folder_sync.open_directory(sys.argv[2]) as dest:
                info = folder_sync.entry_stat(source, "track")
                folder_sync.copy_file(source, dest, "track", info, lambda *_: None, target_name=sys.argv[3])
        ''')
        for target in ("track", backup_name("track", content)):
            with self.subTest(target=target):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", crash_during_copy, str(self.left), str(self.right), target],
                    cwd=Path(folder_sync.__file__).resolve().parent, capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, 73, result.stderr.decode(errors="replace"))
                self.assertFalse((self.right / target).exists())

        staged = list(self.right.iterdir())
        self.assertEqual(len(staged), 2)
        self.assertTrue(all(folder_sync.TEMP_COPY_NAME.fullmatch(path.name) for path in staged))
        self.assertEqual(self.walk()[0].counts, dict(files=1, directories=0, conflicts=0, skipped=2))
        self.assertFalse(self.walk(preview=False)[0].failed)
        self.assertEqual((self.right / "track").read_bytes(), content)
        self.assertFalse(any((self.left / path.name).exists() for path in staged))

    def test_rejects_same_nested_and_aliased_roots(self):
        nested = self.left / "nested"
        nested.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(self.left, target_is_directory=True)
        for pair in ((self.left, self.left), (self.left, nested), (nested, self.left), (alias, self.left)):
            with self.subTest(pair=pair), self.assertRaisesRegex(ValueError, "separate folders"):
                folder_sync.sync_settings(dict(left=str(pair[0]), right=str(pair[1])))


class LocalRequest:
    """Feed bytes to the real HTTP handler without binding a socket."""

    def __init__(self, inbound):
        self.input = BytesIO(inbound)
        self.output = BytesIO()

    def makefile(self, mode, buffering):
        return self.input

    def sendall(self, data):
        self.output.write(data)


class HttpTests(unittest.TestCase):
    host = "127.0.0.1:8080"

    def request(self, path, body=b"{}", *, origin=None, host=None):
        headers = [
            f"POST {path} HTTP/1.1", f"Host: {host or self.host}",
            f"Origin: {origin or 'http://' + self.host}", "Content-Type: application/json",
            f"Content-Length: {len(body)}", "", "",
        ]
        socket = LocalRequest("\r\n".join(headers).encode() + body)
        with patch.object(folder_sync.Handler, "log_message"):
            folder_sync.Handler(socket, ("127.0.0.1", 12345), SimpleNamespace(server_port=8080))
        header, data = socket.output.getvalue().split(b"\r\n\r\n", 1)
        return header, [json.loads(line) for line in data.splitlines()]

    def test_rejects_cross_origin_invalid_body_and_busy_request(self):
        self.assertIn(b"403 Forbidden", self.request("/sync", origin="null")[0])
        self.assertIn(b"403 Forbidden", self.request("/sync", host="other.example")[0])
        self.assertIn(b"400 Bad Request", self.request("/preview", b"[")[0])
        with folder_sync.OPERATION:
            self.assertIn(b"409 Conflict", self.request("/preview")[0])

    def test_results_stream_from_the_real_http_handler(self):
        with TemporaryDirectory() as temporary:
            left = Path(temporary) / "left"
            right = Path(temporary) / "right"
            right.mkdir()
            write(left, "sound.wav", b"wave")
            payload = json.dumps(dict(left=str(left), right=str(right))).encode()
            for action in ("preview", "sync"):
                header, rows = self.request(f"/{action}", payload)
                self.assertIn(b"200 OK", header)
                self.assertIn(b"application/x-ndjson", header)
                self.assertEqual(rows[0], {"started": True})
                self.assertEqual(rows[-1], dict(summary=dict(files=1, directories=0, conflicts=0, skipped=0), failed=False))
                self.assertEqual((right / "sound.wav").exists(), action == "sync")
