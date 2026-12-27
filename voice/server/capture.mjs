// Draw one HTML file in headless Chrome and save a full-height PNG: node capture.mjs <in.html> <out.png> <width>
// Used by comms.py capture_chat (the long screenshot, session 14). The CLI --screenshot mode hangs on
// this Chrome build, so it drives Chrome over its debugging port like the safety page load does.
import { spawn } from 'child_process'; import fs from 'fs'; import os from 'os'; import path from 'path';
const [src, out, width] = process.argv.slice(2);
const ct = os.homedir() + '/.local/share/chrome-test', dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cap-')), dbg = 9900 + (process.pid % 90);
const ch = spawn(ct + '/chrome-linux64/chrome', ['--headless=new', '--no-sandbox', '--disable-gpu', '--hide-scrollbars',
  '--remote-debugging-port=' + dbg, '--user-data-dir=' + dir, 'about:blank'],
  { env: { ...process.env, LD_LIBRARY_PATH: ct + '/sysroot/usr/lib/x86_64-linux-gnu' }, stdio: 'ignore' });
const done = code => { try { ch.kill('SIGKILL'); } catch {} setTimeout(() => { try { fs.rmSync(dir, { recursive: true, force: true }); } catch {} process.exit(code); }, 200); };
setTimeout(() => { console.error('timed out'); done(1); }, 45000);
const sleep = ms => new Promise(r => setTimeout(r, ms));
let list = []; for (let i = 0; i < 75 && !list.length; i++) { try { list = (await (await fetch(`http://127.0.0.1:${dbg}/json`)).json()).filter(t => t.type === 'page'); } catch {} await sleep(200); }
if (!list.length) { console.error('chrome did not start'); done(1); }
const ws = new WebSocket(list[0].webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
let n = 0; const wait = {};
ws.onmessage = e => { const m = JSON.parse(e.data); if (m.id && wait[m.id]) wait[m.id](m); };
const send = (method, params = {}) => new Promise(r => { wait[++n] = r; ws.send(JSON.stringify({ id: n, method, params })); });
const w = Math.max(240, Math.min(1200, parseInt(width) || 412));
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: w, height: 800, deviceScaleFactor: 2, mobile: true });
await send('Page.navigate', { url: 'file://' + path.resolve(src) });
await sleep(1500);
const m = await send('Runtime.evaluate', { expression: 'Math.ceil(document.getElementById("log").getBoundingClientRect().bottom + 8)', returnByValue: true });
const h = Math.min(30000, m.result.result.value || 800);
const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: 0, width: w, height: h, scale: 1 } });
fs.writeFileSync(out, Buffer.from(shot.result.data, 'base64'));
done(0);
