#!/usr/bin/env python3
"""Draw two reproducible sets from a local corpus and copy binary variants."""

import argparse
import json
import os
import random
import secrets
from pathlib import Path


MODES = ("truncate", "append", "edit")
CHUNK_SIZE = 1024 * 1024


def copy_variant(source, target, mode="copy", amount=1):
    """Create a new file from source, retaining its original modification time."""
    if mode not in (*MODES, "copy"):
        raise ValueError(f"Unknown variant {mode!r}.")
    with source.open("rb") as original:
        info = os.fstat(original.fileno())
        size = info.st_size
        if mode in ("truncate", "append") and not 0 < amount <= size:
            raise ValueError(f"For {mode}, choose a byte count from 1 to {size}.")
        if mode == "edit" and size == 0:
            raise ValueError("An empty file has no byte to edit.")

        limit = size - amount if mode == "truncate" else size
        with target.open("xb") as output:
            offset = 0
            while offset < limit:
                chunk = original.read(min(CHUNK_SIZE, limit - offset))
                if not chunk:
                    raise OSError(f"Input shrank while reading {source}.")
                if mode == "edit" and offset <= size // 2 < offset + len(chunk):
                    index = size // 2 - offset
                    chunk = chunk[:index] + bytes([chunk[index] ^ 1]) + chunk[index + 1:]
                output.write(chunk)
                offset += len(chunk)
            if mode == "append":
                original.seek(0)
                remaining = amount
                while remaining:
                    chunk = original.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise OSError(f"Input shrank while reading {source}.")
                    output.write(chunk)
                    remaining -= len(chunk)
            output.flush()
            os.utime(output.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))


def create_fixture(source, output, *, pattern, count, shared, changes, seed):
    source = source.resolve(strict=True)
    resolved_output = output.resolve()
    if not source.is_dir():
        raise ValueError("The source must be a folder.")
    if any(path.exists() and path.samefile(source) for path in (resolved_output, *resolved_output.parents)):
        raise ValueError("Choose a new output folder outside the source.")
    if not (count > 0 and 0 <= changes <= shared <= count):
        raise ValueError("Choose a positive count and ensure changes ≤ shared ≤ count.")
    population = []
    for folder, directories, filenames in os.walk(source):
        parent = Path(folder)
        directories[:] = [name for name in directories if not (parent / name).is_symlink()]
        for name in filenames:
            path = parent / name
            if path.match(pattern) and not path.is_symlink() and path.is_file() and path.stat().st_size:
                population.append(path.relative_to(source))
    population.sort()
    if not population:
        raise ValueError(f"No nonempty regular files match {pattern!r} under {source}.")

    rng = random.Random(seed)
    edits = {}
    for index, slot in enumerate(rng.sample(range(shared), changes)):
        mode = MODES[index % len(MODES)]
        side = ("left", "right")[(index // len(MODES)) % 2]
        edits[slot] = (side, mode)

    output.mkdir(parents=True, exist_ok=False)
    for side in ("left", "right"):
        (output / side).mkdir()
    records = []
    for slot in range(2 * count - shared):
        original = rng.choice(population)
        relative = original.with_name(f"{slot + 1:06d}{original.suffix}")
        if slot < shared:
            sides = ("left", "right")
        else:
            sides = ("left",) if slot < count else ("right",)
        record = {"source": original.as_posix(), "path": relative.as_posix(), "variants": {}}
        changed_side, change = edits.get(slot, (None, "copy"))
        for side in sides:
            mode = change if side == changed_side else "copy"
            target = output / side / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            amount = 0
            if mode in ("append", "truncate"):
                amount = rng.randint(1, min(128, (source / original).stat().st_size))
            copy_variant(source / original, target, mode, amount)
            record["variants"][side] = {"mode": mode, "bytes": amount}
        records.append(record)

    manifest = {
        "seed": seed, "pattern": pattern, "source_files": len(population), "files_per_side": count,
        "shared_paths": shared, "changed_paths": changes, "samples": records,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Make left and right sample folders in a new output directory.")
    create.add_argument("source", type=Path)
    create.add_argument("output", type=Path)
    create.add_argument("--glob", default="*", help="Select files by glob (default: all nonempty regular files).")
    create.add_argument("--count", type=int, default=1000, help="Number of files on each side (default: 1000).")
    create.add_argument("--shared", type=int, help="Number of shared paths (default: two-thirds).")
    create.add_argument("--changes", type=int, help="Number of shared files to change on one side (default: 30%%).")
    create.add_argument("--seed", type=int, help="Seed for a repeatable sample (default: random).")
    for mode in MODES:
        variant = commands.add_parser(mode, help=f"Apply {mode} and write the result to a new file.")
        variant.add_argument("source", type=Path)
        variant.add_argument("output", type=Path)
        if mode != "edit":
            variant.add_argument("--bytes", type=int, default=16, help="Bytes to remove or repeat (default: 16).")
    args = parser.parse_args()
    try:
        if args.command == "create":
            shared = args.shared if args.shared is not None else args.count * 2 // 3
            changes = args.changes if args.changes is not None else shared * 3 // 10
            seed = args.seed if args.seed is not None else secrets.randbits(64)
            manifest = create_fixture(
                args.source, args.output, pattern=args.glob, count=args.count,
                shared=shared, changes=changes, seed=seed,
            )
            print(f"Created {args.output.resolve()} with {manifest['files_per_side']:,} files on each side.")
            print(f"Seed {seed} · {shared:,} shared paths · {changes:,} intentional conflicts")
        else:
            copy_variant(args.source, args.output, args.command, getattr(args, "bytes", 0))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
