/** Every difference between two parsed JSON values, numbers exactly: [paths, max relative difference]. */
export function diff(e, a, path = '', out = [], worst = { rel: 0 }) {
  if (typeof e === 'number' && typeof a === 'number') {
    if (e !== a) {
      const rel = Math.abs(e - a) / Math.max(Math.abs(e), Math.abs(a));
      worst.rel = Math.max(worst.rel, rel);
      out.push(`${path}: ${e} != ${a} (rel ${rel.toExponential(2)})`);
    }
  } else if (Array.isArray(e) && Array.isArray(a)) {
    if (e.length !== a.length) out.push(`${path}: length ${e.length} != ${a.length}`);
    for (let i = 0; i < Math.min(e.length, a.length); i++) diff(e[i], a[i], `${path}[${i}]`, out, worst);
  } else if (e && a && typeof e === 'object' && typeof a === 'object') {
    for (const k of new Set([...Object.keys(e), ...Object.keys(a)])) {
      if (!(k in a)) out.push(`${path}.${k}: missing`);
      else if (!(k in e)) out.push(`${path}.${k}: extra`);
      else diff(e[k], a[k], `${path}.${k}`, out, worst);
    }
  } else if (e !== a) {
    out.push(`${path}: ${JSON.stringify(e)} != ${JSON.stringify(a)}`);
  }
  return [out, worst.rel];
}
