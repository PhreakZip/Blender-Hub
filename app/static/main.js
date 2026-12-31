import { Renderer, bounds, subject, srgb } from './gl.js';
import { Camera, TOP } from './camera.js';
import { t, num, dur, age, ago, clock, day, moment, monthOf, getLang, setLang } from './i18n.js';

const $ = s => document.querySelector(s);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k !== null && k !== undefined && k !== false)); return e; };
const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };

// ---- connection (the token arrives in the address and leaves it at once)
if (location.hash.length > 1) { sessionStorage.setItem('key', location.hash.slice(1)); history.replaceState(null, '', location.pathname); }
const auth = { Authorization: 'Bearer ' + (sessionStorage.getItem('key') || '') };
const api = async (path, body, signal) => {
  const r = await fetch('/api/' + path, body === undefined ? { headers: auth, signal } : { method: 'POST', headers: auth, body: JSON.stringify(body), signal });
  if (!r.ok) throw new Error(path + ' ' + r.status);
  return r;
};

// ---- state
const S = { rev: 0, jobs: [], recent: [], total: 0, view: 'bench', model: null, skew: 0, open: null, mode: 0, unlit: false, through: false, follow: false, grid: true, hidden: new Set(), only: null, sel: null, find: '', seenFocus: {} };
const models = new Map(); // job id -> {mseq, nodes, mats, key, tris, partial, diff}
const cards = new Map();
const now = () => Date.now() / 1000 + S.skew;
const recs = new Map(); // model id -> what the history says of it (a card or, for the model page, all of it)
const jobOf = id => S.jobs.find(j => j.id === id) || recs.get(id);
const saved = j => !!j && /^m_/.test(j.id);
// Blender's own grey. 3 = the grey world of the hub's sheets (0.25, 0.26, 0.28); 4 stays black: a weak glow is judged on black
const GREY = srgb('#3f3f3f'), BG = { 0: GREY, 1: GREY, 2: GREY, 3: [.537, .547, .566], 4: srgb('#050507') };
const FLOOR = { 0: [1, 1, 1, .155], 1: [1, 1, 1, .155], 2: [1, 1, 1, .155], 3: [0, 0, 0, .2], 4: [1, 1, 1, .1] };

let R;
try { R = new Renderer($('#gl'), async id => (await api('blob/' + id)).arrayBuffer(), () => { thumbs(); redraw(); }); }
catch (e) { document.body.append(el('p', { className: 'empty', textContent: 'WebGL 2: ' + e.message })); throw e; }

// ---- words for a job
function title(j) {
  const known = saved(j) ? j.title : j.model?.title; if (known) return known;
  if (!j.labels) return j.agents[0] || t('noname');
  const a = j.agents[0], src = (a && a.task) || (j.labels[0] && j.labels[0].label) || j.label || j.file || (a && a.name) || j.worker;
  const head = src.split(/:\s| — | - /)[0].trim();
  return head.length >= 3 && head.length <= 38 ? head : src.length <= 60 ? src : src.slice(0, 58) + '…';
}
function state(j) {
  if (saved(j)) return j.end === 'expired' ? ['closed', t('s_expired')] : j.end || j.old ? ['done', t('s_released')] : ['closed', t('s_closed')];
  if (j.state === 'closed') return ['closed', t('s_closed')];
  if (j.busy && j.overdue) return ['stuck', t('s_stuck')];
  if (j.rendering || j.busy === 'turntable' || j.busy === 'render_commit') return ['busy', t('s_photo')];
  if (j.busy === 'rig_test') return ['busy', [t('s_motion'), (j.progress || '').split(': ').slice(1).join(': ').replace(/ \u00b7 (\d+)$/, (_, n) => ' \u00b7 ' + t('pose', { n }))].filter(Boolean).join(' · ')];
  if (j.busy) return ['busy', t('s_busy') + ' ' + dur(now() - j.busy_since)];
  if (!j.labels.length) return j.ended ? (j.ended.why === 'released' ? ['done', t('s_released')] : ['closed', t('s_expired')]) : ['closed', t('s_free')];
  const quiet = now() - j.last_at;
  return quiet > 300 ? ['closed', t('s_quiet', { n: age(quiet) })] : ['think', t('s_think')];
}
const running = j => j.state === 'on' && (j.labels.length > 0 || j.busy);
const empty = j => !running(j) && !j.mseq && !j.history.length && !j.agents.length;
const step = j => { const a = j.agents[0]; return a && a.step ? a.step : ''; };
const tris = j => models.get(j.id)?.tris ?? j.live?.tris ?? j.tris;
const many = (n, k) => `${num(n)} ${t(n === 1 ? k + '1' : k)}`;
// how long agents worked on the model in all, running while one does; it never goes back, not even when Blender crashes
const best = new Map();
function spent(j) {
  const w = j.model?.work; if (!w) return saved(j) ? j.s : null;
  const s = Math.max(w.s + Math.max(0, Math.min(now(), w.until) - w.at), best.get(j.model.id) || 0); best.set(j.model.id, s); return s;
}
const took = j => { const s = spent(j); return s == null ? j.old && saved(j) ? t('notime') : null : j.since ? t('sinceT', { t: dur(s), d: day(j.since) }) : saved(j) ? dur(s) : clock(s); };
const reviews = j => { const n = saved(j) ? j.n : j.model?.n; return n == null ? null : n === 1 ? t('rev1') : n ? t('revs', { n: num(n) }) : t('rev0'); };
const facts = (j, all) => [tris(j) != null && many(tris(j), 'tris'), j.objects && many(models.get(j.id)?.count ?? j.objects, 'objs'), all && j.ram && `${num(j.ram)} MB`,
  !all && took(j), !all && reviews(j)].filter(Boolean);

// ---- bench
function bench() {
  const root = $('#bench'), list = [...S.jobs.filter(j => running(j) && !empty(j)), ...S.recent], groups = [['running', list.filter(j => !saved(j))], ['recent', S.recent]];
  if (!list.length) { cards.clear(); onbench.disconnect(); root.replaceChildren(el('div', { className: 'empty' }, el('b', { textContent: t('empty') }), el('p', { textContent: t('emptyHint') }))); return; }
  const want = [];
  for (const [name, js] of groups) {
    if (!js.length) continue;
    let h = root.querySelector(`h2[data-g=${name}]`), g = root.querySelector(`.grid[data-g=${name}]`) || el('div', { className: 'grid' });
    if (!h) { h = el('h2', {}, el('span')); if (name === 'recent') h.append(el('button', { className: 'ghost', onclick: () => api('seen', { all: true }).catch(() => {}) })); }
    h.dataset.g = g.dataset.g = name; put(h.firstChild, `${t(name)} (${js.length})`);
    if (name === 'recent') { put(h.lastChild, t('seeall')); h.lastChild.hidden = !js.some(c => c.new); }
    const nodes = js.map(j => saved(j) ? keepsake(j, cards) : card(j)); if (nodes.length !== g.children.length || nodes.some((n, i) => g.children[i] !== n)) g.replaceChildren(...nodes);
    want.push(h, g);
  }
  if (want.length !== root.children.length || want.some((n, i) => root.children[i] !== n)) root.replaceChildren(...want);
  for (const [id, c] of cards) if (!list.some(j => j.id === id)) { onbench.unobserve(c.root); cards.delete(id); }
}

