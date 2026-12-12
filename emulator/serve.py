#!/usr/bin/env python3
"""Serves the emulator page on this computer only:  emulator/serve.py [--port 8137]  ->  http://localhost:8137"""

import argparse
import functools
import http.server
from pathlib import Path

WEB = Path(__file__).resolve().parent / "web"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".wasm": "application/wasm", ".js": "text/javascript", ".mjs": "text/javascript"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # a rebuilt image is picked up by a reload
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8137)
    args = parser.parse_args()
    if not (WEB / "firmware.wasm").exists():
        raise SystemExit("No firmware image yet: run emulator/build.py first.")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), functools.partial(Handler, directory=str(WEB)))
    print(f"Ostinatix emulator: http://localhost:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
