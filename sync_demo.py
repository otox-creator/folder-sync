#!/usr/bin/env python3
"""Open Folder Sync on disposable copies of a generated binary fixture."""

import argparse
import html
import math
import shutil
import time
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from folder_sync import FolderSync, Handler, PAGE


def serve_demo(fixture, *, delay, open_browser):
    with TemporaryDirectory(prefix="folder-sync-demo-") as temporary:
        workspace = Path(temporary).resolve()
        page = PAGE.read_text(encoding="utf-8")
        for side in ("left", "right"):
            folder = workspace / side
            shutil.copytree(fixture / side, folder, symlinks=True)
            page = page.replace(f'id="{side}" type="text"',
                                f'id="{side}" type="text" value="{html.escape(str(folder), quote=True)}"', 1)
        page = page.replace("<h1>Folder Sync</h1>", "<h1>Folder Sync simulation</h1>", 1)
        demo_page = workspace / "index.html"
        demo_page.write_text(page, encoding="utf-8")

        class DemoOperation(FolderSync):
            def report(self, category, line):
                super().report(category, line)
                if delay:
                    time.sleep(delay)

        class DemoHandler(Handler):
            page = demo_page
            operation_type = DemoOperation

        with ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler) as server:
            address = f"http://127.0.0.1:{server.server_port}/"
            print(f"Live simulation at {address}  (Ctrl-C to stop)", flush=True)
            if open_browser:
                webbrowser.open(address)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, help="A folder containing left and right sample folders.")
    parser.add_argument("--delay", type=float, default=0.01, help="Seconds of demo pacing per result line.")
    parser.add_argument("--no-browser", action="store_true", help="Print the local address without opening the browser.")
    args = parser.parse_args()
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be a finite nonnegative number.")
    try:
        serve_demo(args.fixture, delay=args.delay, open_browser=not args.no_browser)
    except OSError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