function card(j) {
  let c = cards.get(j.id);
  if (!c) {
    const cv = el('canvas', { width: 480, height: 360 }), none = el('div', { className: 'none' }), st = el('div'), b = el('b'), p = el('p'), s = el('p', { className: 'step' }), f = el('div', { className: 'facts' }), r = el('div', { className: 'ruler' }), q = el('div', { className: 'partial', hidden: true });
    const root = el('div', { className: 'card', tabIndex: 0 }, el('div', { className: 'shot' }, cv, none, st, q), el('div', { className: 'info' }, b, p, s, f, r));
    root.setAttribute('role', 'button');
    root.onclick = () => open(j.id); root.onkeydown = e => { if (e.target === root && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); open(j.id); } };
    c = { root, cv, none, st, b, p, s, f, r, q, drawn: null }; cards.set(j.id, c); thumbs();
  }
  const [cls, txt] = state(j), a = j.agents[0], m = models.get(j.id);
  if (c.st.className !== 'state ' + cls) c.st.className = 'state ' + cls;
  put(c.st, txt); put(c.b, title(j)); c.b.title = (a && a.task) || '';
  put(c.p, [a && t('by', { a: a.name }), j.agents.length > 1 && t('agents', { n: j.agents.length }), j.gui && t('window')].filter(Boolean).join('  ·  ') || j.worker);
  put(c.s, j.live_error ? t('liveError') : step(j) || (j.history.length ? what(j.history[j.history.length - 1]) : '\u00a0')); c.s.title = step(j);
  const fs = facts(j); if (c.f.childElementCount !== fs.length) c.f.replaceChildren(...fs.map(() => el('span'))); fs.forEach((x, i) => put(c.f.children[i], x));
  const hk = j.history.length + '/' + (j.history.at(-1)?.at ?? 0);
  if (c.hk !== hk) { c.hk = hk; c.r.replaceChildren(...j.history.slice(-44).map(e => { const n = (e.added || 0) + (e.changed || 0) + (e.removed || 0), i = el('i', { className: !e.ok ? 'bad' : e.cmd === 'turntable' || e.cmd === 'screenshot' ? 'pic' : '', title: what(e) + (e.note ? ': ' + e.note : '') }); i.style.height = Math.min(20, 3 + 4 * Math.log2(1 + n)) + 'px'; return i; })); }
  const geo = !!m && m.nodes.some(n => n.g);
  c.q.hidden = !(geo && m.partial); if (!c.q.hidden) { put(c.q, t('partialCard')); c.q.title = t('partial', { x: (m.omitted || []).join(', ') }); }
  c.none.hidden = geo && !!c.shown; if (!c.none.hidden) put(c.none, j.old ? t('old') : m ? t(!m.nodes.length ? 'nothing' : geo ? 'loading' : 'tooBig') : j.mseq || j.state === 'on' ? t('loading') : t('nopreview'));
  return c.root;
}

// a model that nobody works on now: under "Recent" and in the history
function keepsake(j, into) {
  let c = into.get(j.id);
  if (!c) {
    const cv = el('canvas', { width: 480, height: 360 }), none = el('div', { className: 'none' }), pic = el('img', { alt: '', hidden: true }), st = el('div'), neu = el('div', { className: 'neu' }), x = el('button', { className: 'forget' }), b = el('b'), p = el('p'), s = el('p', { className: 'step' }), f = el('div', { className: 'facts' });
    x.onclick = e => { e.stopPropagation(); api('forget', { id: j.id }).catch(() => {}); };
    const root = el('div', { className: 'card', tabIndex: 0 }, el('div', { className: 'shot' }, cv, none, pic, st, neu, x), el('div', { className: 'info' }, b, p, s, f));
    root.setAttribute('role', 'button'); root.dataset.m = j.id;
    root.onclick = () => open(recs.get(j.id)?.job || j.id); root.onkeydown = e => { if (e.target === root && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); root.click(); } };
    c = { root, cv, none, pic, st, neu, x, b, p, s, f, drawn: null, near: false }; into.set(j.id, c); (into === cards ? onbench : nearby).observe(root); thumbs();
  }
  const list = into === cards, m = models.get(j.id), live = j.job && S.jobs.find(x => x.id === j.job), [cls, txt] = j.job ? ['busy', t('livenow')] : state(j);
  c.st.hidden = !list && !j.job; if (c.st.className !== 'state ' + cls) c.st.className = 'state ' + cls; put(c.st, txt);
  c.neu.hidden = !j.new || !!j.job; put(c.neu, t('new')); c.x.hidden = !list; put(c.x, t('forget'));
  put(c.b, title(j)); c.b.title = title(j);
  put(c.p, j.agents.length ? t('by', { a: j.agents.join(', ') + (j.more ? ` +${j.more}` : '') }) : '\u00a0');
  put(c.s, list ? ago(j.last, now()) : moment(j.last)); c.s.title = moment(j.last);
  const fs = facts(live ? { tris: j.tris, ...live } : j); if (c.f.childElementCount !== fs.length) c.f.replaceChildren(...fs.map(() => el('span'))); fs.forEach((x, i) => put(c.f.children[i], x));
  const geo = j.mseq && !spoiled(j.id) && !(m && !m.nodes.some(n => n.g));
  if (!geo && j.photo && !c.asked) { c.asked = true; api('sheet/' + j.id).then(r => r.blob()).then(b => { c.pic.src = URL.createObjectURL(b); c.pic.onload = () => URL.revokeObjectURL(c.pic.src); c.pic.hidden = false; }).catch(() => {}); }
  c.none.hidden = geo ? !!c.shown : false; if (!c.none.hidden) put(c.none, t(geo ? 'loading' : 'no3d'));
  return c.root;
}

