// Upload proof: nbs_upload on the 56-file corpus of rust/vector/proof against the Python responses
// (as vector/tests/proof.rs compares them). The browser passes an empty session id, so the
// recorded session id inside GDAL error paths is blanked before comparing.
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { diff } from './compare.mjs';
import { loadNbsGeo } from './nbs-geo.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const build = resolve(here, '..', 'out');
const proof = resolve(here, '..', '..', 'vector', 'proof');
const SESSION = '11111111-2222-3333-4444-555555555555';

const { default: createNbsGeo } = await import(pathToFileURL(join(build, 'nbstool-wasm.js')).href);
const noNet = { size: () => null, range: () => { throw new Error('no network in the upload proof'); } };
const geo = await loadNbsGeo(createNbsGeo, { baseUrl: 'http://invalid', io: noNet, locateFile: (f) => join(build, f) });

let equal = 0;
const files = readdirSync(join(proof, 'expected')).sort();
for (const f of files) {
  const stem = f.replace(/\.json$/, '');
  const want = JSON.parse(readFileSync(join(proof, 'expected', f), 'utf8'));
  delete want.exc;
  if (typeof want.message === 'string') want.message = want.message.replaceAll(`${SESSION}`, '');
  const [name, data] = stem === '_empty_name' ? ['', Buffer.from('x')] : [stem, readFileSync(join(proof, 'files', stem))];
  const r = geo.upload(name, new Uint8Array(data));
  const got = r.ok ? { status: 200, body: r.ok } : { status: r.error.status, message: r.error.message };
  const [d] = diff(want, got);
  if (!d.length) equal++;
  else console.log(`${stem}: ${d.slice(0, 3).join(' | ')}`);
}
console.log(`${equal}/${files.length} uploads equal`);
