#!/usr/bin/env node
'use strict';
const USAGE = `list_game_files.js: list the files each hulusport.com game loads on a phone
(.js, .css, .png, .svg, .json, audio, 3D models such as .glb, fonts, ...)
and what it saves in the phone's browser storage.

Run it on your own computer. Your login token stays there: it is sent only to
api.hulusport.com to get each game's launch address, and is never printed or
saved. Nothing is clicked or tapped in the games, so no bet can be placed.

Setup, once, in this folder:
  npm install
  npx playwright install chromium

Run:
  node list_game_files.js                     the top 30 games (data/top30_ethiopia.json)
  node list_game_files.js --virtual           the 20 games in the site's Virtual tab
  node list_game_files.js SLUG [SLUG ...]     chosen games, e.g. crash-aviator-spribe-games
  node list_game_files.js --url "LAUNCH URL"  any game address (no token needed)

Options:
  --out DIR      output folder (default: game_assets)
  --wait SEC     longest wait for one game to finish loading (default: 60)
  --desktop      load as a desktop browser instead of a Pixel 7 phone
  --headed       show the browser window while it works
  --direct       open the launch address as the page itself, instead of inside
                 a hulusport.com frame like the real site does
  --keep-query   keep ?query strings in recorded addresses. They can contain
                 session tokens, so don't share results made with this.

The token: paste it when asked (it isn't shown), or set HULU_TOKEN.
Where to find it: in Chrome on hulusport.com, logged in, open DevTools >
Application > Local Storage > https://hulusport.com > mulasport_session,
and copy the text inside "token" (the whole {...} value works too).

Output, in the --out folder:
  <slug>.json   every file the game loaded: address, type, size, plus storage
  summary.md    files and sizes per type for each game, and why a game failed
  summary.csv   the same, for a spreadsheet`;

const fs = require('fs');
const path = require('path');
const readline = require('readline');
const zlib = require('zlib');
const { chromium, devices, request } = require('playwright');

const API = 'https://api.hulusport.com/player';
const HOST_PAGE = 'https://hulusport.com/__game_frame__';
const PHONE = 'Pixel 7';

// [key, label, file extensions]: the order is the column order in summary.md
const TYPES = [
  ['js', '.js', ['js', 'mjs', 'cjs']],
  ['css', '.css', ['css']],
  ['png', '.png', ['png']],
  ['svg', '.svg', ['svg']],
  ['json', '.json', ['json']],
  ['audio', 'Audio', ['mp3', 'ogg', 'oga', 'm4a', 'aac', 'wav', 'opus', 'flac', 'weba']],
  ['model3d', '3D (.glb/.gltf)', ['glb', 'gltf', 'fbx', 'obj', 'usdz', 'drc']],
  ['image', 'Other images', ['jpg', 'jpeg', 'webp', 'gif', 'avif', 'ico', 'bmp', 'ktx', 'ktx2', 'basis', 'pvr', 'astc']],
  ['font', 'Fonts', ['woff', 'woff2', 'ttf', 'otf', 'eot', 'fnt']],
  ['sprite', 'Sprite/animation data', ['atlas', 'skel', 'plist', 'tps']],
  ['wasm', '.wasm', ['wasm']],
  ['video', 'Video', ['mp4', 'webm', 'm3u8', 'mov']],
  ['binary', 'Other binary data', ['bin', 'dat', 'data', 'pck', 'unityweb', 'bundle', 'zip']],
  ['html', 'HTML', ['html', 'htm']],
  ['api', 'API calls', []],
  ['redirect', 'Redirects', []],
  ['other', 'Other', []],
];
const MAIN_COLUMNS = ['js', 'css', 'png', 'svg', 'json', 'audio', 'model3d', 'image', 'font'];
const LABEL = Object.fromEntries(TYPES.map(([k, l]) => [k, l]));

let KEEP_QUERY = false;

function die(msg) {
  console.error(msg);
  process.exit(1);
}

