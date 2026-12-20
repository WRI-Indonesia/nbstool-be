// Proof harness: land cover 1.8 from the wasm build (in node, rasters read from the bucket with
// curl range requests) against the recorded Python output, for every AOI of rust/geo/proof/aois.
// usage: node proof.mjs <dir with nbstool-wasm.js/.wasm> [expected dir, default rust/geo/proof/expected]
import { execFileSync } from 'node:child_process';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { diff } from './compare.mjs';
import { loadNbsGeo } from './nbs-geo.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const build = resolve(process.argv[2] ?? join(here, '..', 'out'));
const proof = resolve(here, '..', '..', 'geo', 'proof');
const expectedDir = resolve(process.argv[3] ?? join(proof, 'expected'));
const BUCKET = 'https://storage.googleapis.com/assets-geo/v3';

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

const { default: createNbsGeo } = await import(pathToFileURL(join(build, 'nbstool-wasm.js')).href);
const geo = await loadNbsGeo(createNbsGeo, {
  baseUrl: BUCKET,
  io: curlIO,
  locateFile: (f) => join(build, f),
});

let exact = 0;
const aois = readdirSync(join(proof, 'aois')).filter((f) => f.endsWith('.geojson')).map((f) => f.slice(0, -8)).sort();
for (const name of aois) {
  const t0 = performance.now();
  const before = { ...geo.stats };
  const r = geo.landCover(readFileSync(join(proof, 'aois', `${name}.geojson`), 'utf8'));
  const ms = Math.round(performance.now() - t0);
  const io = `${geo.stats.requests - before.requests} req, ${((geo.stats.bytes - before.bytes) / 1e6).toFixed(1)} MB`;
  if (r.error) {
    console.log(`${name}: ERROR ${r.error.kind}: ${r.error.message} (${ms} ms, ${io}) ${geo.stats.errors.slice(-1)}`);
    continue;
  }
  const expected = JSON.parse(readFileSync(join(expectedDir, 'land_cover', `${name}.json`), 'utf8'));
  const [d, rel] = diff(expected, r.ok);
  if (!d.length) exact++;
  console.log(`${name}: ${d.length ? `${d.length} DIFF, max rel ${rel.toExponential(2)}` : 'EXACT'} (${ms} ms, ${io})`);
  for (const line of d.slice(0, 5)) console.log(`   ${line}`);
}
console.log(`${exact}/${aois.length} EXACT; heads ${geo.stats.heads}, requests ${geo.stats.requests}, ${(geo.stats.bytes / 1e6).toFixed(1)} MB`);
