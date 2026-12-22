#!/usr/bin/env node
/**
 * Load every virtual game in data/virtual_games.csv with its logo from
 * data/logos/<slug>.<ext> (saved by `python3 fetch_games.py logos`).
 *
 * In a web page (serve this folder over http, not file://):
 *   <script src="game_assets.js"></script>
 *   const { games, images, failed } = await GameAssets.loadAll({
 *     onProgress: (done, total, game) => { ... },
 *   });
 *   images.get("10111-goldenrace")   // a decoded HTMLImageElement
 *
 * Opening games needs the page served by serve.py, started with your own
 * HULU_TOKEN (hulusport only launches games for a logged-in player):
 *   await GameAssets.openGame("10111-goldenrace", someDiv)  // iframe with the game
 *
 * In Node:
 *   const GameAssets = require("./game_assets");
 *   const { images } = await GameAssets.loadAll();
 *   images.get("10111-goldenrace")   // a Buffer with the image file
 *
 * Only the games that launched in the last check (data/working_games.json):
 *   await GameAssets.loadAll({ working: true })   // or GameAssets.listWorking()
 *
 * Command line:
 *   node game_assets.js               # load all logos and report the result
 *   node game_assets.js working       # the same for the working games only
 *   node game_assets.js manifest      # rebuild data/game_assets.json (the page reads it)
 *                                     # and data/working_games.csv (for a spreadsheet)
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(true);
  else root.GameAssets = factory(false);
})(typeof self !== "undefined" ? self : this, function (isNode) {
  "use strict";

  const BOOL_FIELDS = ["demo_support", "mobile", "desktop"];
  let listGames, loadLogo, workingSlugs; // set below for the browser or for Node

  // Folder this script was served from, so the page can live anywhere.
  const scriptBase = !isNode && document.currentScript
    ? new URL(".", document.currentScript.src).href
    : "";

  /** Run fn over items, at most `limit` at a time. */
  async function pool(items, limit, fn) {
    let next = 0;
    const worker = async () => {
      while (next < items.length) {
        const i = next++;
        await fn(items[i], i);
      }
    };
    await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  }

  /** The games listed in data/working_games.json (the ones that launched in the last check). */
  async function listWorking(base = scriptBase) {
    const [games, slugs] = await Promise.all([listGames(base), workingSlugs(base)]);
    const wanted = new Set(slugs);
    return games.filter(g => wanted.has(g.slug));
  }

  /**
   * Load every game and its logo.
   * Returns {games, images: Map(slug -> image), failed: [{game, error}]}.
   * Options: onProgress(done, total, game), concurrency, base (browser: folder URL),
   * working (only the games in data/working_games.json).
   */
  async function loadAll({ onProgress, concurrency = 12, base = scriptBase, working = false } = {}) {
    const games = working ? await listWorking(base) : await listGames(base);
    const images = new Map();
    const failed = [];
    let done = 0;
    await pool(games, concurrency, async game => {
      try {
        images.set(game.slug, await loadLogo(game, base));
      } catch (error) {
        failed.push({ game, error });
      }
      done++;
      if (onProgress) onProgress(done, games.length, game);
    });
    return { games, images, failed };
  }

  // ---------------------------------------------------------------- browser

  if (!isNode) {
    listGames = async base => {
      const r = await fetch(new URL("data/game_assets.json", base));
      if (!r.ok) throw new Error(`data/game_assets.json: HTTP ${r.status}`);
      return r.json();
    };

    workingSlugs = async base => {
      const r = await fetch(new URL("data/working_games.json", base));
      if (!r.ok) throw new Error(`data/working_games.json: HTTP ${r.status}`);
      return (await r.json()).slugs;
    };

    loadLogo = (game, base) => {
      if (!game.logoFile) return Promise.reject(new Error("no local logo"));
      return new Promise((resolve, reject) => {
        const img = new Image();
        img.alt = game.name;
        img.onload = () => img.decode().then(() => resolve(img), () => resolve(img));
        img.onerror = () => reject(new Error(`could not load ${game.logoFile}`));
        img.src = new URL(game.logoFile, base).href;
      });
    };

    /** Ask serve.py for a fresh launcher URL for one game. */
    async function launchGame(slug, base = scriptBase) {
      const r = await fetch(new URL(`launch/${encodeURIComponent(slug)}`, base));
      const data = await r.json().catch(() => ({}));
      if (!r.ok || !data.url) throw new Error(data.error || `launch ${slug}: HTTP ${r.status}`);
      return data.url;
    }

    /**
     * Launch a game into an iframe inside `container`. Resolves with the iframe
     * once it fires load, or rejects after `timeout` ms.
     */
    async function openGame(slug, container, { timeout = 30000, base = scriptBase } = {}) {
      const url = await launchGame(slug, base);
      const frame = document.createElement("iframe");
      frame.allow = "autoplay; fullscreen";
      frame.dataset.slug = slug;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`${slug}: no load after ${timeout} ms`)), timeout);
        frame.onload = () => { clearTimeout(timer); resolve(frame); };
        frame.src = url;
        container.replaceChildren(frame);
      });
    }

    return {
      loadAll, launchGame, openGame,
      listGames: () => listGames(scriptBase),
      listWorking: () => listWorking(scriptBase),
    };
  }

  // ------------------------------------------------------------------- node

  const fs = require("fs");
  const path = require("path");
  const DATA = path.join(__dirname, "data");
  const CSV_PATH = path.join(DATA, "virtual_games.csv");
  const LOGO_DIR = path.join(DATA, "logos");
  const MANIFEST_PATH = path.join(DATA, "game_assets.json");
  const WORKING_PATH = path.join(DATA, "working_games.json");
  const WORKING_CSV_PATH = path.join(DATA, "working_games.csv");

  /** Parse CSV text into an array of objects keyed by the header row. Handles quoted fields. */
  function parseCsv(text) {
    const rows = [];
    let row = [], field = "", quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"' && text[i + 1] === '"') { field += '"'; i++; }
        else if (c === '"') quoted = false;
        else field += c;
      } else if (c === '"') quoted = true;
      else if (c === ",") { row.push(field); field = ""; }
      else if (c === "\n" || c === "\r") {
        if (c === "\r" && text[i + 1] === "\n") i++;
        row.push(field); field = "";
        if (row.length > 1 || row[0] !== "") rows.push(row);
        row = [];
      } else field += c;
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    const [header, ...body] = rows;
    return body.map(r => Object.fromEntries(header.map((h, i) => [h, r[i] ?? ""])));
  }

  /** Map slug -> logo file name for everything in data/logos. */
  function logoIndex() {
    if (!fs.existsSync(LOGO_DIR)) return new Map();
    const index = new Map();
    for (const file of fs.readdirSync(LOGO_DIR)) {
      const ext = path.extname(file);
      if (ext) index.set(file.slice(0, -ext.length), file);
    }
    return index;
  }

  /** Games from the CSV, with logoUrl (remote) and logoFile ("data/logos/x.png" or null). */
  listGames = async () => {
    const logos = logoIndex();
    return parseCsv(fs.readFileSync(CSV_PATH, "utf8")).map(g => {
      for (const k of BOOL_FIELDS) g[k] = g[k] === "True";
      const { logo, ...rest } = g;
      const file = logos.get(g.slug);
      return { ...rest, logoUrl: logo, logoFile: file ? `data/logos/${file}` : null };
    });
  };

  workingSlugs = async () => JSON.parse(fs.readFileSync(WORKING_PATH, "utf8")).slugs;

  loadLogo = game => {
    if (!game.logoFile) return Promise.reject(new Error("no local logo"));
    return fs.promises.readFile(path.join(__dirname, game.logoFile));
  };

  /** One CSV field, quoted when needed; booleans as True/False like data/virtual_games.csv. */
  function csvField(value) {
    const s = typeof value === "boolean" ? (value ? "True" : "False") : String(value ?? "");
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }

  /** Write data/working_games.csv: the working games with name, provider and logo, for a spreadsheet. */
  async function writeWorkingCsv() {
    const games = await listWorking();
    const cols = ["slug", "game_id", "name", "provider_slug", "provider", "demo_support", "mobile", "desktop",
                  "logo", "logo_file"];
    const value = (g, c) => (c === "logo" ? g.logoUrl : c === "logo_file" ? g.logoFile : g[c]);
    const lines = [cols.join(","), ...games.map(g => cols.map(c => csvField(value(g, c))).join(","))];
    fs.writeFileSync(WORKING_CSV_PATH, lines.join("\n") + "\n");
    return games;
  }

  /** Write data/game_assets.json, which loadAll() reads in the browser, and data/working_games.csv. */
  async function writeManifest() {
    const games = await listGames();
    fs.writeFileSync(MANIFEST_PATH, JSON.stringify(games, null, 1) + "\n");
    const working = fs.existsSync(WORKING_PATH) ? await writeWorkingCsv() : null;
    return { games, working };
  }

  async function main([cmd]) {
    if (cmd === "manifest") {
      const { games, working } = await writeManifest();
      console.log(`data/game_assets.json: ${games.length} games`);
      if (working) console.log(`data/working_games.csv: ${working.length} games`);
      return;
    }
    if (cmd && cmd !== "working") {
      console.error("usage: node game_assets.js [working | manifest]");
      process.exit(2);
    }
    const start = Date.now();
    const { games, images, failed } = await loadAll({
      working: cmd === "working",
      onProgress: process.stdout.isTTY &&
        ((done, total) => process.stdout.write(`\rloading ${done}/${total}`)),
    });
    let bytes = 0;
    for (const buf of images.values()) bytes += buf.length;
    console.log(`\rloaded ${images.size}/${games.length} logos, ` +
      `${(bytes / 1048576).toFixed(1)} MB in ${Date.now() - start} ms`);
    for (const { game, error } of failed) console.log(`  ${game.slug}: ${error.message}`);
    if (failed.length) {
      console.log("Run `python3 fetch_games.py logos` to fetch missing logos.");
      process.exitCode = 1;
    }
  }

  if (require.main === module) main(process.argv.slice(2));

  return { loadAll, listGames, listWorking, loadLogo, parseCsv, writeManifest, writeWorkingCsv };
});
