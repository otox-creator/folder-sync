import json
import os
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from binary_fixture import copy_variant, create_fixture


class BinaryFixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.sample = self.source / "wave.wav"
        self.data = bytes(range(128))
        self.sample.write_bytes(self.data)
        os.utime(self.sample, (1_700_000_000, 1_700_000_000))

    def test_variants_keep_mtime_and_leave_the_original_untouched(self):
        expected = {
            "truncate": self.data[:-16],
            "append": self.data + self.data[:16],
            "edit": self.data[:64] + bytes([65]) + self.data[65:],
        }
        for mode, data in expected.items():
            with self.subTest(mode=mode):
                path = self.root / mode
                copy_variant(self.sample, path, mode, amount=16)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(path.stat().st_mtime_ns, self.sample.stat().st_mtime_ns)
                with self.assertRaises(FileExistsError):
                    copy_variant(self.sample, path, mode, amount=16)
                self.assertEqual(path.read_bytes(), data)
        self.assertEqual(self.sample.read_bytes(), self.data)

    def test_fixture_is_seeded_and_has_the_requested_overlap(self):
        (self.source / "linked.wav").symlink_to(self.sample.name)
        (self.source / "empty.wav").touch()
        (self.source / "notes.txt").write_text("excluded", encoding="utf-8")
        roots = [self.root / name for name in ("one", "two")]
        manifests = [
            create_fixture(self.source, root, pattern="*.wav", count=10, shared=6, changes=6, seed=42)
            for root in roots
        ]
        self.assertEqual(manifests[0], manifests[1])
        self.assertEqual(manifests[0]["source_files"], 1)
        for root, manifest in zip(roots, manifests):
            self.assertEqual(json.loads((root / "manifest.json").read_text(encoding="utf-8")), manifest)
            paths = [
                {path.relative_to(root / side) for path in (root / side).rglob("*.wav")}
                for side in ("left", "right")
            ]
            self.assertEqual([len(group) for group in paths], [10, 10])
            self.assertEqual(len(paths[0] & paths[1]), 6)
            variants = Counter(variant["mode"] for record in manifest["samples"] for variant in record["variants"].values())
            self.assertEqual(variants, dict(copy=14, truncate=2, append=2, edit=2))

    def test_invalid_requests_do_not_create_output(self):
        output = self.root / "missing"
        with self.assertRaises(ValueError):
            copy_variant(self.sample, output, "append", amount=len(self.data) + 1)
        self.assertFalse(output.exists())
        with self.assertRaises(ValueError):
            create_fixture(self.source, self.source / "new", pattern="*", count=1, shared=1, changes=1, seed=42)
        self.assertFalse((self.source / "new").exists())
