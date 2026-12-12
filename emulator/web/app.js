// The emulator's page: the hardware panel (drawn by the hardware project's designer) in front of the firmware running
// in `worker.js`. Panel keys, knobs and lights are translated by `panel-map.js`; the rest is the bench around the
// module — a keyboard, a synth, the serial console, the controller's full button set, real MIDI ports, the card.

import { PANEL } from "./panel.generated.js";
import { PORT, SCREEN } from "./firmware-host.js";
import { BUILD } from "./build-info.js";
import { BANKS, BANK_STATUS, BUTTON_OFF, BUTTON_STATUS, KEY, KEY_NOTE, LED, LED_OFF_STATUS, LED_ON_STATUS, MODES, NOTE,
         PB_STEP, PLAY_HOLD_MS, RINGS, RING_VALUE_MS } from "./panel-map.js";

const $ = (id) => document.getElementById(id);
// The self-contained page (the manual's copy) carries the worker's source and the firmware image in the document, so
// it also opens from a file; the page served from this folder loads them as modules.
const bundled = { worker: document.getElementById("worker-source"), image: document.getElementById("firmware-image") };
const worker = bundled.worker
  ? new Worker(URL.createObjectURL(new Blob([bundled.worker.textContent], { type: "text/javascript" })))
  : new Worker("worker.js", { type: "module" });
const toFirmware = (port, status, d1 = 0, d2 = 0) => worker.postMessage({ t: "midi", port, status, d1, d2 });

// ---- What the firmware last told the controller -----------------------------------------------------------------------
const led = new Uint8Array(128);   // LED notes (channel 15), by velocity
let bank = 0;                      // the fader bank (Program Change on channel 16)
const faderValue = new Map();      // a fader's last value by its message ("pb:239", "cc:191:101")
let lightsDirty = true;

// ---- The rack ---------------------------------------------------------------------------------------------------------
const rack = $("rack");
rack.style.setProperty("--aspect", String(PANEL.viewBox[2] / PANEL.viewBox[3]));
rack.innerHTML = PANEL.svg;
const screen = document.createElement("canvas");
screen.width = SCREEN.width;
screen.height = SCREEN.height;
{
  const [vx, vy, vw, vh] = PANEL.viewBox, s = PANEL.screen;
  Object.assign(screen.style, { left: `${(s.x - vx) / vw * 100}%`, top: `${(s.y - vy) / vh * 100}%`,
                                width: `${s.w / vw * 100}%`, height: `${s.h / vh * 100}%` });
  screen.setAttribute("aria-label", "OLED screen");
}
rack.append(screen);
const ctx = screen.getContext("2d");
const image = ctx.createImageData(SCREEN.width, SCREEN.height);
// The panel's sixteen levels in the designer's own screen palette (yellow OLED).
const LEVEL = Array.from({ length: 16 }, (_, v) => [v * 17, Math.round(v * 14.4), Math.round(v * 5.07)]);
function drawFrame(frame) {
  const px = image.data;
  for (let i = 0, o = 0; i < frame.length; i++) {
    const hi = LEVEL[frame[i] >> 4], lo = LEVEL[frame[i] & 15];
    px[o++] = hi[0]; px[o++] = hi[1]; px[o++] = hi[2]; px[o++] = 255;
    px[o++] = lo[0]; px[o++] = lo[1]; px[o++] = lo[2]; px[o++] = 255;
  }
  ctx.putImageData(image, 0, 0);
}

const keyEls = [...rack.querySelectorAll(".key")].sort((a, b) => a.dataset.i - b.dataset.i);
const knobEls = [...rack.querySelectorAll(".knob")].sort((a, b) => a.dataset.i - b.dataset.i);
const ringLeds = knobEls.map((_, i) => [...rack.querySelectorAll(`.led[data-i="${i}"]`)].sort((a, b) => a.dataset.k - b.dataset.k));
keyEls.forEach((el, i) => {
  el.setAttribute("tabindex", "0");
  el.setAttribute("role", "button");
  el.setAttribute("aria-label", `${PANEL.keys[i].legend} key`);
});
knobEls.forEach((el, i) => {
  el.setAttribute("tabindex", "0");
  el.setAttribute("role", "slider");
  el.setAttribute("aria-label", `Knob ${i + 1}`);
  el.style.cursor = "";
});

