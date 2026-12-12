# MidiLooper Manual

Open [the website](dist/index.html) from a local checkout. The complete manual, search, device screens, source excerpts and downloadable DROID patch work offline. For a local HTTP preview, run `python3 -m http.server --directory docs/handbook/dist` from the firmware repository root.

## Update the manual

Edit the article fragments in `pages/`. Page titles, navigation order, intros and firmware references live in `build.py`. Edit `layout.html` for shared markup. Styles, interaction code and images live in `dist/assets/`. Run the following from the repository root and commit the regenerated pages, source notes and search index with the edits.

```sh
python3 docs/handbook/build.py
```

The reference revision in the builder pins the excerpts and controller download to the firmware version the prose describes. Before updating it, check the gestures, card format and patch against the new revision. A link in an article of the form `REPO/path/to/file#L123` is converted into an offline source excerpt linked to that line.

## Browser emulator

The *Browser emulator* chapter starts `dist/emulator/index.html` inside a frame. That file is the firmware emulator from the repository’s `emulator/` as one self-contained page (scripts and firmware image inline), so it opens from a file like the rest of the manual; the manual’s builder does not touch it. The chapter’s source, `pages/emulator.html`, is a fragment: view the built `dist/emulator.html`. Refresh it from the repository root and commit the result with the manual:

```sh
emulator/build.py --manual
```

It builds the firmware in the working tree, not the manual’s reference revision; the page shows the commit it was built from (`+` marks uncommitted firmware changes, so build from a clean tree before publishing). The chapter’s table of panel keys restates `emulator/web/panel-map.js`; keep the two in step. See [the emulator’s notes](../../emulator/README.md).

## Image provenance

The hardware photographs come from the repository’s `Images/midilooper.jpg` and `Images/midilooper_droid.jpg`. They show prototype hardware. The live screen, `oled-performance.png`, is the attached Teensy’s complete 256 × 64 framebuffer from 11 November 2026, exported via `!ENGINE fbdump` and rendered at 4× with `scripts/render_display_dump.py --panel`. For all ten screens, this option uses the yellow-green palette from `docs/Plans/images/groove_cycle_bars_mockup.png` and adds six native pixels of black margin around the 256 × 64 active area. The PNGs include that margin when opened at full size.

All nine `engine-*.png` images are example frames drawn on a computer with the actual engine renderer, SSD1322 graphics and device fonts using sample notes and library entries. Each example was checked against the manual’s firmware revision. Labels in the manual identify the live capture and the software-rendered examples.

The front-page panel drawing, `ostinatix-panel.webp`, is the plan view from the hardware repository’s panel study (`MidiLooper/mockup/ostinatix-panel-editor.html`) with its default settings: I/O on the left, the MIDI hub on the right and PCB check lines off. It was captured with headless Chrome at 10 px per mm and cropped to the panel edges. It shows a design that has not been built yet.

The static hosting manifest is in `.openai/hosting.json`. Only the handbook belongs in its dedicated Site repository. The firmware repository and session captures are separate.
