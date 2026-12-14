"""Exercise the local app in an actual browser with a disposable fixture."""

import argparse
import hashlib
import os
from contextlib import suppress
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

from folder_sync import Handler, conflict_filename


def verify(page, url, root):
    left = root / "left"
    right = root / "right"
    left.mkdir()
    right.mkdir()
    (left / "kick").write_bytes(b"kick")
    (right / "snare").write_bytes(b"snare")
    for folder, versions in ((left, b"old"), (right, b"new")):
        path = folder / "same-size"
        path.write_bytes(versions)
        os.utime(path, (1_700_000_000, 1_700_000_000))
    (left / "ignore").symlink_to("kick")

    page.goto(url)
    preview = page.get_by_role("button", name="Preview", exact=True)
    sync = page.get_by_role("button", name="Sync", exact=True)
    expect(preview).to_be_disabled()
    page.get_by_label("Left folder", exact=True).fill(str(left))
    page.get_by_label("Right folder", exact=True).fill(str(right))
    expect(sync).to_be_disabled()
    preview.click()
    status = page.get_by_role("status")
    expect(status).to_contain_text("Preview complete.")
    expect(page.locator("#activity")).to_contain_text("5 files and 0 folders to copy · 1 conflict · 1 path skipped")
    expect(page.locator("#output")).to_contain_text("Conflict (different contents)")
    backup = conflict_filename("same-size", hashlib.sha256(b"new").digest())
    expect(page.locator("#output")).to_contain_text(backup)
    assert not (right / "kick").exists()
    assert not (left / backup).exists() and not (right / backup).exists()

    compare = page.get_by_role("checkbox", name="Compare file contents")
    compare.uncheck()
    expect(sync).to_be_disabled()
    compare.check()
    preview.click()
    expect(status).to_contain_text("Preview complete.")
    sync.click()
    expect(status).to_contain_text("Sync complete.")
    expect(page.locator("#activity")).to_contain_text("5 files and 0 folders copied · 1 conflict · 1 path skipped")
    assert (right / "kick").read_bytes() == b"kick"
    assert (left / "snare").read_bytes() == b"snare"
    assert (left / "same-size").read_bytes() == b"old"
    assert (right / "same-size").read_bytes() == b"old"
    assert (left / backup).read_bytes() == (right / backup).read_bytes() == b"new"
    assert not (right / "ignore").is_symlink() and not (right / "ignore").exists()

    preview.click()
    expect(status).to_contain_text("Preview complete.")
    expect(page.locator("#activity")).to_contain_text("0 files and 0 folders to copy · 1 path skipped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "webkit"), default="chromium")
    parser.add_argument("--executable", type=Path, help="Use an existing browser executable.")
    parser.add_argument("--artifacts", type=Path, default=Path("test-results"))
    args = parser.parse_args()
    with TemporaryDirectory() as temporary, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with sync_playwright() as playwright:
                engine = getattr(playwright, args.browser)
                with engine.launch(executable_path=args.executable) as browser:
                    context = browser.new_context()
                    context.tracing.start(screenshots=True, snapshots=True)
                    page = context.new_page()
                    try:
                        verify(page, f"http://127.0.0.1:{server.server_port}/", Path(temporary))
                    except Exception:
                        args.artifacts.mkdir(parents=True, exist_ok=True)
                        with suppress(PlaywrightError):
                            page.screenshot(path=args.artifacts / "failure.png", timeout=3_000)
                        with suppress(PlaywrightError):
                            context.tracing.stop(path=args.artifacts / "trace.zip")
                        raise
                    else:
                        context.tracing.stop()
        finally:
            server.shutdown()
            thread.join()
    print(f"{args.browser}: Preview, Sync, conflict preservation, and repeat Preview passed.")


if __name__ == "__main__":
    main()
