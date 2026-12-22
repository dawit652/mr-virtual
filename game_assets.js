#!/usr/bin/env node
/**
 * Load the virtual games in data/virtual_games.csv together with their
 * logos saved by `python3 fetch_games.py logos` (data/logos/<slug>.<ext>).
 *
 * Usage:
 *   node game_assets.js               # summary, plus games with no local logo
 *   node game_assets.js manifest      # data/game_assets.json (for a browser page)
 *   node game_assets.js logo 10111-goldenrace > horse.png
 *
 * As a module:
 *   const assets = require("./game_assets");
 *   const games = assets.loadGames();          // [{slug, name, provider, logoFile, ...}]
 *   const png = assets.loadLogo("10111-goldenrace");  // Buffer, or null
 */
"use strict";

const fs = require("fs");
const path = require("path");

const HERE = __dirname;
const DATA = path.join(HERE, "data");
const CSV_PATH = path.join(DATA, "virtual_games.csv");
const LOGO_DIR = path.join(DATA, "logos");
const MANIFEST_PATH = path.join(DATA, "game_assets.json");
const BOOL_FIELDS = ["demo_support", "mobile", "desktop"];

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

/**
 * Every game from the CSV. Each game gets:
 *   logoUrl   the remote logo (the CSV `logo` column)
 *   logoFile  the local logo relative to this folder ("data/logos/x.png"), or null
 *   logoPath  the same as an absolute path, or null
 */
function loadGames() {
  const logos = logoIndex();
  return parseCsv(fs.readFileSync(CSV_PATH, "utf8")).map(g => {
    for (const k of BOOL_FIELDS) g[k] = g[k] === "True";
    const file = logos.get(g.slug);
    const { logo, ...rest } = g;
    return {
      ...rest,
      logoUrl: logo,
      logoFile: file ? `data/logos/${file}` : null,
      logoPath: file ? path.join(LOGO_DIR, file) : null,
    };
  });
}

/** The local logo for one game as a Buffer, or null if it was never saved. */
function loadLogo(slug) {
  const file = logoIndex().get(slug);
  return file ? fs.readFileSync(path.join(LOGO_DIR, file)) : null;
}

/** Games grouped by provider slug. */
function byProvider(games = loadGames()) {
  const out = {};
  for (const g of games) (out[g.provider_slug] ||= []).push(g);
  return out;
}

/** Write data/game_assets.json: the games with relative logo paths, for use from a web page. */
function writeManifest() {
  const games = loadGames().map(({ logoPath, ...g }) => g);
  fs.writeFileSync(MANIFEST_PATH, JSON.stringify(games, null, 1) + "\n");
  return games;
}

function main(argv) {
  const [cmd, arg] = argv;
  if (!cmd) {
    const games = loadGames();
    const missing = games.filter(g => !g.logoFile);
    console.log(`${games.length} games, ${games.length - missing.length} with a local logo`);
    for (const [p, gs] of Object.entries(byProvider(games))) console.log(`  ${p}: ${gs.length}`);
    for (const g of missing) console.log("  no logo:", g.slug);
    if (missing.length) console.log("Run `python3 fetch_games.py logos` to fetch them.");
  } else if (cmd === "manifest") {
    const games = writeManifest();
    console.log(`${path.relative(HERE, MANIFEST_PATH)}: ${games.length} games`);
  } else if (cmd === "logo" && arg) {
    const buf = loadLogo(arg);
    if (!buf) { console.error(`no local logo for ${arg}`); process.exit(1); }
    process.stdout.write(buf);
  } else {
    console.error("usage: node game_assets.js [manifest | logo <slug>]");
    process.exit(2);
  }
}

module.exports = { parseCsv, loadGames, loadLogo, byProvider, writeManifest };

if (require.main === module) main(process.argv.slice(2));