function parseArgs(argv) {
  const o = { out: 'game_assets', wait: 60, desktop: false, headed: false, direct: false,
    virtual: false, urls: [], slugs: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--out') o.out = argv[++i];
    else if (a === '--wait') o.wait = Number(argv[++i]);
    else if (a === '--url') o.urls.push(argv[++i]);
    else if (a === '--desktop') o.desktop = true;
    else if (a === '--headed') o.headed = true;
    else if (a === '--direct') o.direct = true;
    else if (a === '--keep-query') KEEP_QUERY = true;
    else if (a === '--virtual') o.virtual = true;
    else if (a === '-h' || a === '--help') { console.log(USAGE); process.exit(0); }
    else if (a.startsWith('-')) die(`Unknown option ${a}. Run with --help.`);
    else o.slugs.push(a);
  }
  if (!(o.wait > 0)) die('--wait needs a number of seconds.');
  if (o.urls.some((u) => !/^https?:\/\//.test(u || ''))) die('--url needs a full http(s) address.');
  return o;
}

function clean(url) {
  if (KEEP_QUERY) return url;
  try {
    const u = new URL(url);
    return u.origin + u.pathname;
  } catch {
    return String(url).split(/[?#]/)[0];
  }
}

function hostOf(url) {
  try { return new URL(url).host; } catch { return ''; }
}

function extOf(url) {
  try {
    const last = new URL(url).pathname.split('/').pop();
    const dot = last.lastIndexOf('.');
    return dot > 0 ? last.slice(dot + 1).toLowerCase() : '';
  } catch {
    return '';
  }
}

function classify(url, resourceType, contentType, status) {
  if (status >= 300 && status < 400) return 'redirect';
  const ext = extOf(url);
  const ct = (contentType || '').toLowerCase();
  if (ext === 'webm' && ct.startsWith('audio/')) return 'audio';
  for (const [key, , exts] of TYPES) if (exts.includes(ext)) return key;
  if (ct.startsWith('audio/')) return 'audio';
  if (ct.startsWith('video/')) return 'video';
  if (ct.startsWith('model/')) return 'model3d';
  if (ct.includes('javascript') || ct.includes('ecmascript')) return 'js';
  if (ct === 'text/css') return 'css';
  if (ct === 'image/png') return 'png';
  if (ct === 'image/svg+xml') return 'svg';
  if (ct.startsWith('image/')) return 'image';
  if (ct.startsWith('font/') || ct.includes('font')) return 'font';
  if (ct === 'application/wasm') return 'wasm';
  if (resourceType === 'document') return 'html';
  if (['fetch', 'xhr', 'eventsource'].includes(resourceType)) return 'api';
  if (ct.includes('json')) return 'json';
  return 'other';
}

// Why a game failed, safe to print and save: Playwright's messages can hold the full
// address (with session tokens) and, on later lines, the request's headers (with the
// login token).
function reason(e) {
  return String((e && e.message) || e).split('\n')[0].replace(/(https?:\/\/[^\s?#"']+)[?#][^\s"']*/g, '$1');
}

function fmt(n) {
  if (n == null) return '?';
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

function parseCsv(text) {
  const rows = [];
  let row = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { field += '"'; i++; }
      else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { row.push(field); field = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(field); rows.push(row); row = []; field = '';
    } else field += c;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  const [head, ...rest] = rows;
  return rest.filter((r) => r.length === head.length)
    .map((r) => Object.fromEntries(head.map((h, i) => [h, r[i]])));
}

function top30() {
  const file = path.join(__dirname, 'data', 'top30_ethiopia.json');
  return JSON.parse(fs.readFileSync(file, 'utf8'))
    .map((e, i) => ({ rank: i + 1, slug: e.launch_slug || e.slugs[0], name: e.name }));
}

function virtualGames() {
  const file = path.join(__dirname, 'data', 'virtual_games.csv');
  return parseCsv(fs.readFileSync(file, 'utf8'))
    .filter((r) => (r.matched_by || '').includes('category'))
    .map((r, i) => ({ rank: i + 1, slug: r.slug, name: r.name }));
}

function askHidden(question) {
  return new Promise((resolve) => {
    const tty = Boolean(process.stdin.isTTY);
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout, terminal: tty });
    process.stdout.write(question);
    if (tty) rl._writeToOutput = () => {}; // don't echo what is typed or pasted
    rl.question('', (answer) => {
      rl.close();
      if (tty) process.stdout.write('\n');
      resolve(answer);
    });
  });
}

function parseToken(input) {
  let t = String(input || '').trim();
  if (t.startsWith('{')) {
    try { t = String(JSON.parse(t).token || ''); } catch { die('That looks like JSON but could not be read. Copy just the token text.'); }
  }
  t = t.replace(/^["']|["']$/g, '').replace(/^Token\s+/i, '').trim();
  return t;
}

function apiMessage(body) {
  if (Array.isArray(body)) return String(body[0]);
  if (body && (body.detail || body.message)) return String(body.detail || body.message);
  return body ? JSON.stringify(body).slice(0, 200) : 'no details';
}

async function launchAddress(api, token, slug, mobile) {
  const url = `${API}/casino-new/game/${encodeURIComponent(slug)}/detail/?mode=real&device=${mobile ? 'mobile' : 'desktop'}`;
  const res = await api.get(url, { headers: { Authorization: `Token ${token}` }, failOnStatusCode: false });
  let body = null;
  try { body = await res.json(); } catch { /* not JSON */ }
  const msg = apiMessage(body);
  if (res.status() === 401 || (res.status() === 403 && /credential|token|authenticat/i.test(msg))) {
    const err = new Error(`token rejected (${res.status()}: ${msg})`);
    err.fatal = true;
    throw err;
  }
  if (!res.ok()) throw new Error(`launch failed (${res.status()}: ${msg})`);
  if (!body || !body.launcher_url) throw new Error('the site returned no launch address');
  return body.launcher_url;
}

async function readStorage(page) {
  const byOrigin = {};
  for (const frame of page.frames()) {
    const url = frame.url();
    if (url === HOST_PAGE || !/^https?:/.test(url)) continue;
    const info = await Promise.race([
      frame.evaluate(async () => {
        const read = (get) => {
          try {
            const s = get();
            const keys = [];
            let chars = 0;
            for (let i = 0; i < s.length; i++) {
              const k = s.key(i);
              keys.push(k);
              chars += k.length + (s.getItem(k) || '').length;
            }
            return { keys, bytes: chars * 2 };
          } catch (e) {
            return null;
          }
        };
        const r = {
          origin: location.origin,
          localStorage: read(() => window.localStorage),
          sessionStorage: read(() => window.sessionStorage),
          cacheStorage: null, indexedDB: null, serviceWorkers: null, usageBytes: null,
        };
        try {
          if (self.caches) {
            r.cacheStorage = [];
            for (const name of await caches.keys()) {
              const c = await caches.open(name);
              r.cacheStorage.push({ name, entries: (await c.keys()).length });
            }
          }
        } catch (e) { /* not allowed in this frame */ }
        try { if (indexedDB.databases) r.indexedDB = (await indexedDB.databases()).map((d) => d.name); } catch (e) { /* */ }
        try { r.serviceWorkers = (await navigator.serviceWorker.getRegistrations()).map((x) => x.scope); } catch (e) { /* */ }
        try { r.usageBytes = (await navigator.storage.estimate()).usage; } catch (e) { /* */ }
        return r;
      }),
      new Promise((resolve) => setTimeout(() => resolve(null), 5000)),
    ]).catch(() => null);
    if (info && info.origin && info.origin !== 'null' && !byOrigin[info.origin]) {
      if (info.serviceWorkers) info.serviceWorkers = info.serviceWorkers.map(clean);
      byOrigin[info.origin] = info;
    }
  }
  return Object.values(byOrigin);
}

// What a game says when it has lost, or never got, its live connection.
const OFFLINE = '(re)?connecting|disconnected|no connection|connection (was )?(lost|failed|closed|refused|timed out)';
// What a game says when it isn't running. Only English messages are recognised.
const NOT_RUNNING = [
  OFFLINE, 'loading', 'please wait', 'connection error', 'went wrong', 'try again later', 'log ?in again', 'retry', 'reload',
  'refresh the page',
  "(failed|unable) to (load|connect|start|open)", "(could not|couldn't|cannot|can't) (load|connect|start|open)",
  '(session|token)( has| is| was)? (expired|invalid|missing|required|not found|timed out)', 'invalid (session|token)',
  '(game|service|site)( is)?( currently| temporarily)? (unavailable|not available)', 'maintenance',
  'not supported', 'access denied', '(server|network|internal|unknown|unexpected) error', 'error( code)?:? #?\\d+',
].join('|');
// What a game says when it is ready and waits for the player, for example "Tap to start".
const WAITING = 'tap|click|touch|press|swipe|play|start|continue|enter|rotate|turn your|landscape';

// A message from a game, safe to print and save: one line, without ?query strings,
// email addresses, or anything that could be a token, an account ID or a phone number.
function quote(text) {
  const t = reason(String(text).replace(/\s+/g, ' ').trim())
    .replace(/[?#&][^\s"'`]*=[^\s"'`]*/g, '')
    .replace(/\S+@\S+/g, '***')
    .replace(/[\w.+-]{8,}/g, (w) => (/\d/.test(w) || w.length >= 24 ? '***' : w))
    .replace(/\|/g, '/');
  return `"${t.length > 90 ? `${t.slice(0, 90)}…` : t}"`;
}

// The pixels of a screenshot. Reads only the kind of PNG that Chromium makes
// (8 bits per channel, not interlaced), and throws on any other.
function readPng(png) {
  const width = png.readUInt32BE(16), height = png.readUInt32BE(20);
  const step = { 2: 3, 6: 4 }[png[25]]; // bytes per pixel: RGB or RGBA
  if (!step || png[24] !== 8 || png[28]) throw new Error('unexpected kind of PNG');
  const parts = [];
  for (let at = 8; at < png.length;) {
    const size = png.readUInt32BE(at);
    if (png.toString('latin1', at + 4, at + 8) === 'IDAT') parts.push(png.subarray(at + 8, at + 8 + size));
    at += size + 12;
  }
  const raw = zlib.inflateSync(Buffer.concat(parts));
  const row = width * step, pixels = Buffer.alloc(row * height);
  for (let y = 0; y < height; y++) {
    const from = y * (row + 1), to = y * row, filter = raw[from];
    for (let i = 0; i < row; i++) {
      const left = i >= step ? pixels[to + i - step] : 0;
      const up = y ? pixels[to - row + i] : 0;
      const corner = y && i >= step ? pixels[to - row + i - step] : 0;
      let add = 0;
      if (filter === 1) add = left;
      else if (filter === 2) add = up;
      else if (filter === 3) add = (left + up) >> 1;
      else if (filter === 4) {
        const a = Math.abs(up - corner), b = Math.abs(left - corner), c = Math.abs(left + up - 2 * corner);
        add = a <= b && a <= c ? left : b <= c ? up : corner;
      }
      pixels[to + i] = raw[from + 1 + i] + add; // a Buffer keeps only the low 8 bits
    }
  }
  return { width, height, step, pixels };
}

// The share of the screen (0 to 1) that shows anything but plain background, on a
// 24 x 48 grid, followed by the same for some parts of the screen. [null] if the screen
// could not be captured.
async function screenDetail(page, parts) {
  try {
    const { width, height, step, pixels } = readPng(await page.screenshot({ scale: 'css', timeout: 10000 }));
    return [{ x: 0, y: 0, width, height }, ...parts].map((part) => {
      const left = Math.max(0, Math.round(part.x)), right = Math.min(width, Math.round(part.x + part.width));
      const top = Math.max(0, Math.round(part.y)), bottom = Math.min(height, Math.round(part.y + part.height));
      const low = new Array(24 * 48).fill(255), high = new Array(24 * 48).fill(0);
      for (let y = top; y < bottom; y += 2) {
        for (let x = left; x < right; x += 2) {
          const i = (y * width + x) * step;
          const light = 0.3 * pixels[i] + 0.59 * pixels[i + 1] + 0.11 * pixels[i + 2];
          const cell = Math.floor(((y - top) * 48) / (bottom - top)) * 24 + Math.floor(((x - left) * 24) / (right - left));
          if (light < low[cell]) low[cell] = light;
          if (light > high[cell]) high[cell] = light;
        }
      }
      return low.filter((v, i) => high[i] - v > 24).length / low.length;
    });
  } catch {
    return [null];
  }
}

// What the game shows: how much text there is, a visible message that means it isn't
// running ("notice"), whether it waits for the player, and the parts of the screen that
// are named like a loading screen ("loaders"). "hung": a frame didn't answer.
async function readScreen(page) {
  const all = { length: 0, notice: '', waiting: false, loaders: [], hung: false };
  for (const frame of page.frames()) {
    if (frame.url() === HOST_PAGE || !/^https?:/.test(frame.url())) continue;
    const r = await Promise.race([
      frame.evaluate(([offline, notRunning, waiting]) => {
        const tidy = (s) => s.replace(/\s+/g, ' ').trim();
        const body = document.body;
        const text = tidy(body ? body.innerText || '' : '');
        // Small frames, such as a chat box, say nothing about the game.
        if (innerWidth * innerHeight < 0.5 * screen.width * screen.height) return { length: text.length };
        const visible = (el) => {
          if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
          const box = el.getBoundingClientRect();
          const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
          return Boolean(top) && (el.contains(top) || top.contains(el));
        };
        // The first visible message with one of these words, inside this element.
        const find = (words, root) => {
          const says = new RegExp(`\\b(${words})\\b`, 'i');
          for (const el of root && says.test(tidy(root.innerText || '')) ? [root, ...root.querySelectorAll('*')] : []) {
            const own = tidy([...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.data).join(' '));
            if (own.length <= 200 && says.test(own) && visible(el)) return own;
          }
          return '';
        };
        // The part of the screen an element covers, and its share of the screen.
        const area = (el) => {
          const box = el.getBoundingClientRect(), x = Math.max(box.left, 0), y = Math.max(box.top, 0);
          const width = Math.max(0, Math.min(box.right, innerWidth) - x);
          const height = Math.max(0, Math.min(box.bottom, innerHeight) - y);
          return { x, y, width, height, share: (width * height) / (innerWidth * innerHeight) };
        };
        // Named like a loading screen and at least the size of a play area. It doesn't
        // count if it holds the game itself, or asks the player to start.
        const isLoader = (el) => {
          const { share } = area(el);
          return /(?<!lazy[-_ ]?)load(er|ing)/i.test(`${el.id} ${el.getAttribute('class')}`)
            && share >= 0.3 && visible(el) && (el.innerText || '').length < 200 && !el.querySelector('iframe')
            && ![...el.querySelectorAll('canvas')].some((c) => area(c).share > share / 2) && !find(waiting, el);
        };
        return {
          length: text.length,
          // A game with a lot of text can say "loading" in some corner while it runs.
          notice: find(text.length < 200 ? notRunning : offline, body),
          waiting: find(waiting, body) !== '',
          loaders: [...document.querySelectorAll('body [id*="load" i], body [class*="load" i]')].filter(isLoader).map(area),
        };
      }, [OFFLINE, NOT_RUNNING, WAITING]).then(async (r) => {
        // The page counts from its own corner, so add where its frame is on the screen.
        const inside = r.loaders && r.loaders.length && frame.parentFrame();
        const at = (inside && await (await frame.frameElement()).boundingBox()) || { x: 0, y: 0 };
        for (const part of r.loaders || []) { part.x += at.x; part.y += at.y; }
        return r;
      }).catch(() => ({ length: 0 })), // the frame is gone
      new Promise((resolve) => setTimeout(() => resolve(null), 5000)),
    ]);
    if (!r) { all.hung = true; continue; }
    all.length += r.length;
    all.notice = all.notice || r.notice || '';
    all.waiting = all.waiting || Boolean(r.waiting);
    all.loaders.push(...(r.loaders || []));
  }
  return all;
}

// A game can load its page and files and still never start. This looks for signs of
// that without touching the game: { stuck: why, or null if it seems to run, signs }.
// The limits come from 45 real games, on a phone and a desktop screen. Running ones
// filled at least 9% of the screen and had at least 71 characters of text. Ones stuck
// on their first screen filled at most 9% and had at most 21 characters.
async function checkRunning(page, life) {
  const messages = life.sockets.reduce((n, s) => n + s.messages, 0);
  const lost = life.sockets.find((s) => s.closed);
  const silent = !messages && !life.calls; // it hasn't heard from its server at all
  const screen = await readScreen(page);
  const [detail, ...parts] = screen.hung ? [null] : await screenDetail(page, screen.loaders);
  const blank = detail === 0;
  const empty = detail !== null && (detail < 0.06 || (detail < 0.11 && screen.length < 40 && silent));
  const crash = life.crash && `its code hit an error: ${quote(life.crash)}`;
  // A loading screen over the whole game counts unless the game waits for the player.
  // One over the play area counts only while that area is still almost plain.
  const loader = Math.max(0, ...screen.loaders.map((part) => part.share));
  const loading = loader >= 0.8 ? !screen.waiting : parts.some((share) => share < 0.15);
  let stuck = null;
  if (screen.hung) stuck = 'its page stopped responding';
  else if (lost && silent) stuck = `its live connection never answered (${lost.host})`;
  else if (screen.notice) stuck = `still showing ${quote(screen.notice)}`;
  else if (blank) stuck = crash || 'its screen stayed blank';
  else if (loading) stuck = crash || (loader >= 0.8 ? 'its loading screen never went away' : 'its play area never finished loading');
  else if (screen.waiting) stuck = null;
  else if (empty) stuck = crash || 'its screen stayed almost empty';
  else if (screen.length < 40 && silent) {
    stuck = crash || (life.failedStatus ? `its server answered HTTP ${life.failedStatus}` : null);
  }
  return {
    stuck,
    signs: {
      screenDetail: detail === null ? null : Number(detail.toFixed(3)), textLength: screen.length,
      loadingScreen: Number(loader.toFixed(2)),
      liveConnections: life.sockets.length, liveMessages: messages, serverCalls: life.calls, failedServerCalls: life.failedCalls,
    },
  };
}

async function inventory(browser, launch, opts) {
  const context = await browser.newContext({
    ...(opts.desktop ? { viewport: { width: 1366, height: 768 } } : devices[PHONE]),
    locale: 'en-US',
    timezoneId: 'Africa/Addis_Ababa',
  });
  const page = await context.newPage();
  const files = [], failed = [], sockets = new Set(), pending = [];
  // Signs that the game itself is running, for checkRunning().
  const life = { sockets: [], calls: 0, failedCalls: 0, failedStatus: 0, crash: '' };
  // Each address is listed once. Repeats (polling, preload + load) only raise
  // its "requests" count, and only new addresses count as loading activity.
  const seen = new Set(), repeats = {}, fresh = new WeakSet();
  let inflight = 0, last = Date.now(), done = false;
  // When the game last asked for a new file, or got something new. The same file again
  // under another ?query is only a retry, which a stuck game can repeat forever.
  const known = new Set();
  let progress = last;
  const note = (what) => {
    if (!known.has(what)) progress = Date.now();
    known.add(what);
  };
  // How the latest load of the game's own page ended: { status } or { error }.
  // Frames inside the game don't count, so a broken one doesn't fail the game.
  let gamePage = null;
  const pageProblem = () => {
    if (!gamePage) return "the game's page never answered";
    if (gamePage.error) return `the game's page did not load (${gamePage.error})`;
    return gamePage.status >= 400 ? `the game's page answered HTTP ${gamePage.status}` : '';
  };
  const isGamePage = (req) => {
    try {
      return req.isNavigationRequest() && req.frame().parentFrame() === (opts.direct ? null : page.mainFrame());
    } catch {
      return false; // its frame is already gone
    }
  };

  async function record(req) {
    const url = req.url();
    if (url.startsWith('data:') || url.startsWith('blob:')) return;
    const res = await req.response().catch(() => null);
    if (!res || done) return;
    const status = res.status();
    const headers = await res.allHeaders().catch(() => res.headers());
    let bytes = null;
    if (status < 300 || status >= 400) {
      try { bytes = (await res.body()).length; } catch { /* body not available */ }
    }
    let transferBytes = null;
    try { transferBytes = (await req.sizes()).responseBodySize; } catch { /* */ }
    const contentType = (headers['content-type'] || '').split(';')[0].trim();
    if (done) return;
    note(`${url.split(/[?#]/)[0]} ${bytes ?? transferBytes}`); // another size: not the same content
    files.push({
      url: clean(url), host: hostOf(url),
      type: classify(url, req.resourceType(), contentType, status),
      resourceType: req.resourceType(), contentType, status, bytes, transferBytes,
      fromServiceWorker: res.fromServiceWorker(), rawUrl: url,
    });
  }

  page.on('request', (req) => {
    const url = req.url();
    if (url === HOST_PAGE) return;
    if (seen.has(url)) {
      repeats[url] = (repeats[url] || 0) + 1;
      return;
    }
    seen.add(url);
    fresh.add(req);
    inflight++;
    last = Date.now();
    note(url.split(/[?#]/)[0]);
  });
  page.on('requestfinished', (req) => {
    if (!fresh.has(req)) return;
    inflight--;
    last = Date.now();
    pending.push(record(req));
  });
  page.on('requestfailed', (req) => {
    if (!fresh.has(req)) return;
    inflight--;
    last = Date.now();
    if (!done) failed.push({ url: clean(req.url()), error: (req.failure() || {}).errorText || '' });
  });
  page.on('websocket', (ws) => {
    sockets.add(clean(ws.url()));
    const s = { host: hostOf(ws.url()), messages: 0, closed: false };
    life.sockets.push(s);
    ws.on('framereceived', () => { s.messages++; });
    ws.on('close', () => { s.closed = true; });
    ws.on('socketerror', () => { s.closed = true; });
  });
  page.on('pageerror', (e) => {
    // The first error that says something. Ones about sound and layout are harmless.
    const message = String((e && e.message) || '').split('\n')[0];
    if (!life.crash && message.includes(' ') && !/audio|\bplay\(|ResizeObserver/i.test(message)) life.crash = message;
  });
  page.on('response', (res) => {
    const status = res.status();
    if ((status < 300 || status >= 400) && isGamePage(res.request())) gamePage = { status };
    // Calls to the game's server, but not Cloudflare's bot check.
    const type = classify(res.url(), res.request().resourceType(), (res.headers()['content-type'] || '').split(';')[0], status);
    if (type === 'api' && !res.url().includes('/cdn-cgi/')) {
      if (status < 400) life.calls++;
      else { life.failedCalls++; life.failedStatus = status; }
    }
  });
  page.on('requestfailed', (req) => {
    const error = (req.failure() || {}).errorText || 'unknown error';
    // ERR_ABORTED: the game moved on to another page before this one loaded.
    if (error !== 'net::ERR_ABORTED' && isGamePage(req)) gamePage = { error };
  });

  const started = Date.now();
  if (opts.direct) {
    await page.goto(launch, { waitUntil: 'commit', timeout: 60000, referer: 'https://hulusport.com/' });
  } else {
    // Like the real site: the game runs in an iframe of a hulusport.com page.
    // The parent page is served locally, so the site's own files aren't counted.
    await page.route(HOST_PAGE, (route) => route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">'
        + '<body style="margin:0;background:#000"></body>',
    }));
    await page.goto(HOST_PAGE);
    await page.evaluate((src) => {
      const f = document.createElement('iframe');
      f.src = src;
      f.allow = 'autoplay; fullscreen; clipboard-write';
      f.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-popups allow-forms');
      f.allowFullscreen = true;
      f.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;border:0';
      document.body.appendChild(f);
    }, launch);
  }

  // Wait until the game stops downloading: 8 s without a new address (after
  // at least 10 s), or 24 s if some request never finishes, or --wait.
  // A game that looks stuck by then gets 15 s more to start, or until --wait
  // while it is still downloading.
  const max = opts.wait * 1000, quiet = 8000, min = 10000, grace = 15000;
  let problem = '', check = null, doubt = 0, sure = false;
  for (;;) {
    await page.waitForTimeout(500);
    const t = Date.now() - started, q = Date.now() - last, over = t > max;
    if (!over && !(t > min && q > quiet && (inflight <= 0 || q > 3 * quiet))) continue;
    problem = pageProblem();
    if (problem) break;
    check = await checkRunning(page, life);
    if (!check.stuck) break;
    doubt = doubt || Date.now();
    sure = inflight <= 0 && Date.now() - Math.max(doubt, progress) > grace;
    if (sure || over) break;
    await page.waitForTimeout(1500);
  }
  await Promise.allSettled(pending);
  done = true;
  for (const f of files) {
    f.requests = 1 + (repeats[f.rawUrl] || 0);
    delete f.rawUrl;
  }
  const storage = await readStorage(page);
  await context.close();
  if (problem) throw new Error(problem);
  const { stuck, signs } = check;
  const error = sure ? `stuck, ${stuck}` : `not ready after ${opts.wait} s, ${stuck} (a longer --wait may help)`;
  return { seconds: Math.round((Date.now() - started) / 1000), ...(stuck && { error }), signs,
    files, failed, websockets: [...sockets], storage };
}

function totals(files) {
  const t = {};
  for (const f of files) {
    const s = t[f.type] || (t[f.type] = { files: 0, bytes: 0, transferBytes: 0 });
    s.files++;
    s.bytes += f.bytes ?? f.transferBytes ?? 0;
    s.transferBytes += f.transferBytes ?? 0;
  }
  return t;
}

function oneLine(r) {
  const t = totals(r.files);
  const all = r.files.reduce((n, f) => n + (f.bytes ?? f.transferBytes ?? 0), 0);
  const parts = MAIN_COLUMNS.map((k) => `${LABEL[k].replace(/ \(.*\)/, '')} ${t[k] ? t[k].files : 0}`);
  return `${r.files.length} files, ${fmt(all)} (${parts.join(', ')})`;
}

function writeSummary(results, out, opts) {
  const cell = (s) => (s ? `${s.files} · ${fmt(s.bytes)}` : '–');
  const lines = [
    '# Files each game loads',
    '',
    `Loaded on ${new Date().toISOString().slice(0, 10)} as ${opts.desktop ? 'a desktop browser' : `a ${PHONE} phone`}, `
      + `${opts.direct ? 'opening each launch address directly' : 'inside a hulusport.com frame like the real site'}. `
      + 'Each cell is "files · size"; sizes are unpacked file sizes. '
      + 'Full lists, with every address, are in the per-game JSON files.',
    '',
    `| # | Game | Files | Size | Download | ${MAIN_COLUMNS.map((k) => LABEL[k]).join(' | ')} | Other |`,
    `|---|---|---|---|---|${MAIN_COLUMNS.map(() => '---').join('|')}|---|`,
  ];
  const csv = [['rank', 'name', 'slug', 'files', 'bytes', 'download_bytes',
    ...TYPES.flatMap(([k]) => [`${k}_files`, `${k}_bytes`]), 'error'].join(',')];
  const q = (v) => (/[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
  results.forEach((r, i) => {
    const n = r.rank || i + 1;
    if (r.error) {
      lines.push(`| ${n} | ${r.name} | failed: ${r.error} |  |  | ${MAIN_COLUMNS.map(() => '').join(' | ')} |  |`);
      csv.push([n, r.name, r.slug, '', '', '', ...TYPES.flatMap(() => ['', '']), r.error].map(q).join(','));
      return;
    }
    const t = totals(r.files);
    const all = r.files.reduce((s, f) => s + (f.bytes ?? f.transferBytes ?? 0), 0);
    const dl = r.files.reduce((s, f) => s + (f.transferBytes ?? 0), 0);
    const rest = Object.entries(t).filter(([k]) => !MAIN_COLUMNS.includes(k))
      .reduce((s, [, v]) => ({ files: s.files + v.files, bytes: s.bytes + v.bytes }), { files: 0, bytes: 0 });
    lines.push(`| ${n} | ${r.name} | ${r.files.length} | ${fmt(all)} | ${fmt(dl)} | `
      + `${MAIN_COLUMNS.map((k) => cell(t[k])).join(' | ')} | ${cell(rest.files ? rest : null)} |`);
    csv.push([n, r.name, r.slug, r.files.length, all, dl,
      ...TYPES.flatMap(([k]) => [t[k] ? t[k].files : 0, t[k] ? t[k].bytes : 0]), ''].map(q).join(','));
  });
  lines.push('', '## Details', '');
  results.forEach((r, i) => {
    lines.push(`### ${r.rank || i + 1}. ${r.name} (\`${r.slug}\`)`, '');
    if (r.error) {
      lines.push(`Failed: ${r.error}`, '');
      if (r.files) lines.push(`Files loaded by then: ${r.files.length}. Failed requests: ${r.failed.length}. Both are listed in its JSON file.`, '');
      return;
    }
    const hosts = {};
    for (const f of r.files) hosts[f.host] = (hosts[f.host] || 0) + 1;
    lines.push(`- Waited ${r.seconds} s. Served from: ${Object.entries(hosts).sort((a, b) => b[1] - a[1])
      .map(([h, c]) => `${h} (${c})`).join(', ') || 'nothing'}`);
    const t = totals(r.files);
    const others = Object.entries(t).filter(([k]) => !MAIN_COLUMNS.includes(k));
    if (others.length) lines.push(`- Other: ${others.map(([k, v]) => `${LABEL[k]} ${v.files} (${fmt(v.bytes)})`).join(', ')}`);
    const big = [...r.files].sort((a, b) => (b.bytes ?? 0) - (a.bytes ?? 0)).slice(0, 5);
    if (big.length) lines.push(`- Largest files: ${big.map((f) => `${f.url.split('/').pop() || f.url} (${fmt(f.bytes)})`).join(', ')}`);
    if (r.websockets.length) lines.push(`- Live connections (WebSocket): ${r.websockets.join(', ')}`);
    for (const s of r.storage) {
      const bits = [];
      if (s.localStorage && s.localStorage.keys.length) bits.push(`localStorage ${s.localStorage.keys.length} keys (${fmt(s.localStorage.bytes)}): ${s.localStorage.keys.slice(0, 8).join(', ')}${s.localStorage.keys.length > 8 ? ', …' : ''}`);
      if (s.sessionStorage && s.sessionStorage.keys.length) bits.push(`sessionStorage ${s.sessionStorage.keys.length} keys (${fmt(s.sessionStorage.bytes)})`);
      if (s.cacheStorage && s.cacheStorage.length) bits.push(`Cache Storage ${s.cacheStorage.map((c) => `${c.name} (${c.entries} files)`).join(', ')}`);
      if (s.indexedDB && s.indexedDB.length) bits.push(`IndexedDB ${s.indexedDB.join(', ')}`);
      if (s.serviceWorkers && s.serviceWorkers.length) bits.push(`service worker ${s.serviceWorkers.join(', ')}`);
      if (s.usageBytes) bits.push(`${fmt(s.usageBytes)} used in total`);
      if (bits.length) lines.push(`- Saved on the phone by ${s.origin}: ${bits.join('; ')}`);
    }
    if (r.failed.length) lines.push(`- Failed requests: ${r.failed.length}`);
    lines.push('');
  });
  fs.writeFileSync(path.join(out, 'summary.md'), lines.join('\n'));
  fs.writeFileSync(path.join(out, 'summary.csv'), csv.join('\n') + '\n');
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  let games;
  if (opts.urls.length) games = opts.urls.map((u, i) => ({ rank: i + 1, slug: `url-${i + 1}`, name: hostOf(u), url: u }));
  else if (opts.slugs.length) games = opts.slugs.map((s, i) => ({ rank: i + 1, slug: s, name: s }));
  else if (opts.virtual) games = virtualGames();
  else games = top30();

  let token = null;
  if (games.some((g) => !g.url)) {
    token = parseToken(process.env.HULU_TOKEN
      || await askHidden('Paste your Hulusport token (it is not shown), then press Enter: '));
    if (!token) die('No token given.');
  }

  fs.mkdirSync(opts.out, { recursive: true });
  const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
  const proxyOpt = proxy ? { server: proxy } : undefined;
  const api = await request.newContext({
    proxy: proxyOpt,
    extraHTTPHeaders: { Accept: 'application/json', Origin: 'https://hulusport.com', Referer: 'https://hulusport.com/' },
  });
  const browser = await chromium.launch({
    headless: !opts.headed,
    proxy: proxyOpt,
    args: ['--autoplay-policy=no-user-gesture-required'],
  });

  const results = [];
  for (const [i, g] of games.entries()) {
    process.stdout.write(`[${i + 1}/${games.length}] ${g.name} ... `);
    try {
      const launch = g.url || await launchAddress(api, token, g.slug, !opts.desktop);
      const r = await inventory(browser, launch, opts);
      const result = {
        rank: g.rank, slug: g.slug, name: g.name,
        device: opts.desktop ? 'desktop' : PHONE,
        launchHost: KEEP_QUERY ? launch : hostOf(launch),
        checkedAt: new Date().toISOString(),
        ...r,
      };
      fs.writeFileSync(path.join(opts.out, `${g.slug.replace(/[^\w.-]/g, '_')}.json`), JSON.stringify(result, null, 1));
      results.push(result);
      console.log(result.error ? `failed: ${result.error}` : oneLine(result));
    } catch (e) {
      const error = reason(e);
      console.log(`failed: ${error}`);
      results.push({ rank: g.rank, slug: g.slug, name: g.name, error });
      if (e.fatal) {
        console.error('Stopping. Log in to hulusport.com again, copy the new token and re-run.');
        process.exitCode = 1;
        break;
      }
    }
    if (i < games.length - 1) await new Promise((r) => setTimeout(r, 2000));
  }
  await browser.close();
  await api.dispose();
  writeSummary(results, opts.out, opts);
  console.log(`\nWrote ${path.join(opts.out, 'summary.md')}, summary.csv and one JSON file per game.`);
}

main().catch((e) => die(`Error: ${e.message}`));
