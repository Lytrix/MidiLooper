#!/usr/bin/env python3
"""Builds the browser emulator: the engine firmware (src/main.cpp, unchanged) to WebAssembly.

    emulator/build.py            build web/firmware.wasm
    emulator/build.py --setup    install the compiler first (Zig, into emulator/.toolchain; ~430 MB)
    emulator/build.py --manual   build, then write the manual's self-contained copy (docs/handbook/dist/emulator)

The compiler is Zig's bundled clang with its WASI libc and libc++ (no system-wide install).
"""

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
import venv
from datetime import date
from pathlib import Path

EMU = Path(__file__).resolve().parent
ROOT = EMU.parent
TOOLCHAIN = EMU / ".toolchain"
OUT = EMU / "web" / "firmware.wasm"

SOURCES = [
    EMU / "src" / "emu_firmware.cpp",
    EMU / "src" / "emu_hal.cpp",
    EMU / "src" / "emu_card.cpp",
    ROOT / "lib" / "SSD1322_OLED" / "src" / "SSD1322.cpp",
    ROOT / "lib" / "SSD1322_OLED" / "src" / "SSD1322_GFX.cpp",
]
INCLUDES = [
    EMU / "shim",  # first: Arduino.h, SD.h, SPI.h, USBHost_t36.h, Encoder.h, EEPROM.h
    EMU / "src",
    ROOT / "include",
    ROOT / "src",
    ROOT / "lib" / "SSD1322_OLED" / "include",
    ROOT / "lib" / "SSD1322_OLED" / "lib" / "Fonts",
]
FLAGS = [
    "-target", "wasm32-wasi",
    "-mexec-model=reactor",
    "-std=gnu++17",
    "-O2",
    "-fno-exceptions",
    "-fno-rtti",
    "-DENGINE_FIRMWARE=1",
    "-DUSB_MIDI_SERIAL",
    "-D__IMXRT1062__",  # the display library's DMA frame path, as on the device
    "-DARDUINO=10819",
    "-Wno-unknown-attributes",
    "-Wno-keyword-macro",
    "-Wl,-z,stack-size=1048576",
    "-Wl,--strip-all",  # no symbol names: the image is downloaded by the manual's readers
]
# The manual's copy (docs/handbook/dist/emulator/index.html) is one self-contained file: a browser runs neither
# module scripts nor a worker script from a page opened as a file, and the manual is read that way too.
WORKER_SCRIPTS = ["build-info.js", "firmware-host.js", "worker.js"]
PAGE_SCRIPTS = ["build-info.js", "firmware-host.js", "panel-map.js", "panel.generated.js", "app.js"]
MODULE_TAG = '<script type="module" src="app.js"></script>'
IMPORT = re.compile(r"^import\s[^;]*;[ \t]*\n", re.M)
EXPORT = re.compile(r"^export\s+", re.M)
MANUAL = ROOT / "docs" / "handbook" / "dist" / "emulator"


def python() -> Path:
    return TOOLCHAIN / "bin" / "python"


def setup() -> None:
    if not python().exists():
        venv.create(TOOLCHAIN, with_pip=True)
    subprocess.check_call([python(), "-m", "pip", "install", "--quiet", "ziglang"])


def build() -> int:
    if not python().exists():
        print("No compiler: run emulator/build.py --setup first.", file=sys.stderr)
        return 2
    cmd = [str(python()), "-m", "ziglang", "c++", *FLAGS]
    for inc in INCLUDES:
        cmd += ["-I", str(inc)]
    cmd += [str(s) for s in SOURCES] + ["-o", str(OUT)]
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        return result.returncode
    digest = hashlib.sha256(OUT.read_bytes()).hexdigest()
    info = {"revision": revision(), "sha256": digest[:16], "bytes": OUT.stat().st_size, "built": date.today().isoformat()}
    (OUT.parent / "build-info.js").write_text(
        "// Written by emulator/build.py: the firmware this image was built from.\n"
        f"export const BUILD = {json.dumps(info)};\n")
    print(f"{OUT.relative_to(ROOT)}  {OUT.stat().st_size:,} bytes  sha256 {digest[:16]}  firmware {info['revision']}")
    return 0


def revision() -> str:
    """The firmware's commit; `+` when the sources the image is built from differ from it."""
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = git("status", "--porcelain", "--untracked-files=no", "--", "src", "include", "lib", "emulator/src", "emulator/shim")
    return (git("rev-parse", "--short=8", "HEAD") or "unknown") + ("+" if dirty else "")


def joined(names: list) -> str:
    """The modules as one script: in dependency order, their imports and exports dropped, in a scope of their own."""
    source = "\n".join((EMU / "web" / name).read_text() for name in names)
    source = EXPORT.sub("", IMPORT.sub("", source))
    if re.search(r"^(import|export)\b", source, re.M) or "</script" in source:
        raise SystemExit("emulator/build.py: a module statement or a script end tag the bundle cannot carry")
    return '(async () => {\n"use strict";\n' + source + "\n})();\n"


def publish() -> int:
    """Writes the manual's copy of the page."""
    page = (EMU / "web" / "index.html").read_text()
    if page.count(MODULE_TAG) != 1:
        print(f"emulator/web/index.html: expected one {MODULE_TAG}", file=sys.stderr)
        return 2
    inline = (f'<script type="text/plain" id="worker-source">{joined(WORKER_SCRIPTS)}</script>\n'
              f'<script type="application/octet-stream" id="firmware-image">{base64.b64encode(OUT.read_bytes()).decode()}</script>\n'
              f"<script>\n{joined(PAGE_SCRIPTS)}</script>")
    MANUAL.mkdir(parents=True, exist_ok=True)
    for stale in MANUAL.iterdir():
        if stale.is_file():
            stale.unlink()
    out = MANUAL / "index.html"
    out.write_text(page.replace(MODULE_TAG, inline))
    print(f"{out.relative_to(ROOT)}  {out.stat().st_size:,} bytes")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--setup", action="store_true", help="install the compiler into emulator/.toolchain first")
    parser.add_argument("--manual", action="store_true", help="then write the self-contained page into docs/handbook/dist/emulator")
    args = parser.parse_args()
    if args.setup:
        setup()
    return build() or (publish() if args.manual else 0)


if __name__ == "__main__":
    sys.exit(main())