// ---- every model ever made
const hcards = new Map(), H = { q: '', items: [], total: 0, more: false, gen: 0, busy: false, at: 0, rev: -1 };
const observer = (map, root) => new IntersectionObserver(es => { // only what is on screen, or almost, holds a 3D model
  for (const e of es) { const c = map.get(e.target.dataset.m); if (c?.root !== e.target) continue; c.near = e.isIntersecting; if (!c.near && c.drawn && !root.hidden) { c.cv.width = c.cv.width; c.drawn = c.shown = null; c.none.hidden = false; } }
  sync(); thumbs(); tidy();
}, { root, rootMargin: '500px' });
const onbench = observer(cards, $('#bench')), nearby = observer(hcards, $('#history'));
async function fetchHistory(more) {
  if (more && (H.busy || !H.more)) return;
  const my = more ? H.gen : ++H.gen, last = more && H.items.at(-1); H.busy = true;
  try {
    const r = await (await api('history', { q: H.q, before: last ? [last.last, last.id] : null, limit: 48 })).json(); if (my !== H.gen) return;
    for (const x of r.items) recs.set(x.id, x);
    const got = new Set(r.items.map(x => x.id)), end = r.items.at(-1);
    // a refresh brings the newest ones again; what was scrolled to further down stays
    const rest = more ? H.items.filter(x => !got.has(x.id)) : H.keep && r.more && end ? H.items.filter(x => !got.has(x.id) && (x.last < end.last || x.last === end.last && x.id > end.id)) : [];
    H.items = more ? [...rest, ...r.items] : [...r.items, ...rest]; H.total = r.total; H.all = r.all; if (more || !rest.length) H.more = r.more; H.keep = true; H.at = Date.now(); H.rev = S.rev; H.failed = false;
  } catch { if (my === H.gen) H.failed = true; } finally { if (my === H.gen) { H.busy = false; past(); } }
}
function past() {
  if (S.view !== 'history' || S.open) return;
  put($('#hcount'), H.q ? t('found', { n: num(H.total) }) : many(H.all ?? S.total, 'mods')); $('#hfind').placeholder = t('hsearch');
  const root = $('#hlist');
  if (!H.items.length) { if (H.at) root.replaceChildren(el('div', { className: 'empty' }, el('b', { textContent: H.q ? t('nohit', { q: H.q }) : t('nohistory') }), ...(H.q ? [] : [el('p', { textContent: t('nohistoryHint') })]))); return; }
  const d0 = new Date(now() * 1000).setHours(0, 0, 0, 0) / 1000, y0 = new Date((d0 - 43200) * 1000).setHours(0, 0, 0, 0) / 1000, groups = new Map();
  for (const x of H.items) { const k = x.last >= d0 ? t('today') : x.last >= y0 ? t('yesterday') : monthOf(x.last); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(keepsake(recs.get(x.id) || x, hcards)); }
  const want = []; let i = 0;
  for (const [k, nodes] of groups) { const h = root.children[i]?.tagName === 'H2' ? root.children[i] : el('h2'), g = root.children[i + 1]?.className === 'grid' ? root.children[i + 1] : el('div', { className: 'grid' }); i += 2; put(h, k); if (nodes.length !== g.children.length || nodes.some((n, q) => g.children[q] !== n)) g.replaceChildren(...nodes); want.push(h, g); }
  if (want.length !== root.children.length || want.some((n, q) => root.children[q] !== n)) root.replaceChildren(...want);
  for (const [id, c] of hcards) if (!H.items.some(x => x.id === id)) { nearby.unobserve(c.root); hcards.delete(id); }
  if (H.more && $('#hend').getBoundingClientRect().top < innerHeight + 700) fetchHistory(true);
}
function go(view) {
  S.view = view; $('#bench').hidden = view !== 'bench'; $('#history').hidden = view !== 'history'; $('#model').hidden = true;
  for (const c of cards.values()) c.drawn = null; if (view === 'history') { H.keep = H.items.length > 0; fetchHistory(); }
  render(); sync(); poke(); thumbs();
}

// ---- the small previews: drawn with the same renderer, only when the model changed
let thumbTimer = 0, lastThumb = null;
function thumbs() { if (!S.open && !thumbTimer) thumbTimer = setTimeout(() => { thumbTimer = 0; drawThumbs(); }, 30); }
const portrait = (b, all) => { const ctr = [0, 1, 2].map(i => (b[0][i] + b[1][i]) / 2), rad = Math.max(Math.hypot(...b[1].map((v, i) => v - b[0][i])) / 2, 1e-3), fov = .6, f = Camera.fit(ctr, rad, fov, 4 / 3); const far = Math.hypot(...all[0].map((v, i) => (v + all[1][i]) / 2 - f.eye[i])) + Math.hypot(...all[1].map((v, i) => v - all[0][i])) / 2, big = far > f.d + rad * 1.3; return { eye: f.eye, dir: f.dir, fov, near: big ? rad * .02 : Math.max(f.d - rad * 1.3, rad * .02), far: big ? far : f.d + rad * 1.3 }; };
function drawThumbs() {
  if (S.open || document.hidden || R.gl.isContextLost()) return;
  const t0 = performance.now(), list = [...(S.view === 'history' ? hcards : cards)], next = list.findIndex(x => x[0] === lastThumb) + 1;
  for (const [id, c] of [...list.slice(next), ...list.slice(0, next)]) {  // after the last one drawn: a model that always changes does not keep the others waiting
    const m = models.get(id); if (!m || !m.nodes.length || c.drawn === m.key || c.near === false) continue;
    // once, when all of it is here, and not again for every piece that comes
    let wait = false; for (const n of m.nodes) if (n.g && !R.geometry(n.g) && R.geo.get(n.g) === null) wait = true;
    for (const k of c.waits || []) if (R.tex.get(k) === null) wait = true;
    if (wait || c.tried === m.key && c.want.size && ![...c.want].some(k => R.geo.get(k) || R.tex.get(k) || R.retry(k))) continue;  // what it lacks cannot be loaded: not again until it is tried again
    if (performance.now() - t0 > 20) { thumbs(); break; }  // the page stays quick: the others in a moment
    const b = subject(m.nodes, R.geo); if (!b) continue;
    const all = bounds(m.nodes, R.geo), ok = R.draw(m, portrait(b, all), { mode: 0, w: 480, h: 360, bg: BG[0], bounds: all });
    lastThumb = id; c.waits = R.waits; c.want = R.want; c.tried = m.key; if (R.waits.size) continue;
    c.cv.getContext('2d').drawImage(R.canvas, 0, 0); if (ok && !R.want.size) c.drawn = m.key;
    c.shown = c.none.hidden = true;
  }
  tidy();
}
// video memory: old versions of what changed are freed a moment after the new one is on screen
const wanted = id => id === S.open || S.jobs.some(j => j.id === id) || !!(S.view === 'history' ? hcards : cards).get(id)?.near;
let tidyTimer = 0;
function tidy() {
  if (tidyTimer) return;
  tidyTimer = setTimeout(() => {
    tidyTimer = 0; const keep = new Set(), walk = o => { for (const v of Object.values(o)) if (v && typeof v === 'object') { if (typeof v.tex === 'string') keep.add(v.tex); walk(v); } };
    if (S.rev) for (const id of models.keys()) if (!wanted(id)) models.delete(id);
    for (const m of models.values()) { for (const n of m.nodes) if (n.g) keep.add(n.g); walk(m.mats); }
    R.sweep(keep);
  }, 2000);
}

