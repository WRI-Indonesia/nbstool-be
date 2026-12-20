// Diagnostic: run chosen processes of the analysis stream for one AOI and diff each line's
// data/error_status against the recorded line of the same process (numbers exactly).
// usage: node diag-streams.mjs <aoi> <process> [process ...]
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { diff } from './compare.mjs';
import { loadNbsGeo } from './nbs-geo.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const build = resolve(here, '..', 'out');
const exp = resolve(here, '..', 'proof', 'expected-linux', 'stream_analysis');
const [aoi, ...wanted] = process.argv.slice(2);

const curlIO = {
  size(url) {
    const head = execFileSync('curl', ['-sSI', url], { encoding: 'latin1' });
    const status = Number(head.split(' ')[1]);
    if (status === 404) return null;
    return Number(/^content-length:\s*(\d+)/im.exec(head)[1]);
  },
  range: (url, s, e) => new Uint8Array(execFileSync('curl', ['-sSf', '-r', `${s}-${e}`, url], { maxBuffer: 1 << 30 })),
};
const { default: createNbsGeo } = await import(pathToFileURL(join(build, 'nbstool-wasm.js')).href);
const geo = await loadNbsGeo(createNbsGeo, { baseUrl: 'https://storage.googleapis.com/assets-geo/v3', io: curlIO, locateFile: (f) => join(build, f) });

const want = new Map(readFileSync(join(exp, `${aoi}.ndjson`), 'utf8').split('\n').filter(Boolean).map((l) => [JSON.parse(l).process, l]));
const s = geo.openStream('analysis', {
  aoi: JSON.parse(readFileSync(resolve(here, '..', '..', 'geo', 'proof', 'aois', `${aoi}.geojson`), 'utf8')),
  aoh_root: 'habitat_area_v3',
  mapping_keys: JSON.parse(readFileSync(resolve(here, '..', 'proof', 'mapping-keys.json'), 'utf8')),
  process: wanted,
  provided: JSON.parse(readFileSync(join(exp, `${aoi}.provided.json`), 'utf8')),
});
for (let line = s.next(); line !== null; line = s.next()) {
  const g = JSON.parse(line);
  if (!wanted.includes(g.process)) continue;
  const e = JSON.parse(want.get(g.process));
  const [d, rel] = diff({ data: e.data, error_status: e.error_status }, { data: g.data, error_status: g.error_status });
  console.log(`${g.process}: ${d.length} diffs, max rel ${rel.toExponential(2)}`);
  d.slice(0, 12).forEach((x) => console.log(`   ${x.slice(0, 300)}`));
}
s.close();
