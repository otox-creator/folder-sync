# Folder Sync

Folder Sync is an experimental, local macOS app for merging two folders. The app uses Python's standard library. See [README.md](README.md) for user-facing behavior and setup.

## Behavior to preserve

- Preview reports proposed operations and leaves the folders untouched. Sync scans again and copies missing entries in either direction.
- Skip a relative path on both sides when either entry is a symbolic link. Never copy or follow that link.
- For conflicting files, save the right version under the same deterministic conflict name in both folders before replacing the right original with the left version. For a file and directory at the same path, save the file on both sides before letting the directory take that path.
- Stage every file beside its destination and publish it only after the copy completes. New paths use exclusive publication. A retry should skip unfinished staging files, reuse completed conflict backups, and keep processing independent entries after per-path errors.

## Testing and publishing

- Run `python3 -B -m unittest discover -s tests -v`. Use small disposable fixtures by default. Ask before running large tests or downloading local browsers or test dependencies. The browser jobs in GitHub Actions install their dependencies on the hosted runners.
- Keep `samples/`, `sync-test/`, and local test output out of Git. Before pushing, verify that both the author and committer use a GitHub no-reply address throughout the history being published.
- Update the result guide, README, and tests when changing merge behavior. Keep the two main controls, Preview and Sync.