// ---- model screen
const cam = new Camera($('#gl'), () => redraw());
let frameAsked = false;
function redraw() { if (S.open && !frameAsked) { frameAsked = true; requestAnimationFrame(() => { frameAsked = false; drawModel(); }); } }
const size = () => { const c = R.canvas, d = Math.min(devicePixelRatio || 1, 1.5); return [Math.max(1, Math.round(c.clientWidth * d)), Math.max(1, Math.round(c.clientHeight * d)), d]; };
const visible = m => m.nodes.filter(n => !S.hidden.has(n.id) && !(S.only && !S.only.has(n.id)));

// is this box whole on the screen?
const whole = (b, slack = 1.02) => { const f = cam.dir, l = Math.hypot(f[0], f[1]) || 1e-6, r = [f[1] / l, -f[0] / l, 0], u = [r[1] * f[2], -r[0] * f[2], r[0] * f[1] - r[1] * f[0]], T = Math.tan(cam.fov / 2) * slack, A = cam.aspect();
  for (let i = 0; i < 8; i++) { const p = [0, 1, 2].map(k => b[i >> k & 1][k] - cam.eye[k]), d = v => p[0] * v[0] + p[1] * v[1] + p[2] * v[2], z = d(f); if (z <= 0 || Math.abs(d(r)) > z * T * A || Math.abs(d(u)) > z * T) return false; } return true; };
// is all of this box out of the middle of the screen?
const out = b => { const f = cam.dir, l = Math.hypot(f[0], f[1]) || 1e-6, r = [f[1] / l, -f[0] / l, 0], u = [r[1] * f[2], -r[0] * f[2], r[0] * f[1] - r[1] * f[0]], T = Math.tan(cam.fov / 2) * .8, A = cam.aspect(), n = [0, 0, 0, 0, 0];
  for (let i = 0; i < 8; i++) { const p = [0, 1, 2].map(k => b[i >> k & 1][k] - cam.eye[k]), d = v => p[0] * v[0] + p[1] * v[1] + p[2] * v[2], z = d(f), x = d(r), y = d(u); n[0] += z <= 0; n[1] += x > z * T * A; n[2] += -x > z * T * A; n[3] += y > z * T; n[4] += -y > z * T; } return n.includes(8); };
const here = () => [cam.eye, cam.yaw, cam.pitch].join();
const again = m => { cam.keep = cam.keep || cam.touched; cam.touched = false; m.framed = null; };
// The scene was replaced: the view the user turned stays, unless what is there now is of another size or somewhere else.
function refit(m) {
  if (!m.nodes.every(n => !n.g || R.geo.get(n.g))) return;
  const box = subject(m.nodes, R.geo); if (!box) return;
  if (m.was) {
    const len = b => Math.hypot(...b[1].map((v, i) => v - b[0][i])), k = len(box) / Math.max(len(m.was), 1e-6);
    const off = Math.hypot(...box[0].map((v, i) => (v + box[1][i] - m.was[0][i] - m.was[1][i]) / 2));
    if (m.fresh ? k > 1.25 || k < .8 || off > len(box) / 5 : k > 2 || k < .5 || off > len(box) / 2) again(m);
    if (m.fresh && m.framed) { if (performance.now() - (m.other || -1e9) < 8000) { if (cam.touched && !whole(box)) again(m); } else m.swap = here(); } if (m.fresh) m.other = 0; m.was = null; m.fresh = false;
  }
  if (m.all && String(m.box) !== String(box) && cam.touched && !m.posing && !whole(box, 1.25)) again(m);  // all of it was in view, and now it grew out of it
  m.box = box;
}

function drawModel() {
  const m = models.get(S.open); if (!m || document.hidden) return;
  const [w, h, dpr] = size(), b = bounds(visible(m), R.geo, n => n.disp === 'wire') || bounds(m.nodes, R.geo);
  refit(m);
  if (b && !m.framed && cam.touched && !cam.fly) again(m);  // there was nothing to look at yet: only the angle is the user's
  if (b) { cam.setScene(b); if (!cam.touched && !cam.fly && (m.framed !== m.key || !m.whole) && !(m.framed && m.posing)) { cam.frame(subject(m.nodes, R.geo) || b, false, !!cam.keep); m.framed = m.key; } }
  const t0 = performance.now(), D = m.diff, k = D && !m.posing ? Math.max(0, 1 - (t0 - D.at) / 2600) : 0;
  const tint = k > 0 && S.mode !== 4 ? id => D.add.has(id) ? [.16, .62, .31, .62 * k] : D.mod.has(id) ? [.89, .54, .08, .55 * k] : null : null, sel = S.sel, lit = id => id === sel && S.mode !== 4 ? [.95, .66, .16, .3] : tint ? tint(id) : null;
  m.whole = R.draw(m, cam.view(), { mode: S.mode, unlit: S.unlit, through: S.through, hidden: S.hidden, only: S.only, tint: lit, selected: sel, w, h, bg: BG[S.mode], bounds: b, grid: S.grid && { px: dpr, dist: cam.dist, line: FLOOR[S.mode], axis: S.mode === 4 ? .5 : .85 } }); compass();
  if (m.box && !cam.fly && !m.posing) { const at = [cam.eye, cam.yaw, cam.pitch].join(); if (whole(m.box)) { m.all = true; m.at = at; } else if (m.at !== at) m.all = false; }
  m.away = m.whole && visible(m).some(n => n.g) && visible(m).every(n => { const q = bounds([n], R.geo); return !q || out(q); });
  if (k > 0) redraw();
  if (m.whole) tidy();
  hint();
}

function open(id) {
  S.open = id; S.hidden = new Set(); S.only = null; S.sel = null; S.find = ''; $('#find').value = '';
  cam.touched = cam.keep = false; cam.fly = null; cam.keys.clear(); cam.enabled = true; const m = models.get(id); if (m) { m.framed = null; m.diff = null; }
  const j = jobOf(id); S.seenFocus[id] = j?.view?.seq || 0; S.model = saved(j) ? id : j?.model?.id || null; S.asked = 0;
  if (saved(j)) details(id);
  $('#bench').hidden = $('#history').hidden = true; $('#model').hidden = false; $('#back').hidden = false; partsKey = actKey = photoKey = null;
  modes(); render(); poke(); $('#gl').focus({ preventScroll: true }); redraw();
}
function close() { if (S.model) api('seen', { id: S.model }).catch(() => {}); S.open = S.model = null; cam.enabled = false; go(S.view); }