// LED brightness: a velocity's share of full, eased so the dim levels (16, 32, 48) stay visible as on the device.
const glow = (velocity) => (velocity <= 0 ? 0 : Math.pow(velocity / 127, 0.6));
const mix = (a, b, t) => {
  const pa = parseInt(a.slice(1), 16), pb = parseInt(b.slice(1), 16);
  const ch = (shift) => Math.round(((pa >> shift) & 255) + (((pb >> shift) & 255) - ((pa >> shift) & 255)) * t);
  return `rgb(${ch(16)},${ch(8)},${ch(0)})`;
};
const ledFill = (level) => mix(PANEL.led.off, PANEL.led.on, level);
const brightest = (notes) => notes.reduce((m, n) => Math.max(m, led[n]), 0);

// ---- Number-key modes and the panel's keys ----------------------------------------------------------------------------
let mode = 0, cycleHeld = false, cycleUsed = false;
const ringShowsValueUntil = [0, 0, 0, 0];
const press = (note) => toFirmware(PORT.USB_HOST, BUTTON_STATUS, note, 127);
const release = (note) => toFirmware(PORT.USB_HOST, BUTTON_OFF, note, 0);
const tap = (note, ms = 40) => { press(note); setTimeout(() => release(note), ms); };

/// A number key (0–7) in the current mode; returns what its release does.
function numberDown(n) {
  const m = MODES[mode];
  if (m.double) {  // the firmware's double press of that button
    tap(m.note + n);
    setTimeout(() => tap(m.note + n), 110);
    return () => {};
  }
  press(m.note + n);
  return () => release(m.note + n);
}

const keyUp = new Map();  // a held key's release action
function keyDown(i) {
  if (keyUp.has(i)) return;
  keyEls[i].classList.add("down");
  let up = () => {};
  if (i === KEY.CYCLE) {
    cycleHeld = true;
    cycleUsed = false;
    up = () => {
      cycleHeld = false;
      if (!cycleUsed) mode = (mode + 1) % MODES.length;
      showReadout();
    };
  } else if (i >= KEY.N1) {
    up = numberDown(i - KEY.N1);
  } else if (cycleHeld && i >= KEY.EDIT && i <= KEY.PLAY) {  // EDIT / ADD / TRACK / PLAY as 5–8
    cycleUsed = true;
    up = numberDown(4 + i - KEY.EDIT);
  } else if (i === KEY.PLAY) {  // short: the transport; held: the GROOVE window, as the controller patch sends it
    let held = false;
    const timer = setTimeout(() => { held = true; press(NOTE.GROOVE); }, PLAY_HOLD_MS);
    up = () => {
      clearTimeout(timer);
      if (held) release(NOTE.GROOVE);
      else tap(NOTE.TRANSPORT);
    };
  } else {
    press(KEY_NOTE[i]);
    up = () => release(KEY_NOTE[i]);
  }
  keyUp.set(i, up);
  lightsDirty = true;
}
function keyRelease(i) {
  const up = keyUp.get(i);
  if (!up) return;
  keyUp.delete(i);
  keyEls[i].classList.remove("down");
  up();
  lightsDirty = true;
}
keyEls.forEach((el, i) => {
  el.addEventListener("pointerdown", (e) => { el.setPointerCapture(e.pointerId); keyDown(i); e.preventDefault(); });
  el.addEventListener("pointerup", () => keyRelease(i));
  el.addEventListener("pointercancel", () => keyRelease(i));
  el.addEventListener("keydown", (e) => { if ((e.key === "Enter") && !e.repeat) { keyDown(i); e.stopPropagation(); } });
  el.addEventListener("keyup", (e) => { if (e.key === "Enter") keyRelease(i); });
});

