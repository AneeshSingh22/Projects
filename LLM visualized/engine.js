// LLM engine: loads a GPT-Neo checkpoint (PyTorch .bin) and runs it in plain JavaScript,
// exposing the internals (attention weights, next-token probabilities, residual stream)
// so the page can visualise and steer them. Works in a Web Worker and in Node (for tests).

// ---------------- PyTorch checkpoint (.bin = zip + pickle) ----------------

function readZip(u8) {
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  let eocd = -1;
  for (let i = u8.length - 22; i >= Math.max(0, u8.length - 70000); i--) {
    if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error('Not a zip file (is this a PyTorch checkpoint?)');
  let count = dv.getUint16(eocd + 10, true);
  let cdOff = dv.getUint32(eocd + 16, true);
  // ZIP64 end-of-central-directory locator
  if (cdOff === 0xffffffff || count === 0xffff) {
    const loc = eocd - 20;
    if (dv.getUint32(loc, true) === 0x07064b50) {
      const z64 = Number(dv.getBigUint64(loc + 8, true));
      count = Number(dv.getBigUint64(z64 + 32, true));
      cdOff = Number(dv.getBigUint64(z64 + 48, true));
    }
  }
  const files = {};
  const dec = new TextDecoder();
  let p = cdOff;
  for (let n = 0; n < count; n++) {
    if (dv.getUint32(p, true) !== 0x02014b50) throw new Error('Bad zip central directory');
    const method = dv.getUint16(p + 10, true);
    let size = dv.getUint32(p + 24, true);
    const nameLen = dv.getUint16(p + 28, true), extraLen = dv.getUint16(p + 30, true), commLen = dv.getUint16(p + 32, true);
    let localOff = dv.getUint32(p + 42, true);
    const name = dec.decode(u8.subarray(p + 46, p + 46 + nameLen));
    // ZIP64 extra field for large sizes / offsets
    let e = p + 46 + nameLen;
    const eEnd = e + extraLen;
    while (e + 4 <= eEnd) {
      const id = dv.getUint16(e, true), len = dv.getUint16(e + 2, true);
      if (id === 0x0001) {
        let q = e + 4;
        if (dv.getUint32(p + 24, true) === 0xffffffff) { size = Number(dv.getBigUint64(q, true)); q += 8; }
        if (dv.getUint32(p + 20, true) === 0xffffffff) q += 8;
        if (dv.getUint32(p + 42, true) === 0xffffffff) { localOff = Number(dv.getBigUint64(q, true)); }
      }
      e += 4 + len;
    }
    if (method !== 0) throw new Error('Compressed zip entries are not supported: ' + name);
    const lNameLen = dv.getUint16(localOff + 26, true), lExtraLen = dv.getUint16(localOff + 28, true);
    const start = localOff + 30 + lNameLen + lExtraLen;
    files[name] = { start, size };
    p += 46 + nameLen + extraLen + commLen;
  }
  return files;
}

// Minimal pickle VM: just enough for torch.save(state_dict)
function unpickle(u8, persistentLoad) {
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  const dec = new TextDecoder();
  let i = 0;
  const stack = [], memo = new Map(), marks = [];
  const MARK = Symbol('mark');
  const popMark = () => { const m = marks.pop(); const items = stack.splice(m); return items; };
  const str = (len) => { const s = dec.decode(u8.subarray(i, i + len)); i += len; return s; };
  const line = () => { let j = i; while (u8[j] !== 10) j++; const s = dec.decode(u8.subarray(i, j)); i = j + 1; return s; };
  const reduce = (fn, args) => {
    const name = fn && fn.__global;
    if (name === 'collections.OrderedDict') return {};
    if (name === 'torch._utils._rebuild_tensor_v2' || name === 'torch._utils._rebuild_tensor') {
      const [storage, offset, size, stride] = args;
      return { __tensor: true, storage, offset, size, stride };
    }
    if (name === 'torch._utils._rebuild_parameter') return args[0];
    return { __reduce: name, args };
  };
  for (;;) {
    const op = u8[i++];
    switch (op) {
      case 0x80: i++; break;                                   // PROTO
      case 0x95: i += 8; break;                                // FRAME
      case 0x7d: stack.push({}); break;                        // EMPTY_DICT }
      case 0x5d: stack.push([]); break;                        // EMPTY_LIST ]
      case 0x29: stack.push([]); break;                        // EMPTY_TUPLE )
      case 0x28: marks.push(stack.length); break;              // MARK (
      case 0x71: memo.set(u8[i++], stack[stack.length - 1]); break;              // BINPUT q
      case 0x72: memo.set(dv.getUint32(i, true), stack[stack.length - 1]); i += 4; break; // LONG_BINPUT r
      case 0x94: memo.set(memo.size, stack[stack.length - 1]); break;            // MEMOIZE
      case 0x68: stack.push(memo.get(u8[i++])); break;         // BINGET h
      case 0x6a: stack.push(memo.get(dv.getUint32(i, true))); i += 4; break;     // LONG_BINGET j
      case 0x58: { const n = dv.getUint32(i, true); i += 4; stack.push(str(n)); break; } // BINUNICODE X
      case 0x8c: { const n = u8[i++]; stack.push(str(n)); break; }               // SHORT_BINUNICODE
      case 0x42: { const n = dv.getUint32(i, true); i += 4; stack.push(u8.subarray(i, i + n)); i += n; break; } // BINBYTES
      case 0x43: { const n = u8[i++]; stack.push(u8.subarray(i, i + n)); i += n; break; } // SHORT_BINBYTES
      case 0x63: { const mod = line(), name = line(); stack.push({ __global: mod + '.' + name }); break; } // GLOBAL c
      case 0x93: { const name = stack.pop(), mod = stack.pop(); stack.push({ __global: mod + '.' + name }); break; } // STACK_GLOBAL
      case 0x4a: stack.push(dv.getInt32(i, true)); i += 4; break;   // BININT J
      case 0x4b: stack.push(u8[i++]); break;                        // BININT1 K
      case 0x4d: stack.push(dv.getUint16(i, true)); i += 2; break;  // BININT2 M
      case 0x8a: { const n = u8[i++]; let v = 0; for (let k = 0; k < n; k++) v += u8[i + k] * 2 ** (8 * k); if (n && u8[i + n - 1] & 0x80) v -= 2 ** (8 * n); i += n; stack.push(v); break; } // LONG1
      case 0x47: stack.push(dv.getFloat64(i, false)); i += 8; break; // BINFLOAT G
      case 0x88: stack.push(true); break;  case 0x89: stack.push(false); break; case 0x4e: stack.push(null); break;
      case 0x74: stack.push(popMark()); break;                                     // TUPLE t
      case 0x85: stack.push([stack.pop()]); break;                                 // TUPLE1
      case 0x86: { const b = stack.pop(), a = stack.pop(); stack.push([a, b]); break; } // TUPLE2
      case 0x87: { const c = stack.pop(), b = stack.pop(), a = stack.pop(); stack.push([a, b, c]); break; } // TUPLE3
      case 0x61: { const v = stack.pop(); stack[stack.length - 1].push(v); break; } // APPEND a
      case 0x65: { const items = popMark(); stack[stack.length - 1].push(...items); break; } // APPENDS e
      case 0x73: { const v = stack.pop(), k = stack.pop(); stack[stack.length - 1][k] = v; break; } // SETITEM s
      case 0x75: { const items = popMark(); const d = stack[stack.length - 1]; for (let k = 0; k < items.length; k += 2) d[items[k]] = items[k + 1]; break; } // SETITEMS u
      case 0x52: { const args = stack.pop(), fn = stack.pop(); stack.push(reduce(fn, args)); break; } // REDUCE R
      case 0x81: { const args = stack.pop(), cls = stack.pop(); stack.push(reduce(cls, args)); break; } // NEWOBJ
      case 0x62: stack.pop(); break;                                               // BUILD b (state ignored)
      case 0x51: { const pid = stack.pop(); stack.push(persistentLoad(pid)); break; } // BINPERSID Q
      case 0x2e: return stack.pop();                                               // STOP .
      default: throw new Error('Unsupported pickle opcode 0x' + op.toString(16) + ' at ' + (i - 1));
    }
  }
}

const DTYPES = {
  FloatStorage: [Float32Array, 4], HalfStorage: ['f16', 2], BFloat16Storage: ['bf16', 2],
  BoolStorage: [Uint8Array, 1], LongStorage: [null, 8], IntStorage: [Int32Array, 4], ByteStorage: [Uint8Array, 1],
};

function halfToFloat(h) {
  const s = (h & 0x8000) ? -1 : 1, e = (h >> 10) & 0x1f, f = h & 0x3ff;
  if (e === 0) return s * 2 ** -14 * (f / 1024);
  if (e === 31) return f ? NaN : s * Infinity;
  return s * 2 ** (e - 15) * (1 + f / 1024);
}

// Returns { name: { data: Float32Array, shape: [...] } } for every float tensor
export function loadTorchCheckpoint(u8) {
  const files = readZip(u8);
  const pklName = Object.keys(files).find(n => n.endsWith('data.pkl'));
  if (!pklName) throw new Error('data.pkl not found in checkpoint');
  const prefix = pklName.slice(0, -'data.pkl'.length);
  const pkl = files[pklName];
  const storages = {};
  const state = unpickle(u8.subarray(pkl.start, pkl.start + pkl.size), pid => {
    // ('storage', StorageClass, key, location, numel)
    const cls = (pid[1].__global || '').split('.').pop();
    const key = String(pid[2]);
    return storages[key] || (storages[key] = { cls, key });
  });
  const out = {};
  for (const [name, t] of Object.entries(state)) {
    if (!t || !t.__tensor) continue;
    const dt = DTYPES[t.storage.cls];
    if (!dt || (dt[0] !== Float32Array && dt[0] !== 'f16' && dt[0] !== 'bf16')) continue; // skip masks / ints
    const f = files[prefix + 'data/' + t.storage.key];
    const numel = t.size.reduce((a, b) => a * b, 1);
    const byteStart = f.start + t.offset * dt[1];
    let data;
    if (dt[0] === Float32Array) {
      const abs = u8.byteOffset + byteStart;
      data = abs % 4 === 0 ? new Float32Array(u8.buffer, abs, numel)
                           : new Float32Array(u8.slice(byteStart, byteStart + numel * 4).buffer);
    } else {
      data = new Float32Array(numel);
      const dv = new DataView(u8.buffer, u8.byteOffset + byteStart, numel * 2);
      for (let k = 0; k < numel; k++) {
        const h = dv.getUint16(k * 2, true);
        data[k] = dt[0] === 'f16' ? halfToFloat(h) : new Float32Array(new Uint32Array([h << 16]).buffer)[0];
      }
    }
    // Make sure the layout is contiguous row-major
    const contiguous = t.stride.every((s, d) => s === t.size.slice(d + 1).reduce((a, b) => a * b, 1)) || numel <= 1;
    if (!contiguous) throw new Error('Non-contiguous tensor ' + name);
    out[name] = { data, shape: t.size };
  }
  return out;
}

// ---------------- GPT-Neo model ----------------

function matvec(W, x, out, rows, cols, bias) {
  for (let r = 0; r < rows; r++) {
    let s0 = 0, s1 = 0, s2 = 0, s3 = 0;
    const o = r * cols;
    let c = 0;
    for (; c + 3 < cols; c += 4) {
      s0 += W[o + c] * x[c]; s1 += W[o + c + 1] * x[c + 1];
      s2 += W[o + c + 2] * x[c + 2]; s3 += W[o + c + 3] * x[c + 3];
    }
    for (; c < cols; c++) s0 += W[o + c] * x[c];
    out[r] = s0 + s1 + s2 + s3 + (bias ? bias[r] : 0);
  }
}

function layerNorm(x, g, b, out, eps) {
  const n = x.length;
  let mean = 0; for (let i = 0; i < n; i++) mean += x[i]; mean /= n;
  let v = 0; for (let i = 0; i < n; i++) { const d = x[i] - mean; v += d * d; } v /= n;
  const inv = 1 / Math.sqrt(v + eps);
  for (let i = 0; i < n; i++) out[i] = (x[i] - mean) * inv * g[i] + b[i];
}

const GELU_C = Math.sqrt(2 / Math.PI);
const gelu = x => 0.5 * x * (1 + Math.tanh(GELU_C * (x + 0.044715 * x * x * x)));

export class GPTNeo {
  constructor(config, tensors) {
    this.cfg = config;
    const d = this.d = config.hidden_size;
    this.nH = config.num_heads; this.hd = d / this.nH;
    this.nL = config.num_layers; this.V = config.vocab_size;
    this.ff = config.intermediate_size || 4 * d;
    this.eps = config.layer_norm_epsilon || 1e-5;
    this.window = config.window_size || 256;
    this.maxPos = config.max_position_embeddings || 2048;
    this.layerTypes = config.attention_layers ||
      config.attention_types.flatMap(([types, n]) => Array.from({ length: n }, () => types).flat());
    const T = name => {
      const t = tensors[name] || tensors['transformer.' + name];
      if (!t) throw new Error('Missing weight: ' + name);
      return t.data;
    };
    this.wte = T('wte.weight'); this.wpe = T('wpe.weight');
    this.layers = [];
    for (let l = 0; l < this.nL; l++) {
      const p = `h.${l}.`;
      this.layers.push({
        ln1g: T(p + 'ln_1.weight'), ln1b: T(p + 'ln_1.bias'),
        q: T(p + 'attn.attention.q_proj.weight'), k: T(p + 'attn.attention.k_proj.weight'),
        v: T(p + 'attn.attention.v_proj.weight'),
        o: T(p + 'attn.attention.out_proj.weight'), ob: T(p + 'attn.attention.out_proj.bias'),
        ln2g: T(p + 'ln_2.weight'), ln2b: T(p + 'ln_2.bias'),
        fc: T(p + 'mlp.c_fc.weight'), fcb: T(p + 'mlp.c_fc.bias'),
        pr: T(p + 'mlp.c_proj.weight'), prb: T(p + 'mlp.c_proj.bias'),
        local: this.layerTypes[l] === 'local',
      });
    }
    this.lnfg = T('ln_f.weight'); this.lnfb = T('ln_f.bias');
    // scratch buffers
    this.x = new Float32Array(d); this.h = new Float32Array(d);
    this.qv = new Float32Array(d); this.kv = new Float32Array(d); this.vv = new Float32Array(d);
    this.att = new Float32Array(d); this.tmp = new Float32Array(d);
    this.ffb = new Float32Array(this.ff);
    this.logits = new Float32Array(this.V);
  }

  newCache(maxLen = 1024) {
    maxLen = Math.min(maxLen, this.maxPos);
    return {
      maxLen, len: 0,
      k: Array.from({ length: this.nL }, () => new Float32Array(maxLen * this.d)),
      v: Array.from({ length: this.nL }, () => new Float32Array(maxLen * this.d)),
    };
  }

  // Run one token through the network at position cache.len.
  // opts: { steers: [{layer, vec, coef}], locks: Set<pos>, lockGain, wantAttn, wantLogits, captureLayer }
  // Returns { attn: [layer][pos] head-averaged weights (if wantAttn), resid: Float32Array (if captureLayer) }
  forward(token, cache, opts = {}) {
    const { d, nH, hd } = this;
    const pos = cache.len;
    if (pos >= cache.maxLen) throw new Error('Context full');
    const x = this.x;
    for (let i = 0; i < d; i++) x[i] = this.wte[token * d + i] + this.wpe[pos * d + i];
    const res = {};
    if (opts.wantAttn) res.attn = [];
    const scores = new Float32Array(pos + 1);
    for (let l = 0; l < this.nL; l++) {
      const L = this.layers[l];
      if (opts.captureLayer === l) res.resid = Float32Array.from(x);
      if (opts.steers) for (const st of opts.steers) {     // "vector steering": push the residual stream along a direction
        if (st.layer !== l || !st.coef || !st.vec) continue;
        for (let i = 0; i < d; i++) x[i] += st.coef * st.vec[i];
      }
      layerNorm(x, L.ln1g, L.ln1b, this.h, this.eps);
      matvec(L.q, this.h, this.qv, d, d);
      matvec(L.k, this.h, this.kv, d, d);
      matvec(L.v, this.h, this.vv, d, d);
      const K = cache.k[l], Vc = cache.v[l];
      K.set(this.kv, pos * d); Vc.set(this.vv, pos * d);
      const start = L.local ? Math.max(0, pos - this.window + 1) : 0;
      const layerAttn = opts.wantAttn ? new Float32Array(pos + 1) : null;
      this.att.fill(0);
      for (let hh = 0; hh < nH; hh++) {
        const ho = hh * hd;
        let max = -Infinity;
        for (let j = start; j <= pos; j++) {
          let s = 0; const ko = j * d + ho;
          for (let t = 0; t < hd; t++) s += this.qv[ho + t] * K[ko + t];   // GPT-Neo: no 1/sqrt(d) scaling
          scores[j] = s; if (s > max) max = s;
        }
        let sum = 0;
        for (let j = start; j <= pos; j++) { const e = Math.exp(scores[j] - max); scores[j] = e; sum += e; }
        for (let j = start; j <= pos; j++) scores[j] /= sum;
        if (opts.locks && opts.locks.size) {                // "attention lock": boost chosen positions
          let s2 = 0;
          for (let j = start; j <= pos; j++) { if (opts.locks.has(j)) scores[j] *= opts.lockGain || 4; s2 += scores[j]; }
          for (let j = start; j <= pos; j++) scores[j] /= s2;
        }
        for (let j = start; j <= pos; j++) {
          const w = scores[j]; if (layerAttn) layerAttn[j] += w / nH;
          const vo = j * d + ho;
          for (let t = 0; t < hd; t++) this.att[ho + t] += w * Vc[vo + t];
        }
      }
      if (layerAttn) res.attn.push(layerAttn);
      matvec(L.o, this.att, this.tmp, d, d, L.ob);
      for (let i = 0; i < d; i++) x[i] += this.tmp[i];
      layerNorm(x, L.ln2g, L.ln2b, this.h, this.eps);
      matvec(L.fc, this.h, this.ffb, this.ff, d, L.fcb);
      for (let i = 0; i < this.ff; i++) this.ffb[i] = gelu(this.ffb[i]);
      matvec(L.pr, this.ffb, this.tmp, d, this.ff, L.prb);
      for (let i = 0; i < d; i++) x[i] += this.tmp[i];
    }
    if (opts.captureLayer === this.nL) res.resid = Float32Array.from(x);
    cache.len = pos + 1;
    if (opts.wantLogits !== false) {
      layerNorm(x, this.lnfg, this.lnfb, this.h, this.eps);
      matvec(this.wte, this.h, this.logits, this.V, d);   // output head is tied to the token embeddings
      res.logits = this.logits;
    }
    return res;
  }

  // Mean residual-stream vector at the input of `layer` for a token sequence
  meanResidual(tokens, layer) {
    const cache = this.newCache(tokens.length + 1);
    const acc = new Float32Array(this.d);
    for (const t of tokens) {
      const r = this.forward(t, cache, { captureLayer: layer, wantLogits: false });
      for (let i = 0; i < this.d; i++) acc[i] += r.resid[i] / tokens.length;
    }
    return acc;
  }
}

// Softmax with temperature + top-k list
export function topK(logits, k, temperature = 1) {
  const n = logits.length, T = Math.max(temperature, 1e-4);
  let max = -Infinity; for (let i = 0; i < n; i++) if (logits[i] > max) max = logits[i];
  const p = new Float32Array(n); let sum = 0;
  for (let i = 0; i < n; i++) { const e = Math.exp((logits[i] - max) / T); p[i] = e; sum += e; }
  const top = [];
  for (let i = 0; i < n; i++) {
    const v = p[i] / sum; p[i] = v;
    if (top.length < k) { top.push([i, v]); top.sort((a, b) => b[1] - a[1]); }
    else if (v > top[k - 1][1]) { top[k - 1] = [i, v]; top.sort((a, b) => b[1] - a[1]); }
  }
  return { probs: p, top };
}

export function sample(probs, topKCount = 40) {
  const idx = [];
  for (let i = 0; i < probs.length; i++) {
    if (idx.length < topKCount) { idx.push(i); if (idx.length === topKCount) idx.sort((a, b) => probs[b] - probs[a]); }
    else if (probs[i] > probs[idx[topKCount - 1]]) {
      idx[topKCount - 1] = i;
      for (let j = topKCount - 1; j > 0 && probs[idx[j]] > probs[idx[j - 1]]; j--) [idx[j], idx[j - 1]] = [idx[j - 1], idx[j]];
    }
  }
  let s = 0; for (const i of idx) s += probs[i];
  let r = Math.random() * s;
  for (const i of idx) { r -= probs[i]; if (r <= 0) return i; }
  return idx[0];
}
