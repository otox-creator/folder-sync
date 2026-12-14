# Folder Sync

Folder Sync is an experimental macOS app for merging two folders. It copies missing files in both directions, puts both versions of a conflict on both sides, and skips paths occupied by symlinks. **Compare file contents** uses SHA-256 to compare same-size files on both sides. With it off, matching size and modification time are enough to skip a file.

Start the app with `python3 folder_sync.py`, choose the two folders, and run Preview before Sync.

Try the app on disposable copies first, and keep a separate backup of important files. Each file is written to a temporary sibling and takes its final name only when the copy completes. If the app is force-quit, the next run skips any `.folder-sync-*.partial` files left behind. Once Sync has stopped, you can delete those temporary files. Completed file operations stay in place after an interruption. If a volume cannot publish a new file without overwriting an existing entry, Sync reports an error for that path.

A file missing on one side is copied back from the other side. For a file conflict, the left version keeps the original filename and the right version is saved under a ` (conflict …)` filename in both folders before the original path on the right is updated. If a file and directory share a path, the directory keeps the original name and the file gets the conflict name. Preview lists the names and planned copies. Sync scans again, reports errors per path, and continues where it can. Symlinks and differences in metadata on existing files can remain after the merge.

## Waveform simulation

Put a local copy of the WAV files under `samples/`. The demo uses [Adventure Kid Waveforms](https://www.adventurekid.se/akrt/waveforms/adventure-kid-waveforms/), but the fixture tool can use any folder of binary files.

```sh
python3 binary_fixture.py create samples sync-test/waveform-example --glob '*.wav' --seed 42
python3 sync_demo.py sync-test/waveform-example
```

The first command creates two folders with 1,000 files each. It draws source samples with replacement, so several paths may contain copies of the same original. The shared paths include identical files, shortened files, files extended with their own bytes, and files with a one-byte edit that preserves size and modification time. The manifest records the original sample, output path, and edit for every copy. The altered files are test data and may be invalid WAVs.

The demo opens Folder Sync with disposable copies of both folders. Click **Preview**, then **Sync** to watch the results arrive. `--delay 0` runs at normal speed. The source and generated fixtures under `samples/` and `sync-test/` are excluded from Git.

## Standalone binary variants

Each command writes to a new file. `append` repeats bytes from the beginning of its input, `truncate` removes bytes from the end, and `edit` flips one bit in the middle.

```sh
python3 binary_fixture.py truncate input.bin shorter.bin --bytes 24
python3 binary_fixture.py append input.bin longer.bin --bytes 48
python3 binary_fixture.py edit input.bin same-size.bin
```

See `python3 binary_fixture.py create --help` for options to control the folder size, overlap, number of edits, and seed. The fixture tool needs only Python’s standard library and runs independently of Folder Sync.

## Tests and CI

Run the dependency-free regression suite with `python3 -B -m unittest discover -s tests -v`. It creates small temporary fixtures and exercises the merge, conflict rules, file-copy failures, and HTTP results.

The [GitHub Actions workflow](.github/workflows/ci.yml) runs on pushes, pull requests, and manual dispatch, with Python tests on macOS and Linux and browser smoke tests in Chromium and WebKit. Browser failures retain a screenshot and a Playwright trace. Browser setup is optional locally. The first command below installs Playwright in your test environment. The second downloads Playwright's Chromium build. On Linux, add `--with-deps` to the browser install command if system dependencies are missing.

```sh
python -m pip install playwright==1.66.0
python -m playwright install chromium
python -m tests.browser_smoke --browser chromium
```

If Chromium is already installed, you can skip the browser download and pass `--executable /path/to/Chromium` to the smoke test.

## License

Project code is distributed under the [MIT License](LICENSE). Adventure Kid Waveforms are available separately from their author.