// ---- Knobs: the motor fader of the same number (or, for knob 1 when asked, the Teensy's own encoder) -------------------
const faderKey = (f) => (f.pb !== undefined ? `pb:${f.pb}` : `cc:${f.cc[0]}:${f.cc[1]}`);
const faderMax = (f) => (f.pb !== undefined ? 16383 : 127);
const faderOf = (i) => (BANKS[bank] ?? BANKS[0]).faders[i];
const faderShare = (i) => (faderValue.get(faderKey(faderOf(i))) ?? 0) / faderMax(faderOf(i));
function setFader(i, value) {
  const f = faderOf(i), max = faderMax(f);
  value = Math.max(0, Math.min(max, Math.round(value)));
  faderValue.set(faderKey(f), value);
  if (f.pb !== undefined) toFirmware(PORT.USB_HOST, f.pb, value & 0x7F, value >> 7);
  else toFirmware(PORT.USB_HOST, f.cc[0], f.cc[1], value);
  if (faderSliders[i].input !== document.activeElement) faderSliders[i].input.value = String(value);
  lightsDirty = true;
}
function turnKnob(i, detents) {
  if (detents === 0) return;
  if (i === 0 && $("knob1Encoder").checked) {
    worker.postMessage({ t: "encoder", detents });
    return;
  }
  const f = faderOf(i), max = faderMax(f), now = faderValue.get(faderKey(f)) ?? 0;
  let next;
  if (f.notches) {  // a notched travel: from the nearest notch to the next
    const step = max / (f.notches - 1);
    next = Math.round((Math.round(now / step) + detents) * step);
  } else {
    next = now + detents * (f.pb !== undefined ? PB_STEP : 1);
  }
  setFader(i, next);
  ringShowsValueUntil[i] = performance.now() + RING_VALUE_MS;
}
function pushEncoder(ms = 70) {
  worker.postMessage({ t: "encoderButton", down: true });
  setTimeout(() => worker.postMessage({ t: "encoderButton", down: false }), ms);
}
knobEls.forEach((el, i) => {
  let drag = null;
  el.addEventListener("pointerdown", (e) => {
    el.setPointerCapture(e.pointerId);
    drag = { y: e.clientY, moved: false, rest: 0 };
    e.preventDefault();
  });
  el.addEventListener("pointermove", (e) => {
    if (!drag) return;
    drag.rest += drag.y - e.clientY;
    drag.y = e.clientY;
    const detents = Math.trunc(drag.rest / 5);  // five pixels a detent
    if (detents !== 0) {
      drag.rest -= detents * 5;
      drag.moved = true;
      turnKnob(i, detents);
    }
  });
  const end = () => {
    if (drag && !drag.moved) pushEncoder();  // a click is the push
    drag = null;
  };
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", () => { drag = null; });
  el.addEventListener("wheel", (e) => { turnKnob(i, e.deltaY < 0 ? 1 : -1); e.preventDefault(); }, { passive: false });
  el.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowRight") turnKnob(i, 1);
    else if (e.key === "ArrowDown" || e.key === "ArrowLeft") turnKnob(i, -1);
    else if (e.key === "Enter") pushEncoder();
    else return;
    e.preventDefault();
    e.stopPropagation();
  });
});

// ---- Lights: rings, key LEDs and the controller pads, redrawn when something changed -----------------------------------
const pads = [];  // { el, light, notes }
function paintLights(now) {
  for (let i = 0; i < ringLeds.length; i++) {
    const showValue = now < ringShowsValueUntil[i];
    const lit = Math.round(faderShare(i) * (PANEL.led.count - 1));
    ringLeds[i].forEach((dot, k) => {
      const level = showValue ? (k === lit ? 1 : k < lit ? 0.32 : 0) : glow(brightest(RINGS[i].led(k)));
      dot.setAttribute("fill", ledFill(level));
    });
    if (showValue) lightsDirty = true;  // until it falls back to the firmware's lights
  }
  const armed = brightest([0, 1, 2, 3, 4, 5, 6, 7].map((s) => LED.SLOT + s)) === 96;  // a slot taking or armed
  const numberLight = (n) => glow(brightest(MODES[mode].led(n)));
  const level = [];
  level[KEY.REC] = armed ? 1 : 0;
  level[KEY.EDIT] = cycleHeld ? numberLight(4) : bank === 1 ? 1 : 0;
  level[KEY.ADD] = cycleHeld ? numberLight(5) : 0;
  level[KEY.TRACK] = cycleHeld ? numberLight(6) : 0;
  level[KEY.PLAY] = cycleHeld ? numberLight(7) : glow(led[LED.TRANSPORT]);
  level[KEY.CYCLE] = cycleHeld ? 1 : 0;
  for (let n = 0; n < 4; n++) level[KEY.N1 + n] = numberLight(n);
  keyEls.forEach((el, i) => el.querySelector(".k-on").setAttribute("opacity", String(level[i] ?? 0)));
  for (const p of pads) p.light.style.opacity = String(glow(brightest(p.notes)));
}

