// Loader for nbstool-wasm (the v3 analyzer compiled to wasm32-unknown-emscripten).
//
// GDAL I/O is synchronous, so rasters are files of the emscripten FS whose reads are synchronous
// HTTP range requests: XMLHttpRequest in a Web Worker (browser), curl in node (proof harness).
// `/bucket/v3_<layer>` (what layer_path gives under the local root) maps to `<baseUrl>/<layer>`;
// a file appears on its first lookup (one 1-byte range GET for its size), a 404 is ENOENT.
// The same file is shipped as nbstool-fe-next public/nbs-geo/nbs-geo.mjs: keep the two identical.

const ENOENT = 44;
const EIO = 29;

/** Synchronous range I/O for a Web Worker (sync XHR is not allowed on the main thread). */
export const xhrIO = {
  size(url) {
    // Total from Content-Range ("bytes 0-0/N", or "bytes */0" with 416 for an empty file):
    // survives proxies that drop or rewrite Content-Length.
    const x = new XMLHttpRequest();
    x.open('GET', url, false);
    x.setRequestHeader('Range', 'bytes=0-0');
    x.send();
    if (x.status === 404) return null;
    const total = /\/(\d+)$/.exec(x.getResponseHeader('Content-Range') ?? '');
    if ((x.status !== 206 && x.status !== 416) || !total) throw new Error(`size ${url}: ${x.status}`);
    return Number(total[1]);
  },
  range(url, start, end) {
    const x = new XMLHttpRequest();
    x.open('GET', url, false);
    x.responseType = 'arraybuffer';
    x.setRequestHeader('Range', `bytes=${start}-${end}`);
    x.send();
    if (x.status === 206) return new Uint8Array(x.response);
    // 200 means the range was ignored and the whole (possibly multi-GB) file came back.
    throw new Error(`GET ${url} ${start}-${end}: ${x.status}`);
  },
};

/**
 * Mounts `root` as a lazily populated read-only view of `baseUrl`.
 * @returns stats {heads, requests, bytes, errors}
 */
export function mountBucket(Module, root, baseUrl, io, { chunkSize = 256 << 10, cacheBytes = 256 << 20 } = {}) {
  const FS = Module.FS;
  const stats = { heads: 0, requests: 0, bytes: 0, errors: [] };
  const cache = new Map(); // `${url}#${chunk}` -> Uint8Array; Map order = least recently used first
  let cached = 0;
  const missing = new Set();

  const get = (k) => {
    const d = cache.get(k);
    if (d) { cache.delete(k); cache.set(k, d); }
    return d;
  };
  const put = (k, d) => {
    cache.set(k, d);
    cached += d.length;
    for (const [old, od] of cache) {
      if (cached <= cacheBytes) break;
      cache.delete(old);
      cached -= od.length;
    }
  };

  function fill(f, c0, c1) {
    for (let c = c0; c <= c1; c++) {
      if (cache.has(`${f.url}#${c}`)) continue;
      let r = c; // one request per run of missing chunks
      while (r < c1 && !cache.has(`${f.url}#${r + 1}`)) r++;
      const s = c * chunkSize;
      const e = Math.min(f.size, (r + 1) * chunkSize) - 1;
      const data = io.range(f.url, s, e);
      stats.requests++;
      stats.bytes += data.length;
      if (data.length !== e - s + 1) throw new Error(`short read ${f.url} ${s}-${e}: ${data.length}`);
      for (let k = c; k <= r; k++) put(`${f.url}#${k}`, data.slice((k - c) * chunkSize, Math.min(data.length, (k - c + 1) * chunkSize)));
      c = r;
    }
  }

  function read(f, buffer, offset, length, position) {
    if (position >= f.size) return 0;
    const end = Math.min(f.size, position + length);
    try {
      fill(f, Math.floor(position / chunkSize), Math.floor((end - 1) / chunkSize));
    } catch (e) {
      stats.errors.push(String(e));
      throw new FS.ErrnoError(EIO);
    }
    let p = position;
    let o = offset;
    while (p < end) {
      const k = Math.floor(p / chunkSize);
      let d = get(`${f.url}#${k}`);
      if (!d) { // evicted by this same read
        try {
          fill(f, k, k);
        } catch (e) {
          stats.errors.push(String(e));
          throw new FS.ErrnoError(EIO);
        }
        d = get(`${f.url}#${k}`);
      }
      const i = p - k * chunkSize;
      const n = Math.min(end - p, d.length - i);
      buffer.set(d.subarray(i, i + n), o);
      p += n;
      o += n;
    }
    return end - position;
  }

  const urlOf = (rel) => {
    const [first, ...rest] = rel.split('/');
    return [baseUrl.replace(/\/$/, ''), first.replace(/^v3_/, ''), ...rest].join('/');
  };

  function lazyDir(dir, rel) {
    let creating = false; // FS.mkdir / createFile look the name up first: it must not exist yet
    dir.node_ops = {
      ...dir.node_ops,
      lookup(parent, name) {
        const path = rel ? `${rel}/${name}` : name;
        if (creating || missing.has(path)) throw new FS.ErrnoError(ENOENT);
        creating = true;
        try {
          const parentPath = FS.getPath(parent);
          if (!/\.[A-Za-z0-9]+$/.test(name)) { // no extension: a folder of the bucket
            const d = FS.mkdir(`${parentPath}/${name}`);
            lazyDir(d, path);
            return d;
          }
          const url = urlOf(path);
          let size;
          try {
            size = io.size(url);
            stats.heads++;
          } catch (e) {
            stats.errors.push(String(e));
            throw new FS.ErrnoError(EIO);
          }
          if (size == null) {
            missing.add(path);
            throw new FS.ErrnoError(ENOENT);
          }
          const node = FS.createFile(parentPath, name, {}, true, false);
          const f = { url, size };
          Object.defineProperty(node, 'usedBytes', { get: () => size });
          node.stream_ops = { ...node.stream_ops, read: (_s, buffer, offset, length, position) => read(f, buffer, offset, length, position) };
          return node;
        } finally {
          creating = false;
        }
      },
    };
  }

  FS.mkdirTree(root);
  lazyDir(FS.lookupPath(root).node, '');
  return stats;
}

