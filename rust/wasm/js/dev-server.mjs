// Local dev server for the browser proof of concept (127.0.0.1 only):
//   /bucket/*   -> the public v3 bucket, Range forwarded (the bucket sends no CORS headers, so
//                  the browser reads it same-origin through here)
//   /out/*      -> the wasm build (rust/wasm/out), /js/* -> this folder
//   /aois/*     -> rust/geo/proof/aois, /expected/* -> the expected dir (argv[2])
//   POST /report -> prints the page's result (and exits with --once: headless runs)
// usage: node dev-server.mjs [expected dir] [port] [--once]
import { createReadStream, existsSync, statSync } from 'node:fs';
import { createServer } from 'node:http';
import { dirname, extname, join, normalize, resolve } from 'node:path';
import { Readable } from 'node:stream';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const once = process.argv.includes('--once');
const args = process.argv.slice(2).filter((a) => a !== '--once');
const BUCKET = 'https://storage.googleapis.com/assets-geo/v3';
const roots = {
  out: resolve(here, '..', 'out'),
  js: here,
  aois: resolve(here, '..', '..', 'geo', 'proof', 'aois'),
  expected: resolve(args[0] ?? join(here, '..', '..', 'geo', 'proof', 'expected')),
};
const port = Number(args[1] ?? 8787);
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.json': 'application/json', '.geojson': 'application/json' };

async function proxy(req, res, path) {
  const headers = req.headers.range ? { range: req.headers.range } : {};
  const up = await fetch(`${BUCKET}/${path}`, { method: req.method, headers });
  const out = {};
  for (const h of ['content-length', 'content-range', 'accept-ranges', 'content-type']) {
    if (up.headers.has(h)) out[h] = up.headers.get(h);
  }
  res.writeHead(up.status, out);
  if (req.method === 'HEAD' || !up.body) res.end();
  else Readable.fromWeb(up.body).pipe(res);
}

createServer(async (req, res) => {
  try {
    const url = new URL(req.url, 'http://localhost');
    if (req.method === 'POST' && url.pathname === '/report') {
      let body = '';
      for await (const c of req) body += c;
      console.log(body);
      res.end('ok');
      if (once) setTimeout(() => process.exit(0), 100);
      return;
    }
    const [, top, ...rest] = url.pathname.split('/');
    if (top === 'bucket') return await proxy(req, res, rest.join('/'));
    const root = roots[top] ?? (url.pathname === '/' ? here : null);
    const file = root && normalize(join(root, url.pathname === '/' ? 'poc.html' : rest.join('/')));
    if (!file || !file.startsWith(root) || !existsSync(file) || !statSync(file).isFile()) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { 'content-type': TYPES[extname(file)] ?? 'application/octet-stream' });
    createReadStream(file).pipe(res);
  } catch (e) {
    console.error(e);
    if (!res.headersSent) res.writeHead(502);
    res.end();
  }
}).listen(port, '127.0.0.1', () => console.error(`http://127.0.0.1:${port}/`));