// everything about a model of the history, for its page; asked again whenever something changed
async function details(id) {
  try { const d = await (await api('saved/' + id)).json(); recs.set(id, d); if (S.open === id) { render(); sync(); } }
  catch { if (S.open === id && !recs.get(id)?.saved) close(); }
}
// the model on the page was finished, or somebody works on it again: the page stays and shows the other source
function follow() {
  if (!S.open || !S.rev) return;
  const j = S.jobs.find(x => x.id === S.open), swap = id => { const m = models.get(S.open); if (m) models.set(id, { ...m, mseq: -1 }); S.open = id; partsKey = actKey = photoKey = nowKey = null; render(); sync(); poke(); };
  if (j) {
    const id = j.model?.id || S.model, m = models.get(S.open);
    if (id !== S.model && m?.swap) { const was = m.swap; m.swap = false; if (was === here() && cam.touched && !whole(m.box)) { again(m); redraw(); } } else if (m && S.model && id !== S.model) m.other = performance.now();  // another model: a close-up of the last one says nothing about it
    S.model = id; return;
  }
  if (!S.model) return close();
  const live = S.jobs.find(x => running(x) && x.model?.id === S.model);
  if (live) return swap(live.id);
  if (S.open !== S.model) { const id = S.model; api('saved/' + id).then(r => r.json()).then(d => { recs.set(id, d); if (S.model === id && S.open !== id) swap(id); }).catch(() => { if (S.model === id && ++S.asked > 5) close(); else setTimeout(follow, 700); }); }
}

function modes() {
  $('#stage').classList.toggle('light', S.mode === 3); $('#stage').classList.toggle('mid', S.mode < 3); $('#stage').classList.toggle('gridded', S.grid); $('#stage').style.background = `rgb(${BG[S.mode].map(x => Math.round(x * 255))})`;
  const seg = (...b) => el('div', { className: 'seg' }, ...b);
  const btn = (txt, on, fn, title) => { const b = el('button', { textContent: txt, title: title || '', onclick: () => { fn(); modes(); redraw(); $('#gl').focus({ preventScroll: true }); } }); b.setAttribute('aria-pressed', on); return b; };
  $('#modes').replaceChildren(
    seg(...[0, 1, 2, 3, 4].map(i => btn(t('m' + i), S.mode === i, () => { S.mode = i; }, String(i + 1)))),
    ...(S.mode === 0 ? [seg(btn(t('unlit'), S.unlit, () => { S.unlit = !S.unlit; }))] : S.mode === 2 ? [seg(btn(t('through'), S.through, () => { S.through = !S.through; }))] : []),
    seg(btn(t('frame'), false, frame, 'F'), btn(t('follow'), S.follow, () => { S.follow = !S.follow; }, t('followT')), btn(t('grid'), S.grid, toggleGrid, t('gridT'))));
  names(); $('#keys').replaceChildren(...t('keys').split('|').map(x => el('span', { textContent: x })));
}

// ---- grid, axes and the gizmo of the view, as in Blender
try { S.grid = localStorage.getItem('grid') !== '0'; } catch { /* no storage: on */ }
function toggleGrid() { S.grid = !S.grid; try { localStorage.setItem('grid', S.grid ? '1' : '0'); } catch { /* only for now */ } hint(); }
const VIEWS = [['X', 'right', -90, 0, 3], ['-X', 'left', 90, 0, 3], ['Y', 'behind', 180, 0, 1], ['-Y', 'front', 0, 0, 1], ['Z', 'top', 0, -1, 7], ['-Z', 'bottom', 0, 1, 7]]
  .map(([name, key, yaw, up, pad], i) => ({ name, key, pad, back: name[0] === '-' !== (pad === 1), yaw: yaw * Math.PI / 180, pitch: up * TOP, axis: [0, 1, 2].map(k => k === i >> 1 ? 1 - i % 2 * 2 : 0) }));