/**
 * Instantiates the module and mounts the bucket.
 * @param createNbsGeo the MODULARIZE factory (nbstool-wasm.js)
 * @param opts {baseUrl, io, locateFile?}
 */
export async function loadNbsGeo(createNbsGeo, { baseUrl, io, locateFile, chunkSize, cacheBytes }) {
  const Module = await createNbsGeo({
    locateFile,
    preRun: [(m) => { m.ENV.PROJ_DATA = '/proj'; }],
  });
  const stats = mountBucket(Module, '/bucket', baseUrl, io, { chunkSize, cacheBytes });
  // Every char* the module returns is freed with nbs_free; every string we pass is ours to free.
  const take = (r) => {
    try {
      return Module.UTF8ToString(r);
    } finally {
      Module._nbs_free(r);
    }
  };
  const withStrings = (texts, fn) => {
    const ps = texts.map((t) => Module.stringToNewUTF8(t));
    try {
      return fn(...ps);
    } finally {
      for (const p of ps) Module._free(p);
    }
  };
  const call = (fn, text) => withStrings([text], (p) => JSON.parse(take(fn(p))));
  const json = (v) => (typeof v === 'string' ? v : JSON.stringify(v));
  return {
    stats,
    /** Land cover 1.8: {ok: [results, view_results]} or {error: {kind, message}}. */
    landCover: (geojson) => call(Module._nbs_land_cover, json(geojson)),
    /** {ok: pathway payload} | {error: {kind, message}} */
    pathway: (request) => call(Module._nbs_pathway, json(request)),
    /** {ok: {geometry, area_size}} | {error: {kind, message, status}} */
    polygon: (geometry) => call(Module._nbs_polygon, json(geometry)),
    /** {ok: FeatureCollection} | {error: {kind, message, status}} */
    upload: (filename, bytes) => {
      if (!Module.HEAPU8) throw new Error('nbstool-wasm.js must export HEAPU8 (EXPORTED_RUNTIME_METHODS)');
      const data = Module._malloc(Math.max(bytes.length, 1));
      try {
        Module.HEAPU8.set(bytes, data);
        return withStrings([filename], (f) => JSON.parse(take(Module._nbs_upload(f, data, bytes.length))));
      } finally {
        Module._free(data);
      }
    },
    /** Pull stream of NDJSON lines (no trailing newline); next() is null after the end line. */
    openStream: (kind, request) => {
      const h = withStrings([kind, json(request)], (k, r) => Module._nbs_stream_open(k, r));
      if (!h) {
        const e = JSON.parse(take(Module._nbs_last_error()));
        throw Object.assign(new Error(e.message), { kind: e.kind });
      }
      return {
        /** null after the end line; throws if the run broke off (a panic) */
        next: () => {
          const line = Module._nbs_stream_next(h);
          if (line) return take(line);
          const err = Module._nbs_last_error();
          if (err) {
            const e = JSON.parse(take(err));
            throw Object.assign(new Error(e.message), { kind: e.kind });
          }
          return null;
        },
        close: () => Module._nbs_stream_close(h),
      };
    },
  };
}