function showReadout() {
  $("roMode").textContent = MODES[mode].name;
  $("roModeHint").textContent = `· ${MODES[mode].hint} (CYCLE: next; hold it for 5–8)`;
  const b = BANKS[bank] ?? BANKS[0];
  $("roBank").textContent = b.name;
  $("roFaders").textContent = "· " + b.faders.map((f) => f.label).join(" / ") + " — read in the edit modes (hold EDIT 0.6 s)";
  $("roRings").textContent = RINGS.map((r) => r.name).join(" / ") + " — a turned knob shows its value";
  $("faderBank").textContent = b.name;
  faderSliders.forEach((s, i) => {
    const f = b.faders[i];
    s.label.textContent = `F${i + 1} ${f.label}`;
    s.input.max = String(faderMax(f));
    s.input.value = String(faderValue.get(faderKey(f)) ?? 0);
  });
  lightsDirty = true;
}

// ---- The controller's full button set -----------------------------------------------------------------------------------
function pad(parent, label, note, ledNotes, wide) {
  const el = document.createElement("button");
  el.className = "pad" + (wide ? " wide" : "");
  el.innerHTML = `<i></i><span>${label}</span>`;
  el.title = `note ${note}, channel 16`;
  let down = false;
  const up = () => { if (down) { down = false; release(note); } };
  el.addEventListener("pointerdown", (e) => { el.setPointerCapture(e.pointerId); down = true; press(note); });
  el.addEventListener("pointerup", up);
  el.addEventListener("pointercancel", up);
  el.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && !e.repeat) { down = true; press(note); e.preventDefault(); } });
  el.addEventListener("keyup", (e) => { if (e.key === "Enter" || e.key === " ") up(); });
  parent.append(el);
  pads.push({ el, light: el.firstChild, notes: ledNotes });
}
for (let k = 0; k < 16; k++) pad($("padSteps"), k + 1, NOTE.STEP + k, [LED.STEP + k, LED.POSITION + k]);
for (let k = 0; k < 8; k++) pad($("padBars"), k + 1, NOTE.BAR + k, [LED.BAR + k]);
for (let k = 0; k < 8; k++) pad($("padSlots"), k + 1, NOTE.SLOT + k, [LED.SLOT + k]);
for (let k = 0; k < 8; k++) pad($("padTracks"), k + 1, NOTE.TRACK + k, [LED.TRACK + k]);
[["REC", NOTE.RECORD], ["TRACK", NOTE.TRACK_SWITCH], ["EDIT", NOTE.EDIT], ["NOTELEN", NOTE.NOTELEN],
 ["TRANSPORT", NOTE.TRANSPORT, [LED.TRANSPORT]], ["PLAY/STOP", NOTE.PLAY_STOP], ["GROOVE", NOTE.GROOVE]]
  .forEach(([label, note, leds]) => pad($("padButtons"), label, note, leds ?? [], true));

const faderSliders = [0, 1, 2, 3].map((i) => {
  const wrap = document.createElement("label"), label = document.createElement("span"), input = document.createElement("input");
  input.type = "range";
  input.min = "0";
  input.addEventListener("input", () => { setFader(i, Number(input.value)); ringShowsValueUntil[i] = performance.now() + RING_VALUE_MS; });
  wrap.append(label, input);
  $("faders").append(wrap);
  return { label, input };
});
$("encLeft").onclick = () => worker.postMessage({ t: "encoder", detents: -1 });
$("encRight").onclick = () => worker.postMessage({ t: "encoder", detents: 1 });
$("encPush").onclick = () => pushEncoder();

// ---- The serial console -------------------------------------------------------------------------------------------------
const log = $("log");
const MAX_LOG = 400000;
let serialTail = "";
function logLine(text, cls) {
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
  const line = document.createElement("span");
  if (cls) line.className = cls;
  line.textContent = text;
  log.append(line);
  while (log.textContent.length > MAX_LOG && log.firstChild) log.firstChild.remove();
  if (atEnd) log.scrollTop = log.scrollHeight;
}
function serialOut(text) {
  text = (serialTail + text).replace(/\r/g, "");
  const cut = text.lastIndexOf("\n") + 1;
  serialTail = text.slice(cut);
  if (cut) logLine(text.slice(0, cut));
}
const history = [];
let historyAt = 0;
function sendCommand(text) {
  text = text.trim();
  if (!text) return;
  logLine(`> ${text}\n`, "in");
  worker.postMessage({ t: "serial", text: text + "\n" });
  if (history[history.length - 1] !== text) history.push(text);
  historyAt = history.length;
}
$("cmdForm").addEventListener("submit", (e) => { e.preventDefault(); sendCommand($("cmd").value); $("cmd").value = ""; });
$("cmd").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  historyAt = Math.max(0, Math.min(history.length, historyAt + (e.key === "ArrowUp" ? -1 : 1)));
  $("cmd").value = history[historyAt] ?? "";
  e.preventDefault();
});
document.querySelectorAll("[data-cmd]").forEach((b) => { b.onclick = () => sendCommand(b.dataset.cmd); });
$("btnClear").onclick = () => { log.textContent = ""; };

