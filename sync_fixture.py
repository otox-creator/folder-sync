#!/usr/bin/env python3
"""Create and verify disposable Folder Sync test folders."""

import argparse
import hashlib
import json
import os
import random
import re
import string
from pathlib import Path

from folder_sync import conflict_filename


ROOT = Path(__file__).resolve().with_name("sync-test")
ALPHABET = string.ascii_lowercase + string.digits
NAME_LENGTH = 6
FILE_COUNT = 50
SHARED_COUNT = 25
FILE_SIZE = 8
MODIFIED_AT = 1_700_000_000


def random_text(length):
    return "".join(random.choices(ALPHABET, k=length))


def unique_names(count):
    names = {}
    while len(names) < count:
        names[random_text(NAME_LENGTH)] = None
    return list(names)


def create(checksum_case):
    ROOT.mkdir(exist_ok=True)
    while True:
        run = ROOT / random_text(NAME_LENGTH)
        try:
            run.mkdir()
        except FileExistsError:
            continue
        break

    left_name, right_name = unique_names(2)
    names = unique_names(2 * FILE_COUNT - SHARED_COUNT)
    left = {name: random_text(FILE_SIZE) for name in names[:FILE_COUNT]}
    right = {name: left[name] for name in names[:SHARED_COUNT]}
    right.update({name: random_text(FILE_SIZE) for name in names[FILE_COUNT:]})
    if checksum_case:
        changed_name = names[0]
        original = left[changed_name]
        first = "b" if original[0] == "a" else "a"
        right[changed_name] = first + original[1:]

    manifest = {
        "left": {"name": left_name, "files": left},
        "right": {"name": right_name, "files": right},
    }
    for side in manifest.values():
        folder = run / side["name"]
        folder.mkdir()
        for name, content in side["files"].items():
            path = folder / name
            path.write_bytes(content.encode("ascii"))
            os.utime(path, (MODIFIED_AT, MODIFIED_AT))
        os.utime(folder, (MODIFIED_AT, MODIFIED_AT))
    (run / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(f"Fixture: {run.name}")
    print(f"Left:  {run / left_name}")
    print(f"Right: {run / right_name}")
    print(f"Both folders start with {FILE_COUNT} files of {FILE_SIZE} bytes each.")
    print(f"Expected: {FILE_COUNT - SHARED_COUNT} new files on each side after Sync.")
    if checksum_case:
        print(f"With Compare file contents on, both folders should get both versions of {changed_name}.")
    print(f"Verify after Preview: python3 sync_fixture.py verify {run.name} --before")
    print(f"Verify after Sync:    python3 sync_fixture.py verify {run.name}")


def check_folder(folder, expected):
    entries = {path.name: path for path in folder.iterdir()}
    problems = [f"Missing: {name}" for name in sorted(expected.keys() - entries.keys())]
    problems.extend(f"Unexpected: {name}" for name in sorted(entries.keys() - expected.keys()))
    for name in sorted(expected.keys() & entries.keys()):
        path = entries[name]
        if path.is_symlink() or not path.is_file() or path.read_bytes() != expected[name].encode("ascii"):
            problems.append(f"Different contents or file type: {name}")
    return problems


def verify(run_id, before):
    if not re.fullmatch(r"[a-z0-9]{6}", run_id):
        raise ValueError("Use the six-character fixture ID printed by create.")
    run = ROOT / run_id
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    left = manifest["left"]
    right = manifest["right"]
    expected_left = left["files"]
    expected_right = right["files"]
    if not before:
        merged = {**expected_right, **expected_left}
        for name in expected_left.keys() & expected_right.keys():
            if expected_left[name] != expected_right[name]:
                version = expected_right[name]
                digest = hashlib.sha256(version.encode("ascii")).digest()
                merged[conflict_filename(name, digest)] = version
        expected_left = expected_right = merged
    left_problems = check_folder(run / left["name"], expected_left)
    right_problems = check_folder(run / right["name"], expected_right)
    if not left_problems and not right_problems:
        print(f"PASS: Left has {len(expected_left)} files and right has {len(expected_right)}. All files match their expected contents.")
        return 0
    for side, problems in (("Left", left_problems), ("Right", right_problems)):
        for problem in problems:
            print(f"{side} | {problem}")
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create_command = commands.add_parser("create", help="Create a fresh pair of test folders.")
    create_command.add_argument("--checksum-case", action="store_true", help="Make one shared file differ only in contents.")
    verify_command = commands.add_parser("verify", help="Check a fixture after a two-way sync.")
    verify_command.add_argument("fixture", help="Six-character fixture ID printed by create.")
    verify_command.add_argument("--before", action="store_true", help="Verify the original state before syncing.")
    args = parser.parse_args()
    try:
        if args.command == "create":
            create(args.checksum_case)
            return 0
        return verify(args.fixture, args.before)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
