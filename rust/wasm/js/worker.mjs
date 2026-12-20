// Module worker: loads the wasm analyzer once, answers {id, geojson} with {id, result, ms, io}.
import { loadNbsGeo, xhrIO } from './nbs-geo.mjs';

const OUT = new URL('../out/', import.meta.url);
const ready = import(new URL('nbstool-wasm.js', OUT).href).then(({ default: createNbsGeo }) =>
  loadNbsGeo(createNbsGeo, {
    baseUrl: new URL('/bucket', self.location.origin).href,
    io: xhrIO,
    locateFile: (f) => new URL(f, OUT).href,
  }),
);

self.onmessage = async ({ data: { id, geojson } }) => {
  try {
    const geo = await ready;
    const before = { ...geo.stats };
    const t0 = performance.now();
    const result = geo.landCover(geojson);
    self.postMessage({
      id,
      result,
      ms: Math.round(performance.now() - t0),
      io: { requests: geo.stats.requests - before.requests, bytes: geo.stats.bytes - before.bytes },
      errors: geo.stats.errors,
    });
  } catch (e) {
    self.postMessage({ id, result: { error: { kind: 'WorkerError', message: String(e) } } });
  }
};