// ---- Sound: a small synth on the computer port's output -------------------------------------------------------------------
const synth = {
  ctx: null, out: null, voices: new Map(), on: false,
  start() {
    if (!this.ctx) {
      this.ctx = new AudioContext({ latencyHint: "interactive" });
      this.out = this.ctx.createGain();
      const comp = this.ctx.createDynamicsCompressor();
      this.out.connect(comp).connect(this.ctx.destination);
      this.setVolume($("volume").value);
    }
    this.ctx.resume();
  },
  setVolume(v) { if (this.out) this.out.gain.value = Math.pow(v / 100, 2) * 0.6; },
  noteOn(channel, note, velocity) {
    if (!this.on || !this.ctx) return;
    this.noteOff(channel, note);
    const t = this.ctx.currentTime, osc = this.ctx.createOscillator(), amp = this.ctx.createGain(), tone = this.ctx.createBiquadFilter();
    osc.type = ["triangle", "sawtooth", "square", "triangle", "sawtooth", "square", "sine", "sawtooth"][channel % 8];
    osc.frequency.value = 440 * Math.pow(2, (note - 69) / 12);
    tone.type = "lowpass";
    tone.frequency.value = 900 + velocity * 28;
    const peak = 0.05 + (velocity / 127) * 0.2;
    amp.gain.setValueAtTime(0, t);
    amp.gain.linearRampToValueAtTime(peak, t + 0.004);
    amp.gain.exponentialRampToValueAtTime(peak * 0.45, t + 0.25);
    osc.connect(tone).connect(amp).connect(this.out);
    osc.start(t);
    this.voices.set(channel * 128 + note, { osc, amp });
  },
  noteOff(channel, note) {
    const v = this.voices.get(channel * 128 + note);
    if (!v) return;
    this.voices.delete(channel * 128 + note);
    const t = this.ctx.currentTime;
    v.amp.gain.cancelScheduledValues(t);
    v.amp.gain.setTargetAtTime(0, t, 0.03);
    v.osc.stop(t + 0.25);
  },
  silence() { for (const key of [...this.voices.keys()]) this.noteOff(key >> 7, key & 127); },
};
$("btnSound").onclick = () => {
  synth.on = !synth.on;
  if (synth.on) synth.start();
  else synth.silence();
  $("btnSound").setAttribute("aria-pressed", String(synth.on));
  $("btnSound").textContent = synth.on ? "Sound on" : "Sound off";
};
$("volume").oninput = () => synth.setVolume($("volume").value);

