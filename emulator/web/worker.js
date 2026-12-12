// Runs the firmware off the page's thread: main-loop passes in short bursts (real time, the firmware's own clock
// decides what is due), its output gathered and posted to the page, and the card and EEPROM kept in IndexedDB.
import { bootFirmware } from "./firmware-host.js";
import { BUILD } from "./build-info.js";

const BURST_US = 1500;        // passes run this long before the worker looks at its own messages
const IDLE_GAP_MS = 2;        // between bursts while the transport is stopped (the timer's floor makes it ~4 ms)
const SAVE_QUIET_MS = 800;    // the card is saved once its writes have paused this long
const SAVE_LATEST_MS = 5000;  // or this long after the first unsaved write

let wasmModule = null, fw = null, bootTime = 0, boots = 0, paused = false;
let serialOut = "", midiOut = [];
let savedGen = 0, seenGen = 0, genChangedAt = 0, dirtySince = 0, savedEepromWrites = 0;
let lastStatus = 0, passesSince = 0, pumping = false;

// ---- IndexedDB: one store, the card image and the EEPROM bytes ----------------------------------------------------
const db = new Promise((resolve, reject) => {
  const open = indexedDB.open("ostinatix-emulator", 1);  // throws where the page has no storage: the promise rejects
  open.onupgradeneeded = () => open.result.createObjectStore("kv");
  open.onsuccess = () => resolve(open.result);
  open.onerror = () => reject(open.error);
});
let storage = true;  // false once the browser refused it: the card then lasts until the page closes
db.catch(() => {
  storage = false;
  post({ t: "error", text: "this browser gives the page no storage: the card is kept until the page closes" });
});
const kv = async (mode, fn) => {
  const store = (await db).transaction("kv", mode).objectStore("kv");
  return new Promise((resolve, reject) => {
    const req = fn(store);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
};
const load = (key) => kv("readonly", (s) => s.get(key)).catch(() => undefined);
const save = (key, value) => kv("readwrite", (s) => s.put(value, key))
  .catch((e) => { if (storage) post({ t: "error", text: `saving ${key}: ${e}` }); });

const post = (m, transfer) => self.postMessage(m, transfer ?? []);

async function saveCard(force) {
  if (!fw) return;
  const gen = fw.cardGeneration();
  if (force || gen !== savedGen) {
    const image = fw.cardImage();
    await save("card", image);
    savedGen = gen;
    dirtySince = 0;
    post({ t: "card", saved: true, bytes: image.length, generation: gen });
  }
  const writes = fw.eepromWrites();
  if (force || writes !== savedEepromWrites) {
    await save("eeprom", fw.eeprom());
    savedEepromWrites = writes;
  }
}

async function boot(opts = {}) {
  fw = null;
  if (!wasmModule) {
    const image = `firmware.wasm?v=${BUILD.sha256}`;  // a new build is a new address: the old one may stay cached
    wasmModule = await WebAssembly.compileStreaming(fetch(image))
      .catch(async () => WebAssembly.compile(await (await fetch(image)).arrayBuffer()));  // a server without the wasm type
  }
  const card = "card" in opts ? opts.card : await load("card");
  const eeprom = await load("eeprom");
  bootTime = performance.now();
  serialOut = "";
  midiOut = [];
  const next = await bootFirmware({
    wasm: wasmModule,
    nowUs: () => (performance.now() - bootTime) * 1000,
    onSerial: (text) => { serialOut += text; },
    onMidi: (port, status, d1, d2) => { midiOut.push(port, status, d1, d2); },
    card: card ?? undefined,
    eeprom: eeprom ?? undefined,
    cardPresent: opts.cardPresent !== false,
  });
  fw = next;
  savedGen = seenGen = fw.cardGeneration();
  savedEepromWrites = fw.eepromWrites();
  dirtySince = 0;
  post({ t: "boot", n: ++boots, cardBytes: card?.length ?? 0, cardPresent: opts.cardPresent !== false });
  if (!pumping) pump();
}

const wake = new MessageChannel();
wake.port1.onmessage = () => pump();

function pump() {
  pumping = false;
  if (!fw || paused) return;
  let passes = 0;
  try {
    passes = fw.run(BURST_US);
  } catch (e) {
    post({ t: "error", text: `firmware stopped: ${e.message ?? e}` });
    fw = null;
    return;
  }
  passesSince += passes;
  const now = performance.now();
  const frame = fw.frame();
  const state = fw.transport();
  if (serialOut || midiOut.length || frame || now - lastStatus > 100) {
    const m = { t: "out", serial: serialOut, midi: midiOut, frame, state };
    if (now - lastStatus > 100) {
      m.passesPerSecond = Math.round(passesSince * 1000 / (now - lastStatus));
      passesSince = 0;
      lastStatus = now;
    }
    post(m, frame ? [frame.buffer] : []);
    serialOut = "";
    midiOut = [];
  }
  if (fw.resetAsked) {  // the firmware asked for a reset (`!REBOOT`, the USB health check): a new boot, the card kept
    saveCard(true).then(() => boot());
    return;
  }
  const gen = fw.cardGeneration();
  if (gen !== seenGen) {
    seenGen = gen;
    genChangedAt = now;
    if (!dirtySince) dirtySince = now;
  }
  if ((gen !== savedGen && (now - genChangedAt > SAVE_QUIET_MS || now - dirtySince > SAVE_LATEST_MS)) ||
      fw.eepromWrites() !== savedEepromWrites) {
    savedGen = gen;  // claimed now, so the next pass does not start a second save
    savedEepromWrites = fw.eepromWrites();
    saveCard(true);
  }
  pumping = true;
  if (state.running) wake.port2.postMessage(0);
  else setTimeout(pump, IDLE_GAP_MS);
}

self.onmessage = async ({ data: m }) => {
  switch (m.t) {
    case "boot":
      if (m.image) wasmModule = await WebAssembly.compile(m.image);  // the self-contained page carries its image
      await boot();
      break;
    case "midi": fw?.midiIn(m.port, m.status, m.d1, m.d2); break;
    case "serial": fw?.serialIn(m.text); break;
    case "encoder": fw?.encoderTurn(m.detents); break;
    case "encoderButton": fw?.encoderButton(m.down); break;
    case "pause": paused = m.on; if (!paused && !pumping) pump(); break;
    case "reboot": await saveCard(true); await boot(); break;
    case "card":
      if (m.op === "export") {
        const image = fw ? fw.cardImage() : (await load("card")) ?? new Uint8Array();
        post({ t: "card", exported: image }, [image.buffer]);
      } else if (m.op === "import") {
        await save("card", m.image);
        await boot({ card: m.image });
      } else if (m.op === "erase") {
        await save("card", new Uint8Array());
        await boot({ card: new Uint8Array() });
      } else if (m.op === "eject") {
        await saveCard(true);
        await boot({ cardPresent: false });
      }
      break;
    case "putFile": post({ t: "card", put: m.path, ok: fw ? fw.putFile(m.path, m.bytes) : false }); break;
  }
};