const look = v => cam.axis(v.yaw, v.pitch);
let turned = '';
{
  const g = $('#gizmo'); let from = null;
  for (const v of VIEWS) {
    v.ball = el('button', { className: v.name[0] === '-' ? 'ball neg' : 'ball', onclick: e => { look(v); if (e.detail) $('#gl').focus({ preventScroll: true }); } }, el('span', { textContent: v.name })); v.ball.dataset.a = v.name.at(-1);
    if (v.name[0] !== '-') { v.arm = el('i', { className: 'arm' }); v.arm.dataset.a = v.name; g.append(v.arm); }
    g.append(v.ball);
  }
  g.onpointerdown = e => { if (e.button) cam.down(e); else from = [e.clientX, e.clientY]; };
  g.onpointermove = e => { if (from && e.buttons & 1 && Math.hypot(e.clientX - from[0], e.clientY - from[1]) > 4) { from = null; cam.grab(e); } };
  g.onpointerup = () => { from = null; }; g.oncontextmenu = e => e.preventDefault();
  g.addEventListener('wheel', e => cam.wheel(e), { passive: false });
}
function compass() { // only when the camera turned; the order in the page never changes, or a ball would lose its click
  const now = cam.yaw + '/' + cam.pitch; if (!S.grid || turned === now) return; turned = now;
  const r = cam.right, d = cam.dir, u = [r[1] * d[2] - r[2] * d[1], r[2] * d[0] - r[0] * d[2], r[0] * d[1] - r[1] * d[0]], dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  for (const { axis, ball, arm } of VIEWS) {
    const x = 30 * dot(axis, r), y = -30 * dot(axis, u), z = String(Math.round(50 - 40 * dot(axis, d)));
    ball.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`; ball.style.zIndex = z;
    if (arm) { arm.style.transform = `rotate(${Math.atan2(y, x)}rad)`; arm.style.width = Math.hypot(x, y).toFixed(2) + 'px'; arm.style.zIndex = z; }
  }
}
function names() { $('#gizmo').setAttribute('aria-label', t('gridT')); for (const v of VIEWS) { const s = `${t('v_' + v.key)} (${v.back ? 'Ctrl + ' : ''}${t('numpad')} ${v.pad})`; v.ball.title = s; v.ball.setAttribute('aria-label', s); } }

function frame() { const m = models.get(S.open); if (!m) return; const s = S.sel && m.nodes.filter(n => n.id === S.sel); if (s?.length || S.only) cam.touched = true; cam.frame((s?.length ? bounds(s, R.geo) : S.only ? bounds(visible(m), R.geo) : subject(visible(m), R.geo)) || bounds(m.nodes, R.geo)); }

function hint() {
  const m = models.get(S.open), j = jobOf(S.open); $('#gizmo').hidden = !m || !S.grid;
  $('#gl').style.opacity = m ? '' : 0;  // the canvas still holds what was drawn last: another model
  put($('#hint'), !m ? (saved(j) ? t(j.mseq && !spoiled(j.id) ? 'loading' : 'no3d') : j?.old ? t('old') : j && (j.mseq || j.state === 'on') ? t('loading') : t('nopreview')) : !m.nodes.length ? t('nothing') : visible(m).length && !visible(m).some(n => n.g) ? t('tooBig') : m.away ? t('away') : S.mode === 4 && !Object.values(m.mats).some(x => x.emit) ? t(Object.values(m.mats).some(x => x.approx) ? 'maybeemit' : 'noemit') : '');
  if (!m) { put($('#note'), ''); $('#note').dataset.k = ''; return; }
  const used = new Set(m.nodes.flatMap(n => n.mats)), bad = Object.entries(m.mats).filter(([k, x]) => used.has(k) && x.approx), list = [...new Set(bad.flatMap(([, x]) => x.approx))].slice(0, 4);
  let why = list.join(', ');
  const lost = Object.values(m.mats).flatMap(x => [x.base, x.emit]).flatMap(x => x ? [x.a, x.b] : []).find(x => x && 'tex' in x && !x.tex);
  const bent = [...new Set(m.nodes.flatMap(n => n.approx || []))].filter(x => x !== 'invalid coordinates');
  if (bent.length) { bad.push(...m.nodes.filter(n => n.approx)); why = [why, ...bent].filter(Boolean).join(', '); }
  const txt = j?.live_error ? [t('liveError'), t('liveErrorWhy', { x: j.live_error })] : j?.live_paused ? [t('paused'), t('pausedWhy')] : m.bad?.length ? [t('nan', { x: m.bad.join(', ') })] : lost && (S.mode === 0 || S.mode >= 3) ? [t('missing', { x: lost.name })] : m.partial ? [t('partial', { x: (m.omitted || []).join(', ') })] : bad.length ? [t(bad.length > 1 ? 'approxN' : 'approx', { n: bad.length }), t('approxWhy', { why })] : S.mode === 3 ? ['', t('preview')] : [];
  const key = txt.join('|'); if ($('#note').dataset.k !== key) { $('#note').dataset.k = key; $('#note').replaceChildren(...(txt[0] ? [el('b', { textContent: txt[0] }), '. '] : []), txt[1] || ''); }
}

let partsKey, actKey, photoKey, photoUrl, nowKey;
function side(j) {
  const m = models.get(j.id), a = j.agents[0], [cls, txt] = state(j);
  const nk = [j.id, a && a.task, step(j), getLang()].join('~');
  if (nk !== nowKey) { // the texts only when they change: their full version is in a tooltip
    nowKey = nk; const st = el('span'); st.style.cssText = 'position:static;display:inline-flex;margin-bottom:7px';
    $('#now').replaceChildren(st, ...(a && a.task ? [el('p', { textContent: a.task, title: a.task })] : []), ...(step(j) && !saved(j) ? [el('p', { className: 'step', title: step(j) }, el('span', { textContent: t('step') + ': ', style: 'color:var(--dim)' }), step(j))] : []), el('div', { className: 'facts' }), el('dl'), ...(saved(j) ? [erase(j.id)] : []));
  }
  const st = $('#now').firstChild; if (st.className !== 'state ' + cls) st.className = 'state ' + cls; put(st, txt);
  $('#now .facts').replaceChildren(...facts(j, true).map(x => el('span', { textContent: x })));
  const born = saved(j) ? j.first : j.model?.born, rows = [['worktime', took(j)], ['reviews', reviews(j)], ['made', born && moment(born)], ['lastwork', saved(j) && moment(j.last)]].filter(r => r[1]), dl = $('#now dl');
  if (dl.childElementCount !== rows.length) dl.replaceChildren(...rows.map(() => el('div', {}, el('dt'), el('dd'))));
  rows.forEach(([k, v], i) => { const d = dl.children[i]; put(d.firstChild, t(k)); put(d.lastChild, v); d.title = k === 'worktime' ? t('worktimeWhy') : k === 'reviews' ? t('reviewsWhy') : ''; });
  photo(j);
  if (S.only && m?.nodes.length && !m.nodes.some(n => S.only.has(n.id))) S.only = null;  // the picked part is gone: joined, renamed or replaced
  const pk = [m?.key, S.find, S.sel, [...S.hidden].join(), S.only && [...S.only].join(), getLang()].join('~');
  if (pk !== partsKey) { partsKey = pk; parts(m); }
  const ak = j.history.length + '/' + (j.history.at(-1)?.at ?? 0) + getLang() + Math.floor(now() / 30);
  if (ak !== actKey) { actKey = ak; $('#activity h2').textContent = t('activity'); $('#activity ol').replaceChildren(...j.history.slice().reverse().map(line)); }
  const v = j.view || {}; const f = $('#focus');
  if (v.seq && v.seq > (S.seenFocus[j.id] || 0) && v.names?.length) {
    if (f.hidden || f.dataset.seq !== String(v.seq)) { f.dataset.seq = v.seq; f.hidden = false; const done = () => { S.seenFocus[j.id] = v.seq; f.hidden = true; };
      f.replaceChildren(el('span', { textContent: t('focus', { x: v.names.length > 2 ? `${v.names[0]} +${v.names.length - 1}` : v.names.join(', ') }) }), el('button', { textContent: t('go'), onclick: () => { goTo(v.names); done(); } }), el('button', { className: 'ghost', textContent: t('close'), onclick: done })); }
    if (S.follow) { goTo(v.names); S.seenFocus[j.id] = v.seq; f.hidden = true; }
  } else f.hidden = true;
}
function erase(id) {
  const b = el('button', { className: 'ghost erase', textContent: t('erase') }); let armed = 0;
  b.onclick = async () => {
    if (!armed) { put(b, t('eraseSure')); b.classList.add('sure'); armed = setTimeout(() => { armed = 0; put(b, t('erase')); b.classList.remove('sure'); }, 5000); return; }
    clearTimeout(armed); armed = 0;
    try { await api('delete', { id }); recs.delete(id); H.items = H.items.filter(x => x.id !== id); S.recent = S.recent.filter(x => x.id !== id); S.model = null; close(); }
    catch (e) { put(b, t(/ 409$/.test(e.message) ? 'eraseOpen' : 'eraseFail')); }
  };
  return b;
}
function goTo(names) { const m = models.get(S.open); if (m) { cam.touched = true; cam.frame(bounds(m.nodes.filter(n => names.includes(n.name) || names.includes(n.by)), R.geo)); } }

async function photo(j) {
  const key = j.id + '/' + j.sheet + getLang(); if (key === photoKey) return; photoKey = key;
  const box = $('#photo');
  if (!j.sheet) { box.replaceChildren(el('h2', { textContent: t('photo') }), el('p', { textContent: t('nophoto') })); return; }
  try {
    const url = URL.createObjectURL(await (await api('sheet/' + j.id)).blob()); if (photoKey !== key) { URL.revokeObjectURL(url); return; }
    if (photoUrl) URL.revokeObjectURL(photoUrl); photoUrl = url;
    const img = el('img', { src: url, alt: t('photo') }); img.onclick = () => { $('#big img').src = url; $('#big').showModal(); };
    box.replaceChildren(el('h2', { textContent: t('photo') }), img);
  } catch { if (photoKey === key) box.replaceChildren(el('h2', { textContent: t('photo') }), el('p', { textContent: t('gonephoto') })); }
}

function parts(m) {
  $('#parts h2').textContent = t('parts') + (m ? ` (${m.nodes.length})` : ''); $('#find').placeholder = t('search'); $('#showall').textContent = t('all'); $('#showall').hidden = !S.hidden.size && !S.only;
  const ul = $('#parts ul'); if (!m) { ul.replaceChildren(); return; }
  const q = S.find.toLowerCase(), list = m.nodes.filter(n => !q || n.id.toLowerCase().includes(q)).sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true })), D = m.diff;
  ul.replaceChildren(...list.slice(0, 600).map(n => {
    const off = S.hidden.has(n.id) || S.only && !S.only.has(n.id), li = el('li', { className: [off && 'off', S.sel === n.id && 'sel', D && (D.add.has(n.id) ? 'new' : D.mod.has(n.id) && 'mod')].filter(Boolean).join(' ') });
    const eye = el('button', { className: 'ghost eye', textContent: off ? t('show') : t('hide') }), one = el('button', { className: 'ghost', textContent: t('only') });
    eye.onclick = e => { e.stopPropagation(); if (off) { S.hidden.delete(n.id); S.only?.add(n.id); } else S.hidden.add(n.id); upd(); };
    one.onclick = e => { e.stopPropagation(); S.only = new Set([n.id]); S.hidden.clear(); upd(); };
    li.onclick = () => { S.sel = S.sel === n.id ? null : n.id; upd(); }; li.ondblclick = () => { S.sel = n.id; frame(); upd(); };
    li.append(el('span', { textContent: n.id, title: n.id }), eye, one, el('em', { textContent: num(n.tris) })); return li;
  }), ...(list.length > 600 ? [el('li', { className: 'more', textContent: t('more', { n: num(list.length - 600) }) })] : []));
  const s = ul.querySelector('.sel'); if (s) s.scrollIntoView({ block: 'nearest' });
}
const upd = () => { partsKey = null; render(); redraw(); };

const what = e => { const k = 'c_' + e.cmd, w = t(k); return w === k ? t('c_other') : w; };
function line(e) {
  const n = ['added', 'changed', 'removed'].filter(k => e[k]).map(k => t(k, { n: e[k] })).join(', ');
  return el('li', { className: e.ok ? '' : 'bad' }, el('div', {}, el('span', { textContent: e.note || what(e) }), el('time', { textContent: ago(e.at, now()) })), (n || !e.ok || e.note) && el('small', { textContent: [e.note && what(e), n, !e.ok && `${t('failed')}: ${e.error || ''}`].filter(Boolean).join('  ·  ') }));
}

// ---- everything on screen
function render() {
  document.body.classList.toggle('in-model', !!S.open);
  if (S.open && !jobOf(S.open) && S.rev && !S.model) { close(); return; }
  const j = S.open && jobOf(S.open); if (S.open && !j) return;
  $('#back').hidden = !S.open && S.view === 'bench'; put($('#back'), t(S.open && S.view === 'history' ? 'history' : 'back')); $('#tohistory').hidden = !!S.open || S.view === 'history'; put($('#tohistory'), t('history') + (S.total ? ` (${num(S.total)})` : '')); put($('#lang'), t('lang'));
  put($('#title'), j ? title(j) : S.view === 'history' ? t('history') : 'Blender Hub'); $('#title').title = j ? title(j) : ''; document.title = j ? `${title(j)} · Blender Hub` : 'Blender Hub';
  put($('#sub'), j && j.agents[0] ? t('by', { a: j.agents[0].name || j.agents[0] }) : '');
  const run = S.jobs.filter(running); put($('#totals'), run.length ? `${run.length} ${t('running').toLowerCase()}  ·  ${num(S.jobs.filter(x => x.state === 'on').reduce((a, x) => a + (x.ram || 0), 0))} MB` : '');
  if (j) { if (j.history) { side(j); hint(); } } else if (S.view === 'history') past(); else bench();
}

// ---- models: manifest in, difference out
const loading = new Set(), misses = new Map(), damaged = new Set(); // damaged: 3D copies that the app could not read, three times
const spoiled = id => damaged.has(id) && !models.has(id);
async function sync() {
  const ids = S.open ? [S.open] : S.view === 'history' ? [...hcards].filter(([, c]) => c.near).map(([id]) => id) : [...S.jobs.filter(j => running(j) && !empty(j)), ...S.recent.filter(j => cards.get(j.id)?.near)].map(j => j.id);
  for (const id of ids) {
    const j = jobOf(id), m = models.get(id); if (!j || !j.mseq || m && m.mseq === j.mseq || loading.has(id)) continue;
    loading.add(id);
    api('manifest/' + id).then(r => r.json()).then(d => {
      const old = models.get(id), sig = n => n.g + n.m.join() + n.mats.map(k => k || '-').join() + (n.disp || '');
      const next = { mseq: d.mseq, nodes: d.nodes, mats: d.mats, tris: d.tris, count: d.nodes.length, partial: d.partial, omitted: d.omitted, bad: d.bad, sigs: new Map(d.nodes.map(n => [n.id, sig(n)])), posing: d.posing, before: d.posing && old ? old.posing ? old.before : { sigs: old.sigs } : null, framed: old?.framed, whole: old?.whole, diff: old?.diff };
      next.key = [...next.sigs].map(x => x.join('=')).join('|'); if (next.key.length > 200) next.key = hash(next.key);
      if (old && old.key === next.key && !old.posing === !next.posing) { old.mseq = next.mseq; return; }
      // a motion test moves everything and puts it back: what comes after it is compared with what was there before it
      const was = !old || next.posing ? null : old.posing ? old.before : old;
      if (was) {
        const add = new Set(), mod = new Set(); for (const [k, s] of next.sigs) if (!was.sigs.has(k)) add.add(k); else if (was.sigs.get(k) !== s) mod.add(k);
        if (add.size + mod.size) { next.diff = { at: performance.now(), add, mod }; if (S.follow && id === S.open) setTimeout(() => { cam.touched = true; cam.frame(bounds(next.nodes.filter(n => add.has(n.id) || mod.has(n.id)), R.geo)); }, 260); }
        else if (old.posing && old.framed) next.framed = next.key;
      }
      if (!wanted(id)) return;
      next.last = next.nodes.length ? next.sigs : old?.last;  // what was there before it was cleared
      next.box = old?.box; next.all = old?.all; next.swap = old?.swap; next.at = old?.at; next.other = old?.other; next.was = old?.was; next.fresh = old?.fresh;
      if (id === S.open && old?.last && next.nodes.some(n => !old.last.has(n.id)) && [...old.last.keys()].filter(k => next.sigs.has(k)).length * 2 <= old.last.size) {  // replaced: at most half of it is left (the rule of identity.py)
        S.hidden = new Set(); S.only = S.sel = null; partsKey = null; next.was = old.box || old.was; next.fresh = true;
      } else if (id === S.open && old?.last && next.nodes.length && !next.posing && !old.posing && ![...old.last].some(([k, g]) => next.sigs.get(k) === g)) next.was = old.box || old.was;  // same names, but nothing is left as it was
      if (id === S.open && old && next.nodes.length && visible(old).length && !visible(next).length) { S.hidden = new Set(); S.only = null; partsKey = null; }  // everything went into what the user had hidden
      models.set(id, next); render(); thumbs(); redraw();
    }).then(() => { misses.delete(id); damaged.delete(id); }, e => { const n = (misses.get(id) || 0) + 1; misses.set(id, n); if (n > 2 && / 404$/.test(e.message)) damaged.add(id); }).finally(() => { loading.delete(id); const j = jobOf(id); if (j && j.mseq > (models.get(id)?.mseq ?? 0)) setTimeout(sync, Math.min(400 * 3 ** (misses.get(id) || 0), 15000)); });
  }
}
const hash = s => { let a = 0xdeadbeef, b = 0x41c6ce57; for (let i = 0; i < s.length; i++) { const c = s.charCodeAt(i); a = Math.imul(a ^ c, 2654435761); b = Math.imul(b ^ c, 1597334677); } return (a >>> 0).toString(36) + (b >>> 0).toString(36); };

// ---- one long poll: it also tells the server which models are on screen, so nothing else is extracted
let gen = 0, fails = 0, gone = false, boot = null, line_ = null; // line_: the one open long poll (browsers allow 6 connections)
function watch() { const w = {}; if (S.open) { if (!/^m_/.test(S.open)) w[S.open] = 'full'; } else if (S.view === 'bench') for (const j of S.jobs) if (running(j) && !j.old) w[j.id] = 'thumb'; return w; }
async function poll(my) {
  while (my === gen && !gone) {
    try {
      const vis = !document.hidden, r = await (await api('state', { since: S.rev, visible: vis, watch: vis ? watch() : {}, wait: S.rev ? 15 : 0 }, line_.signal)).json();
      if (my !== gen) return;
      if (boot !== r.boot) { if (boot) for (const m of models.values()) m.mseq = -1; boot = r.boot; } // another app server took over
      S.skew = r.now - Date.now() / 1000; fails = 0; $('#offline').hidden = true;
      if (r.jobs) { const before = S.jobs.map(j => j.id + j.state).join();
        for (const o of S.jobs) if (o.model && r.jobs.some(n => n.id === o.id && n.model?.id !== o.model.id)) best.delete(o.model.id);  // its last minutes were the next model's
        S.rev = r.rev; S.jobs = r.jobs; S.recent = r.recent; S.total = r.total; for (const c of r.recent) if (!(recs.get(c.id)?.saved && S.open === c.id)) recs.set(c.id, c); follow(); if (saved({ id: S.open || '' })) details(S.open); render(); sync(); if (S.view === 'history' && !S.open) setTimeout(() => { if (S.view === 'history' && !S.open && H.rev !== S.rev && !H.busy) fetchHistory(); }, Math.max(0, 3000 - (Date.now() - H.at))); if (before !== S.jobs.map(j => j.id + j.state).join()) { poke(); return; } }
      else S.rev = r.rev;
    } catch {
      if (my !== gen) return;
      if (++fails > 2) { put($('#offline'), t('offline')); $('#offline').hidden = false; }
      await new Promise(f => setTimeout(f, Math.min(1000 * fails, 5000)));
    }
  }
}
const poke = () => { gen++; line_?.abort(); line_ = new AbortController(); poll(gen); };

setInterval(() => { if (!document.hidden) render(); }, 1000);
document.addEventListener('visibilitychange', () => { poke(); if (!document.hidden) { render(); thumbs(); redraw(); } });
addEventListener('pagehide', () => { gone = true; fetch('/api/bye', { method: 'POST', headers: auth, body: '{}', keepalive: true }).catch(() => {}); });
addEventListener('pageshow', e => { if (e.persisted) { gone = false; poke(); } });
new ResizeObserver(redraw).observe($('#stage'));
$('#back').onclick = () => S.open ? close() : go('bench');
$('#tohistory').onclick = () => go('history');
let typing_ = 0; $('#hfind').oninput = e => { H.q = e.target.value; clearTimeout(typing_); typing_ = setTimeout(() => { H.keep = false; $('#history').scrollTop = 0; fetchHistory(); }, 180); };
$('#history').onscroll = () => { if (H.more && !H.busy && $('#hend').getBoundingClientRect().top < innerHeight + 700) fetchHistory(true); };
$('#lang').onclick = () => { setLang(getLang() === 'pt' ? 'en' : 'pt'); cards.clear(); onbench.disconnect(); hcards.clear(); nearby.disconnect(); partsKey = actKey = photoKey = null; $('#note').dataset.k = ''; delete $('#focus').dataset.seq; if (S.open) modes(); render(); thumbs(); };
$('#find').oninput = e => { S.find = e.target.value; partsKey = null; render(); };
$('#showall').onclick = () => { S.hidden.clear(); S.only = null; upd(); };
$('#big').onclick = () => $('#big').close();
cam.onPick = (ray, clicks) => { const m = models.get(S.open); if (!m) return; const [w, h] = size(), r = R.canvas.getBoundingClientRect(), k = w / R.canvas.clientWidth; const x = cam.pickAt[0] - r.left, y = cam.pickAt[1] - r.top; S.sel = R.pick(m, cam.view(), { hidden: S.hidden, only: S.only, w, h }, x * k, y * k); if (clicks > 1 && S.sel) frame(); upd(); };
addEventListener('keydown', e => { // preventDefault: a Mac beeps at a key that nobody took
  const pad = S.open && !$('#big').open && !e.altKey && !e.metaKey && !/^(INPUT|TEXTAREA)$/.test(e.target.tagName) && /^Numpad([137])$/.exec(e.code);
  if (pad) { e.preventDefault(); if (!e.repeat) look(VIEWS.find(v => v.pad === +pad[1] && v.back === e.ctrlKey)); return; }
  if (!S.open && S.view === 'history' && e.key === 'Escape') { e.preventDefault(); if ($('#hfind').value) { $('#hfind').value = ''; $('#hfind').oninput({ target: $('#hfind') }); } else go('bench'); return; }
  if (!S.open || $('#big').open || e.ctrlKey || e.altKey || e.metaKey) return;
  const typing = /^(INPUT|TEXTAREA)$/.test(e.target.tagName);
  if (e.key === 'Escape') { e.preventDefault(); if (typing && S.find) { $('#find').value = S.find = ''; upd(); } else if (S.sel) { S.sel = null; upd(); } else close(); return; }
  if (typing) return;
  if (e.code === 'KeyF') { frame(); e.preventDefault(); } else if (e.code === 'KeyG') { e.preventDefault(); if (!e.repeat) { toggleGrid(); modes(); redraw(); } } else if (/^Digit[1-5]$/.test(e.code)) { e.preventDefault(); S.mode = +e.code[5] - 1; modes(); redraw(); }
});
window.__hub = { S, H, models, cam, R, redraw }; // for the tests
setLang(getLang()); render(); poke();