// ---- The keyboard: notes into the computer port ---------------------------------------------------------------------------
const piano = $("piano");
let octave = 4;
const pianoKeys = new Map();  // semitone from the keyboard's C → element
{
  const white = [0, 2, 4, 5, 7, 9, 11], black = { 0: 1, 1: 3, 3: 6, 4: 8, 5: 10 }, octaves = 2, n = white.length * octaves;
  for (let o = 0; o < octaves; o++) {
    white.forEach((semi, w) => {
      const el = document.createElement("div"), at = o * 7 + w;
      el.className = "w";
      el.style.left = `${at / n * 100}%`;
      el.style.width = `${100 / n}%`;
      if (semi === 0) el.innerHTML = `<span data-c="${o}"></span>`;
      piano.append(el);
      pianoKeys.set(o * 12 + semi, el);
      if (black[w] !== undefined) {
        const b = document.createElement("div");
        b.className = "b";
        b.style.left = `${(at + 0.68) / n * 100}%`;
        b.style.width = `${0.64 / n * 100}%`;
        piano.append(b);
        pianoKeys.set(o * 12 + black[w], b);
      }
    });
  }
}
const labelOctaves = () => piano.querySelectorAll("[data-c]").forEach((s) => { s.textContent = `C${octave - 1 + Number(s.dataset.c)}`; });
labelOctaves();
const sounding = new Map();  // key source → MIDI note
function noteDown(source, semi, velocity = 100) {
  if (sounding.has(source)) return;
  const note = octave * 12 + semi;
  if (note < 0 || note > 127) return;
  sounding.set(source, note);
  pianoKeys.get(semi)?.classList.add("on");
  toFirmware(PORT.USB_DEVICE, 0x90, note, velocity);
}
function noteUp(source) {
  const note = sounding.get(source);
  if (note === undefined) return;
  sounding.delete(source);
  pianoKeys.get(note - octave * 12)?.classList.remove("on");
  toFirmware(PORT.USB_DEVICE, 0x80, note, 0);
}
for (const [semi, el] of pianoKeys) {
  el.addEventListener("pointerdown", (e) => { el.setPointerCapture(e.pointerId); noteDown(`p${e.pointerId}`, semi); piano.focus(); e.preventDefault(); });
  el.addEventListener("pointerup", (e) => noteUp(`p${e.pointerId}`));
  el.addEventListener("pointercancel", (e) => noteUp(`p${e.pointerId}`));
}
const PIANO_ROW = { KeyA: 0, KeyW: 1, KeyS: 2, KeyE: 3, KeyD: 4, KeyF: 5, KeyT: 6, KeyG: 7, KeyY: 8, KeyH: 9, KeyU: 10, KeyJ: 11, KeyK: 12,
                    KeyO: 13, KeyL: 14, KeyP: 15, Semicolon: 16 };
piano.addEventListener("keydown", (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === "KeyZ" || e.code === "KeyX") {
    for (const source of [...sounding.keys()]) noteUp(source);
    octave = Math.max(1, Math.min(8, octave + (e.code === "KeyX" ? 1 : -1)));
    labelOctaves();
  } else if (e.code in PIANO_ROW) {
    if (!e.repeat) noteDown(e.code, PIANO_ROW[e.code]);
  } else {
    return;
  }
  e.preventDefault();
  e.stopPropagation();
});
piano.addEventListener("keyup", (e) => { noteUp(e.code); e.stopPropagation(); });
piano.addEventListener("blur", () => { for (const source of [...sounding.keys()]) if (!source.startsWith("p")) noteUp(source); });

