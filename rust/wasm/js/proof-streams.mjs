// Stream proof: the wasm runners' NDJSON against Python's recorded lines, byte for byte, with the
// six database components replayed from the recording (`provided`), as geo/tests/streams.rs does.
// usage: node proof-streams.mjs [kind ...]   kinds: analysis site-characterisation threat pathway
//   expected: rust/wasm/proof/expected-linux (box pyout), threat falls back to geo/proof/expected
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { diff } from './compare.mjs';
import { loadNbsGeo } from './nbs-geo.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const build = resolve(here, '..', 'out');
const linux = resolve(here, '..', 'proof', 'expected-linux');
const windows = resolve(here, '..', '..', 'geo', 'proof', 'expected');
const aoiDir = resolve(here, '..', '..', 'geo', 'proof', 'aois');
const BUCKET = 'https://storage.googleapis.com/assets-geo/v3';
const KINDS = { analysis: 'stream_analysis', 'site-characterisation': 'stream_site_characterisation', threat: 'stream_threat', pathway: 'run_pathway' };

const curlIO = {
  size(url) {
    const head = execFileSync('curl', ['-sSI', url], { encoding: 'latin1' });
    const status = Number(head.split(' ')[1]);
    if (status === 404) return null;
    if (status !== 200) throw new Error(`HEAD ${url}: ${status}`);
    return Number(/^content-length:\s*(\d+)/im.exec(head)[1]);
  },
  range(url, start, end) {
    return new Uint8Array(execFileSync('curl', ['-sSf', '-r', `${start}-${end}`, url], { maxBuffer: 1 << 30 }));
  },
};

const expectedFile = (dir, aoi, ext) => [linux, windows].map((root) => join(root, dir, `${aoi}.${ext}`)).find(existsSync);

const { default: createNbsGeo } = await import(pathToFileURL(join(build, 'nbstool-wasm.js')).href);
const geo = await loadNbsGeo(createNbsGeo, { baseUrl: BUCKET, io: curlIO, locateFile: (f) => join(build, f) });
const mappingKeys = JSON.parse(readFileSync(resolve(here, '..', 'proof', 'mapping-keys.json'), 'utf8'));

const kinds = process.argv.slice(2).length ? process.argv.slice(2) : Object.keys(KINDS);
const aois = readdirSync(aoiDir).filter((f) => f.endsWith('.geojson')).map((f) => f.slice(0, -8)).sort();
let pass = 0;
let total = 0;
for (const kind of kinds) {
  const dir = KINDS[kind];
  for (const aoi of aois) {
    const ext = kind === 'pathway' ? 'json' : 'ndjson';
    const file = expectedFile(dir, aoi, ext);
    if (!file) { console.log(`${kind} ${aoi}: no recording`); continue; }
    total++;
    const providedFile = expectedFile(dir, aoi, 'provided.json');
    const request = {
      aoi: JSON.parse(readFileSync(join(aoiDir, `${aoi}.geojson`), 'utf8')),
      aoh_root: 'habitat_area_v3',
      mapping_keys: mappingKeys,
      process: null,
    };
    // the recording goes in as raw text: JSON.parse would turn Python's 0.0 into 0 and change the line
    const requestText = providedFile
      ? `${JSON.stringify(request).slice(0, -1)},"provided":${readFileSync(providedFile, 'utf8')}}`
      : JSON.stringify(request);
    const t0 = performance.now();
    const before = geo.stats.requests;
    try {
      if (kind === 'pathway') {
        const r = geo.pathway(requestText);
        if (r.error) throw Object.assign(new Error(r.error.message), { kind: r.error.kind });
        const [d] = diff(JSON.parse(readFileSync(file, 'utf8')), r.ok);
        if (!d.length) pass++;
        console.log(`${kind} ${aoi}: ${d.length ? `${d.length} DIFF` : 'EXACT'} (${Math.round(performance.now() - t0)} ms, ${geo.stats.requests - before} req)`);
        d.slice(0, 5).forEach((l) => console.log(`   ${l}`));
        continue;
      }
      const want = readFileSync(file, 'utf8').split('\n').filter(Boolean);
      const got = [];
      const s = geo.openStream(kind, requestText);
      try {
        for (let line = s.next(); line !== null; line = s.next()) got.push(line);
      } finally {
        s.close();
      }
      const bad = [];
      for (let i = 0; i < Math.max(want.length, got.length); i++) {
        if (want[i] !== got[i]) bad.push(`line ${i} ${JSON.parse(want[i] ?? got[i]).process}`);
      }
      if (!bad.length) pass++;
      console.log(`${kind} ${aoi}: ${bad.length ? `${bad.length}/${want.length} lines differ` : `BYTE-EQUAL ${want.length} lines`} (${Math.round(performance.now() - t0)} ms, ${geo.stats.requests - before} req)`);
      bad.slice(0, 8).forEach((l) => console.log(`   ${l}`));
    } catch (e) {
      console.log(`${kind} ${aoi}: ERROR ${e.kind ?? ''} ${e.message} ${geo.stats.errors.slice(-1)}`);
    }
  }
}
console.log(`${pass}/${total} pass; ${geo.stats.requests} requests, ${(geo.stats.bytes / 1e6).toFixed(1)} MB`);
