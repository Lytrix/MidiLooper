// Headless check of the emulator image: boots the firmware in Node on a virtual clock, sends console commands, and
// prints what it says on USB serial.    node emulator/tools/smoke.mjs [seconds] ['!ENGINE cmd' ...]
import { readFileSync } from "node:fs";
import { bootFirmware, PORT } from "../web/firmware-host.js";

const seconds = Number(process.argv[2] ?? 3);
const commands = process.argv.slice(3);
let us = 0;  // virtual time: every clock read costs the firmware one microsecond
const midi = [];
const fw = await bootFirmware({
  wasm: readFileSync(new URL("../web/firmware.wasm", import.meta.url)),
  nowUs: () => (us += 1),
  onSerial: (text) => process.stdout.write(text),
  onMidi: (port, status, d1, d2) => midi.push([us, port, status, d1, d2]),
});
let frames = 0, sent = 0;
while (us < seconds * 1e6) {
  fw.run(2000);
  if (fw.resetAsked) { console.log("\n[reset requested]"); break; }
  if (fw.frame()) ++frames;
  if (sent < commands.length && us > 1e6 + sent * 3e5) fw.serialIn(commands[sent++] + "\n");
}
const t = fw.transport();
const byPort = [0, 0, 0];
for (const m of midi) ++byPort[m[1]];
console.log(`\n[smoke] ${(us / 1e6).toFixed(2)} s virtual, frames=${frames}, running=${t.running}, tick=${t.tick}, ` +
            `midi out din=${byPort[PORT.DIN]} usb=${byPort[PORT.USB_DEVICE]} host=${byPort[PORT.USB_HOST]}, ` +
            `card gen=${fw.cardGeneration()}, card image=${fw.cardImage().length} B`);