// ---- Panel shortcuts ------------------------------------------------------------------------------------------------------
const SHORTCUT = { KeyR: KEY.REC, KeyE: KEY.EDIT, KeyA: KEY.ADD, KeyT: KEY.TRACK, KeyP: KEY.PLAY, KeyC: KEY.CYCLE };
const typing = (e) => e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement || e.target instanceof HTMLButtonElement;
const numberUp = new Map();
window.addEventListener("keydown", (e) => {
  if (typing(e) || e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
  if (e.code in SHORTCUT) keyDown(SHORTCUT[e.code]);
  else if (/^Digit[1-8]$/.test(e.code)) { if (!numberUp.has(e.code)) numberUp.set(e.code, numberDown(Number(e.code[5]) - 1)); }
  else if (e.code === "Space") tap(NOTE.TRANSPORT);
  else return;
  e.preventDefault();
});
window.addEventListener("keyup", (e) => {
  if (e.code in SHORTCUT) keyRelease(SHORTCUT[e.code]);
  else if (numberUp.has(e.code)) { numberUp.get(e.code)(); numberUp.delete(e.code); }
});
window.addEventListener("blur", () => { for (const i of [...keyUp.keys()]) keyRelease(i); });
$("btnTransport").onclick = () => tap(NOTE.TRANSPORT);

// ---- Real MIDI ports ------------------------------------------------------------------------------------------------------
const ports = { usbIn: null, usbOut: null, dinIn: null, dinOut: null, hostIn: null, hostOut: null };
const SELECTS = { usbIn: ["selUsbIn", "inputs", PORT.USB_DEVICE], usbOut: ["selUsbOut", "outputs"], dinIn: ["selDinIn", "inputs", PORT.DIN],
                  dinOut: ["selDinOut", "outputs"], hostIn: ["selHostIn", "inputs", PORT.USB_HOST], hostOut: ["selHostOut", "outputs"] };
let midiAccess = null;
const remembered = (() => { try { return JSON.parse(localStorage.getItem("ostinatix-midi") ?? "{}"); } catch { return {}; } })();
function listPorts() {
  for (const [role, [id, kind, port]] of Object.entries(SELECTS)) {
    const sel = $(id), wanted = ports[role]?.name ?? remembered[role] ?? "";
    sel.disabled = false;
    sel.innerHTML = `<option value="">— none —</option>`;
    for (const p of midiAccess[kind].values()) sel.add(new Option(p.name, p.id, false, p.name === wanted));
    const choose = () => {
      if (ports[role] && kind === "inputs") ports[role].onmidimessage = null;
      ports[role] = midiAccess[kind].get(sel.value) ?? null;
      remembered[role] = ports[role]?.name ?? "";
      try { localStorage.setItem("ostinatix-midi", JSON.stringify(remembered)); } catch { /* private window */ }
      if (ports[role] && kind === "inputs") {
        ports[role].onmidimessage = ({ data }) => {
          if (data[0] < 0xF8 && (data[0] < 0x80 || data[0] >= 0xF0)) return;  // channel messages and realtime only
          toFirmware(port, data[0], data[1] ?? 0, data[2] ?? 0);
        };
      }
    };
    sel.onchange = choose;
    choose();
  }
}
$("btnMidi").onclick = async () => {
  if (!navigator.requestMIDIAccess) {
    $("midiNote").textContent = "This browser has no Web MIDI. Chrome, Edge and Firefox do.";
    return;
  }
  try {
    midiAccess = await navigator.requestMIDIAccess();
    midiAccess.onstatechange = listPorts;
    listPorts();
    $("btnMidi").textContent = "MIDI connected";
  } catch (e) {
    $("midiNote").textContent = `MIDI access was not given (${e.message}).`;
  }
};
const sendOut = (port, status, d1, d2) => {
  if (!port) return;
  const type = status & 0xF0;
  try { port.send(status >= 0xF8 ? [status] : type === 0xC0 || type === 0xD0 ? [status, d1] : [status, d1, d2]); } catch { /* unplugged */ }
};

// ---- What the firmware sends ----------------------------------------------------------------------------------------------
const sent = { din: 0, computer: 0, controller: 0, noteOns: 0 };  // messages the firmware sent, by port
function fromFirmware(port, status, d1, d2) {
  ++sent[port === PORT.DIN ? "din" : port === PORT.USB_DEVICE ? "computer" : "controller"];
  if (port === PORT.USB_DEVICE && (status & 0xF0) === 0x90 && d2 > 0 && (status & 0x0F) < 12) ++sent.noteOns;
  if (port === PORT.USB_HOST) {  // the controller's feedback: LEDs, the fader bank, the motor faders
    sendOut(ports.hostOut, status, d1, d2);
    if (status === LED_ON_STATUS || status === LED_OFF_STATUS) {
      led[d1] = status === LED_ON_STATUS ? d2 : 0;
      lightsDirty = true;
    } else if (status === BANK_STATUS) {
      bank = d1;
      showReadout();
    } else if ((status & 0xF0) === 0xE0) {
      faderValue.set(`pb:${status}`, d1 | d2 << 7);
      showReadout();
    } else if ((status & 0xF0) === 0xB0) {
      faderValue.set(`cc:${status}:${d1}`, d2);
      showReadout();
    }
    return;
  }
  if (port === PORT.DIN) {
    sendOut(ports.dinOut, status, d1, d2);
    return;
  }
  sendOut(ports.usbOut, status, d1, d2);
  const type = status & 0xF0, channel = status & 0x0F;
  if (channel >= 12 || status >= 0xF0) return;  // the control plane's feedback is on every port: not music
  if (type === 0x90 && d2 > 0) synth.noteOn(channel, d1, d2);
  else if (type === 0x80 || type === 0x90) synth.noteOff(channel, d1);
  else if (type === 0xB0 && (d1 === 123 || d1 === 120)) synth.silence();
}

let state = { running: false, external: false, tick: 0, usPerTick: 0 }, wasRunning = false;
function showState(passesPerSecond) {
  $("chipTransport").textContent = (state.running ? "RUNNING" : "STOPPED") + (state.external ? " · EXT" : "");
  $("chipTransport").classList.toggle("on", state.running);
  $("chipTempo").textContent = state.usPerTick ? `${(60e6 / (state.usPerTick * 192)).toFixed(1)} BPM` : "— BPM";
  const bar = Math.floor(state.tick / 768), beat = Math.floor((state.tick % 768) / 192);
  $("chipPos").textContent = `bar ${bar + 1}.${beat + 1}`;
  if (passesPerSecond !== undefined) $("chipLoop").textContent = `${passesPerSecond.toLocaleString("en")} passes/s`;
  $("btnTransport").textContent = state.running ? "Stop" : "Start";
  $("midiCounts").textContent = `Sent since boot — computer ${sent.computer.toLocaleString("en")} (${sent.noteOns.toLocaleString("en")} notes) · ` +
    `DIN ${sent.din.toLocaleString("en")} · controller ${sent.controller.toLocaleString("en")}`;
  if (wasRunning && !state.running) synth.silence();
  wasRunning = state.running;
}

worker.onmessage = ({ data: m }) => {
  if (m.t === "out") {
    if (m.serial) serialOut(m.serial);
    for (let i = 0; i < m.midi.length; i += 4) fromFirmware(m.midi[i], m.midi[i + 1], m.midi[i + 2], m.midi[i + 3]);
    if (m.frame) drawFrame(m.frame);
    state = m.state;
    showState(m.passesPerSecond);
  } else if (m.t === "boot") {
    led.fill(0);
    sent.din = sent.computer = sent.controller = sent.noteOns = 0;
    bank = 0;
    faderValue.clear();
    synth.silence();
    showReadout();
    $("chipBoot").textContent = `boot ${m.n}`;
    $("chipBoot").classList.remove("bad");
    $("chipCard").textContent = !m.cardPresent ? "no card" : m.cardBytes > 20 ? `card ${(m.cardBytes / 1024).toFixed(0)} KB` : "card empty";
    logLine(`— firmware booted (boot ${m.n}) —\n`, "emu");
  } else if (m.t === "card") {
    if (m.saved) $("chipCard").textContent = `card saved ${(m.bytes / 1024).toFixed(0)} KB`;
    if (m.exported) {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([m.exported], { type: "application/octet-stream" }));
      a.download = "ostinatix-emulator.mlcard";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    }
  } else if (m.t === "error") {
    $("chipBoot").textContent = "stopped";
    $("chipBoot").classList.add("bad");
    logLine(`— ${m.text} —\n`, "emu");
  }
};
worker.onerror = (e) => { $("chipBoot").textContent = "worker failed"; $("chipBoot").classList.add("bad"); logLine(`— ${e.message} —\n`, "emu"); };

