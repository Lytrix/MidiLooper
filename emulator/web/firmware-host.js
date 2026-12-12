// Boots the firmware's WebAssembly image and stands between it and whoever runs it (the page's worker, or Node for a
// headless check): the clock, the serial console, the three MIDI ports, the screen's frames, the card and the EEPROM.
// No DOM here.

export const PORT = { DIN: 0, USB_DEVICE: 1, USB_HOST: 2 };
export const SCREEN = { width: 256, height: 64, bytes: 256 * 64 / 2 };

class FirmwareReset extends Error {}

/// A WASI import the firmware's C library links against but the emulator never needs answers "not supported".
function wasi(onText) {
  let memory = null;
  const decoder = new TextDecoder();
  const known = {
    fd_write(fd, iovs, n, written) {
      const view = new DataView(memory.buffer);
      let total = 0, text = "";
      for (let i = 0; i < n; i++) {
        const ptr = view.getUint32(iovs + i * 8, true), len = view.getUint32(iovs + i * 8 + 4, true);
        text += decoder.decode(new Uint8Array(memory.buffer, ptr, len));
        total += len;
      }
      view.setUint32(written, total, true);
      onText(text);
      return 0;
    },
    clock_time_get(id, precision, out) {
      new DataView(memory.buffer).setBigUint64(out, BigInt(Math.round(Date.now() * 1e6)), true);
      return 0;
    },
    environ_sizes_get(count, size) {
      const view = new DataView(memory.buffer);
      view.setUint32(count, 0, true);
      view.setUint32(size, 0, true);
      return 0;
    },
    environ_get: () => 0,
    proc_exit(code) { throw new Error(`firmware exited (${code})`); },
  };
  return {
    imports: new Proxy(known, { get: (t, name) => t[name] ?? (() => 52 /* ENOSYS */) }),
    attach(m) { memory = m; },
  };
}

/**
 * @param {object} o
 * @param {BufferSource|WebAssembly.Module} o.wasm  the image (`firmware.wasm`)
 * @param {() => number} o.nowUs                    microseconds since this boot
 * @param {(text: string) => void} o.onSerial       USB serial output
 * @param {(port: number, status: number, d1: number, d2: number) => void} o.onMidi
 * @param {Uint8Array} [o.card]                     a saved card image (none: an empty card)
 * @param {Uint8Array} [o.eeprom]                   saved EEPROM bytes (none: erased)
 * @param {boolean} [o.cardPresent]
 */
export async function bootFirmware(o) {
  const decoder = new TextDecoder();
  const sys = wasi((text) => o.onSerial(text));
  let memory = null;
  const module = o.wasm instanceof WebAssembly.Module ? o.wasm : await WebAssembly.compile(o.wasm);
  const instance = await WebAssembly.instantiate(module, {
    wasi_snapshot_preview1: sys.imports,
    emu: {
      now_us: () => o.nowUs(),
      local_unix: () => {
        const d = new Date();
        return d.getTime() / 1000 - d.getTimezoneOffset() * 60;
      },
      serial_tx: (ptr, n) => o.onSerial(decoder.decode(new Uint8Array(memory.buffer, ptr, n))),
      midi_tx: (port, status, d1, d2) => o.onMidi(port, status, d1, d2),
      reset: () => { throw new FirmwareReset(); },
    },
  });
  const x = instance.exports;
  memory = x.memory;
  sys.attach(memory);
  x._initialize();

  const give = (bytes) => {  // bytes into the firmware's memory; the caller frees
    const ptr = x.emu_alloc(bytes.length);
    new Uint8Array(memory.buffer, ptr, bytes.length).set(bytes);
    return ptr;
  };
  if (o.cardPresent === false) x.emu_card_present(0);
  if (o.card?.length) {
    const ptr = give(o.card);
    x.emu_card_restore(ptr, o.card.length);
    x.emu_free(ptr);
  }
  if (o.eeprom?.length) new Uint8Array(memory.buffer, x.emu_eeprom_ptr(), o.eeprom.length).set(o.eeprom);

  let frameSeq = -1, resetAsked = false;
  const guarded = (fn) => {
    try {
      return fn();
    } catch (e) {
      if (!(e instanceof FirmwareReset)) throw e;
      resetAsked = true;  // this instance must not run again: the caller boots a new one
      return 0;
    }
  };
  guarded(() => x.emu_setup());

  return {
    /** Main-loop passes for about `budgetUs`; returns how many ran. */
    run: (budgetUs) => (resetAsked ? 0 : guarded(() => x.emu_run(budgetUs))),
    get resetAsked() { return resetAsked; },
    midiIn: (port, status, d1 = 0, d2 = 0) => x.emu_midi_rx(port, status, d1, d2),
    serialIn(text) {
      for (const byte of new TextEncoder().encode(text)) x.emu_serial_rx(byte);
    },
    encoderTurn: (detents) => x.emu_encoder_turn(detents),
    encoderButton: (down) => x.emu_encoder_button(down ? 1 : 0),
    /** The frame on the glass when it changed since the last call (4 bits a pixel, two pixels a byte), else null. */
    frame() {
      const seq = x.emu_frame_seq();
      if (seq === frameSeq) return null;
      frameSeq = seq;
      return new Uint8Array(memory.buffer, x.emu_frame_ptr(), SCREEN.bytes).slice();
    },
    transport() {
      const bits = x.emu_transport(), usPerTick = x.emu_us_per_tick();
      return { running: (bits & 1) !== 0, external: (bits & 2) !== 0, tick: x.emu_tick(), usPerTick };
    },
    cardGeneration: () => x.emu_card_generation(),
    cardImage() {
      const ptr = x.emu_card_snapshot();
      return new Uint8Array(memory.buffer, ptr, x.emu_card_snapshot_size()).slice();
    },
    putFile(path, bytes) {
      const p = give(new TextEncoder().encode(path + "\0")), d = give(bytes);
      const ok = x.emu_card_put_file(p, d, bytes.length) !== 0;
      x.emu_free(p);
      x.emu_free(d);
      return ok;
    },
    eepromWrites: () => x.emu_eeprom_writes(),
    eeprom: () => new Uint8Array(memory.buffer, x.emu_eeprom_ptr(), 4284).slice(),
  };
}
