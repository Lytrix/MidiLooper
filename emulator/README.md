# Ostinatix emulator

The engine firmware (`src/main.cpp`, unchanged) compiled to WebAssembly and run in a browser tab, behind the hardware
project's panel. For trying the firmware without the board: the screen, record and playback, the edit modes, the serial
console, saving. It is not a timing gate — device timing is measured on the device
([`ENGINE_TIMING.md`](../docs/Guides/ENGINE_TIMING.md)).

## Run

```bash
emulator/build.py --setup   # once: a project-local compiler (Zig, ~430 MB) in emulator/.toolchain
emulator/build.py           # src/main.cpp -> emulator/web/firmware.wasm (about a minute)
emulator/serve.py           # http://localhost:8137, this computer only
```

`emulator/build.py --manual` also writes the manual's copy, `docs/handbook/dist/emulator/index.html`: one
self-contained page (scripts and image inline) that opens from a file as well. The *Browser emulator* chapter starts it ([manual notes](../docs/handbook/README.md#browser-emulator)).

Rebuild after a firmware change and reload the page. `node emulator/tools/smoke.mjs 3 '!ENGINE status'` boots the same
image headless on a virtual clock and prints its serial output.

## What runs

| Part | In the emulator |
|---|---|
| Firmware | `src/main.cpp` and every header it includes, compiled as they are (`ENGINE_FIRMWARE`, 32-bit as on the board) |
| Hardware | `shim/` (the Arduino / Teensy headers the firmware includes) and `src/emu_*.cpp` (time, MIDI ports, serial, EEPROM, the display transport, the card) |
| Display | the real `lib/SSD1322_OLED` drawing code; the frame it would send is shown in the panel's screen |
| Card | an in-memory card kept in the browser (IndexedDB). The device's card is never involved |
| Clock | the page's clock: the firmware's `loop()` runs in a worker in real time |

Ports: DIN, the computer (USB device) and the controller (USB host). The page's keyboard plays into the computer port;
the built-in synth plays the computer port's output; real ports can be attached with Web MIDI (*MIDI ports*).

Nothing is saved before `!ENGINE approve-saving`, as on the device (*Card and device → Approve saving*). The card can
be exported, imported and erased there.

## The panel

`web/panel.generated.js` is drawn by the hardware project's panel designer (`ostinatix-panel-editor.html`) in its
default setup. Regenerate it after the designer changes:

```bash
node emulator/tools/extract_panel.mjs "/path/to/MidiLooper/mockup/ostinatix-panel-editor.html"
```

The firmware has no driver for this panel yet: it reads the DROID controller. `web/panel-map.js` translates the
panel's ten keys, four knobs and LED rings into that controller's messages. **This mapping is the emulator's
assumption, not a decided panel design** — change it there.

| Panel | Sent to the firmware |
|---|---|
| REC, EDIT, TRACK | the controller's record, edit and track-switch buttons (short, double, long as on the controller) |
| ADD | NOTELEN |
| PLAY | short: the transport button; held 0.75 s: GROOVE |
| CYCLE | tap: the number keys' next mode (track, slot, mute, steps 1–8, steps 9–16); held: EDIT / ADD / TRACK / PLAY are 5–8 |
| Knobs 1–4 | motor faders F1–F4 of the bank the firmware selected (read in the edit modes); a click is the Teensy encoder's push |
| Rings 1–4 | 16ths, bars, slots, tracks; a turned knob shows its value for a moment |

Every controller button, the four faders and the encoder are also under *Controller*.

## Limits

- Interrupt timing, USB and UART pacing, card latency and RAM placement are not modelled: timing reports
  (`!ENGINE play`, `!ENGINE take`) describe the browser, not the board.
- `!ENGINE hang` stops the tab's firmware for good (it is the watchdog test); reload the page.
- A background tab is slowed by the browser; keep the tab visible while playing.
- The code is compiled with clang, the board's with GCC and `-fpermissive`: a construct only GCC accepts fails here.