// ---- Card and device --------------------------------------------------------------------------------------------------------
$("btnApprove").onclick = () => sendCommand("!ENGINE approve-saving");
$("btnReboot").onclick = () => worker.postMessage({ t: "reboot" });
$("btnExport").onclick = () => worker.postMessage({ t: "card", op: "export" });
$("btnImport").onclick = () => $("fileImport").click();
$("fileImport").onchange = async () => {
  const file = $("fileImport").files[0];
  if (!file) return;
  const image = new Uint8Array(await file.arrayBuffer());
  if (new TextDecoder().decode(image.slice(0, 7)) !== "MLCARD1") {
    logLine("— not an emulator card image —\n", "emu");
    return;
  }
  worker.postMessage({ t: "card", op: "import", image });
  $("fileImport").value = "";
};
$("btnErase").onclick = () => {
  if (confirm("Erase the emulator's card? Its loops and library are gone; the device's own card is not involved.")) worker.postMessage({ t: "card", op: "erase" });
};

// For a look from the browser's own console: what the firmware last sent and where it is.
window.emulator = { sent, led, get state() { return state; }, get bank() { return bank; }, get mode() { return MODES[mode].name; }, send: sendCommand };

$("chipFirmware").textContent = `firmware ${BUILD.revision} · ${BUILD.built}`;

// ---- Go -----------------------------------------------------------------------------------------------------------------------
function frameLoop(now) {
  if (lightsDirty) {
    lightsDirty = false;
    paintLights(now);
  }
  requestAnimationFrame(frameLoop);
}
showReadout();
requestAnimationFrame(frameLoop);
if (bundled.image) {
  const image = Uint8Array.from(atob(bundled.image.textContent.trim()), (c) => c.charCodeAt(0));
  worker.postMessage({ t: "boot", image: image.buffer }, [image.buffer]);
} else {
  worker.postMessage({ t: "boot" });
}
