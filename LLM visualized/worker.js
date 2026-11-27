// Runs the model off the main thread so the page stays smooth.
import { loadTorchCheckpoint, GPTNeo, topK, sample } from './engine.js';

let model = null, cache = null, tokens = [], last = null;
const steers = {};          // name -> { layer, vec(unit), ref, strength, coef }
let locks = new Set(), lockGain = 4;
const CACHE_NAME = 'llm-visualized-v1';
// Strength 1 adds ~12% of the residual stream's size; around 4 (~50%) the model starts to lose coherence.
const STEER_SCALE = 0.12;
const post = (type, data = {}) => postMessage({ type, ...data });

async function fetchCached(url, label) {
  let store = null;
  try {
    store = await caches.open(CACHE_NAME);
    const hit = await store.match(url);
    if (hit) { post('progress', { label, loaded: 1, total: 1, cached: true }); return new Uint8Array(await hit.arrayBuffer()); }
  } catch (e) { store = null; }
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Download failed (${res.status}) for ${url}`);
  const total = +res.headers.get('content-length') || 0;
  const reader = res.body.getReader();
  let buf = total ? new Uint8Array(total) : null, chunks = [], got = 0, lastPost = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (buf && got + value.length <= total) buf.set(value, got);
    else { if (buf) { chunks.push(buf.subarray(0, got)); buf = null; } chunks.push(value); }
    got += value.length;
    const now = Date.now();
    if (now - lastPost > 100) { post('progress', { label, loaded: got, total }); lastPost = now; }
  }
  if (!buf || got !== buf.length) {
    const all = new Uint8Array(got); let o = 0;
    if (buf) { all.set(buf.subarray(0, got)); } else for (const c of chunks) { all.set(c, o); o += c.length; }
    buf = all;
  }
  post('progress', { label, loaded: got, total: got });
  if (store) store.put(url, new Response(buf)).catch(() => {});
  return buf;
}

function snapshot() {
  // Copy logits (the model reuses its buffer) and attach attention for the visualiser
  return { logits: Float32Array.from(last.logits), attn: last.attn };
}

function runToken(tok, wantInternals) {
  const r = model.forward(tok, cache, {
    wantAttn: wantInternals, wantLogits: wantInternals,
    steers: Object.values(steers), locks, lockGain,
  });
  return r;
}

function report(type, extra = {}) {
  const T = extra.temperature || 1;
  const { top } = topK(last.logits, 10, T);
  post(type, { len: tokens.length, top, attn: last.attn, ...extra });
}

const handlers = {
  async load({ repo }) {
    post('progress', { label: 'config', loaded: 0, total: 1 });
    const base = `https://huggingface.co/${repo}/resolve/main/`;
    const cfg = await (await fetch(base + 'config.json')).json();
    const bin = await fetchCached(base + 'pytorch_model.bin', 'weights');
    post('progress', { label: 'parsing', loaded: 1, total: 1 });
    const tensors = loadTorchCheckpoint(bin);
    model = new GPTNeo(cfg, tensors);
    cache = model.newCache(1024);
    let params = 0;
    for (const [n, t] of Object.entries(tensors)) if (n !== 'lm_head.weight') params += t.data.length;
    post('ready', { config: cfg, params, layers: model.nL, heads: model.nH, dim: model.d, maxLen: cache.maxLen });
  },

  reset({ ids, temperature }) {
    tokens = []; cache.len = 0;
    ids.forEach((id, i) => {
      tokens.push(id);
      const r = runToken(id, i === ids.length - 1);
      if (i === ids.length - 1) { last = r; last.logits = Float32Array.from(r.logits); }
    });
    report('state', { temperature });
  },

  step({ temperature, topk }) {
    if (tokens.length >= cache.maxLen - 1) { post('full'); return; }
    const t0 = performance.now();
    const { probs } = topK(last.logits, 1, temperature);
    const id = sample(probs, topk || 40);
    const p = probs[id];
    if (id === model.cfg.eos_token_id) { post('eos'); return; }
    tokens.push(id);
    last = runToken(id, true);
    last.logits = Float32Array.from(last.logits);
    report('token', { id, p, ms: performance.now() - t0, temperature });
  },

  rewind({ len, temperature }) {
    len = Math.max(1, Math.min(len, tokens.length));
    tokens.length = len;
    cache.len = len - 1;
    last = runToken(tokens[len - 1], true);
    last.logits = Float32Array.from(last.logits);
    report('state', { temperature });
  },

  // Re-read the whole text with the current steering / locks (updates the focus view)
  rerun({ temperature }) {
    const ids = tokens.slice();
    handlers.reset({ ids, temperature });
  },

  setSteer({ name, a, b, layer, strength }) {
    const va = model.meanResidual(a, layer), vb = model.meanResidual(b, layer);
    const vec = new Float32Array(model.d);
    let n = 0, na = 0, nb = 0;
    for (let i = 0; i < model.d; i++) { vec[i] = va[i] - vb[i]; n += vec[i] ** 2; na += va[i] ** 2; nb += vb[i] ** 2; }
    n = Math.sqrt(n) || 1;
    for (let i = 0; i < model.d; i++) vec[i] /= n;
    const ref = (Math.sqrt(na) + Math.sqrt(nb)) / 2;   // typical size of the residual stream at this layer
    steers[name] = { layer, vec, ref, strength: strength || 0, coef: 0 };
    steers[name].coef = steers[name].strength * ref * STEER_SCALE;
    post('steerReady', { name });
  },

  setStrength({ name, strength }) {
    const s = steers[name]; if (!s) return;
    s.strength = strength; s.coef = strength * s.ref * STEER_SCALE;
  },

  clearSteer({ name }) { delete steers[name]; },

  setLocks({ positions, gain }) { locks = new Set(positions); lockGain = gain; },
};

self.onmessage = async (e) => {
  const msg = e.data;
  try { await handlers[msg.type](msg); }
  catch (err) { console.error(err); post('error', { message: String(err && err.message || err), during: msg.type }); }
};
