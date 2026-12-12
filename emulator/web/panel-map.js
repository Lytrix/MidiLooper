// How the panel's keys, knobs and LEDs reach the firmware.
//
// The firmware has no driver for this panel yet: it listens to the DROID controller's control plane (MIDI channels
// 13–16 on the USB host port) and to one GPIO encoder. So the emulator plays the controller's part: a key sends the
// controller note its role has today, a knob moves the motor fader of the same number, and the rings and key lights
// show the LED notes the firmware sends back. This file is that translation and nothing else: when the firmware gets
// its own panel driver, this is what it replaces.

/// Control-plane button notes (channel 16), as `ControlSurface.h` names them.
export const NOTE = { NOTELEN: 35, RECORD: 36, TRACK_SWITCH: 37, EDIT: 38, TRANSPORT: 39, PLAY_STOP: 40, GROOVE: 43,
                      STEP: 0, BAR: 17, SLOT: 50, TRACK: 60 };
/// LED notes (channel 15): 16th content 0–15, 16th position 16–31, transport 39, bars 40–47, slots 50–57, tracks 60–67.
export const LED = { STEP: 0, POSITION: 16, TRANSPORT: 39, BAR: 40, SLOT: 50, TRACK: 60 };

export const BUTTON_STATUS = 0x9F, BUTTON_OFF = 0x8F;   // channel 16
export const LED_ON_STATUS = 0x9E, LED_OFF_STATUS = 0x8E;  // channel 15
export const BANK_STATUS = 0xCF;                         // Program Change on channel 16: the fader bank

/// The panel's keys in the designer's order (top row, then bottom row).
export const KEY = { REC: 0, EDIT: 1, ADD: 2, TRACK: 3, PLAY: 4, CYCLE: 5, N1: 6, N2: 7, N3: 8, N4: 9 };

/// What a plain press of a function key sends. PLAY is the controller's global play / stop button: a short press is
/// the transport, a hold of `PLAY_HOLD_MS` the GROOVE window (the controller patch detects that hold itself).
export const KEY_NOTE = { [KEY.REC]: NOTE.RECORD, [KEY.EDIT]: NOTE.EDIT, [KEY.ADD]: NOTE.NOTELEN, [KEY.TRACK]: NOTE.TRACK_SWITCH };
export const PLAY_HOLD_MS = 750;

/// CYCLE steps the number keys through these. 1–4 are the number keys; 5–8 are EDIT / ADD / TRACK / PLAY while CYCLE
/// is held (their small 5–8 legends). `double`: the firmware's double press of that button (a track's mute).
export const MODES = [
  { name: "TRACK", hint: "select track 1–8", note: NOTE.TRACK, led: (n) => [LED.TRACK + n] },
  { name: "SLOT", hint: "loop slot 1–8 of the track", note: NOTE.SLOT, led: (n) => [LED.SLOT + n] },
  { name: "MUTE", hint: "mute track 1–8", note: NOTE.TRACK, double: true, led: (n) => [LED.TRACK + n] },
  { name: "STEP 1–8", hint: "16th steps 1–8", note: NOTE.STEP, led: (n) => [LED.STEP + n, LED.POSITION + n] },
  { name: "STEP 9–16", hint: "16th steps 9–16", note: NOTE.STEP + 8, led: (n) => [LED.STEP + 8 + n, LED.POSITION + 8 + n] },
];

/// A knob is the motor fader of its number: what it sends depends on the bank the firmware selected (Program Change
/// on channel 16). `pb`: 14-bit pitch bend on that status; `cc`: a controller. `notches`: positions the travel has.
export const BANKS = {
  0: { name: "LOOP", faders: [
    { label: "START", pb: 0xEF }, { label: "LENGTH", cc: [0xBF, 101], notches: 25 },
    { label: "FINE", cc: [0xBF, 100] }, { label: "TEMPO", pb: 0xEE } ] },
  1: { name: "NOTE", faders: [
    { label: "SELECT", pb: 0xEF }, { label: "COARSE", pb: 0xED },
    { label: "FINE", cc: [0xBE, 2] }, { label: "PITCH", cc: [0xBE, 3] } ] },
  2: { name: "GROOVE", faders: [
    { label: "GROOVE A", cc: [0xBF, 20] }, { label: "AMOUNT A", cc: [0xBF, 21] },
    { label: "GROOVE B", cc: [0xBF, 22] }, { label: "AMOUNT B", cc: [0xBF, 23] } ] },
};
export const PB_STEP = 128;  // pitch bend a detent (128 detents end to end)

/// The four LED rings, left to right, when no knob is being turned: ring 1 the bar's 16ths (dim: a note, bright: the
/// position), rings 2–4 the bars, the track's loop slots and the tracks, two LEDs each.
export const RINGS = [
  { name: "16ths", led: (k) => [LED.STEP + k, LED.POSITION + k] },
  { name: "bars", led: (k) => [LED.BAR + (k >> 1)] },
  { name: "slots", led: (k) => [LED.SLOT + (k >> 1)] },
  { name: "tracks", led: (k) => [LED.TRACK + (k >> 1)] },
];
export const RING_VALUE_MS = 900;  // a turned knob's ring shows its value this long
