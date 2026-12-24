import { Renderer, bounds, srgb } from './gl.js';
import { Camera } from './camera.js';
import { t, num, dur, getLang, setLang } from './i18n.js';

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
const S = { rev: 0, jobs: [], skew: 0, open: null, mode: 0, unlit: false, through: false, follow: false, hidden: new Set(), only: null, sel: null, find: '', seenFocus: {} };
const models = new Map(); // job id -> {mseq, nodes, mats, key, tris, partial, diff}
const cards = new Map();
const now = () => Date.now() / 1000 + S.skew;
const jobOf = id => S.jobs.find(j => j.id === id);
const STAGES = [srgb('#505358'), srgb('#2a2c30')], BG = { 1: srgb('#2a2c30'), 2: srgb('#16181a'), 3: [.537, .547, .566], 4: srgb('#050507') }; // 3 = the hub's grey world (0.25, 0.26, 0.28)

let R;
try { R = new Renderer($('#gl'), async id => (await api('blob/' + id)).arrayBuffer(), () => { thumbs(); redraw(); }); }
catch (e) { document.body.append(el('p', { className: 'empty', textContent: 'WebGL 2: ' + e.message })); throw e; }

// ---- words for a job
function title(j) {
  const a = j.agents[0], src = (a && a.task) || (j.labels[0] && j.labels[0].label) || j.label || j.file || (a && a.name) || j.worker;
  const head = src.split(/:\s| — | - /)[0].trim();
  return head.length >= 3 && head.length <= 38 ? head : src.length <= 60 ? src : src.slice(0, 58) + '…';
}
function state(j) {
  if (j.state === 'closed') return ['closed', t('s_closed')];
  if (j.busy && j.overdue) return ['stuck', t('s_stuck')];
  if (j.rendering || j.busy === 'turntable' || j.busy === 'render_commit') return ['busy', t('s_photo')];
  if (j.busy === 'rig_test') return ['busy', [t('s_motion'), (j.progress || '').split(': ').slice(1).join(': ').replace(/ \u00b7 (\d+)$/, (_, n) => ' \u00b7 ' + t('pose', { n }))].filter(Boolean).join(' · ')];
  if (j.busy) return ['busy', t('s_busy') + ' ' + dur(now() - j.busy_since)];
  if (!j.labels.length) return j.ended ? (j.ended.why === 'released' ? ['done', t('s_released')] : ['closed', t('s_expired')]) : ['closed', t('s_free')];
  const quiet = now() - j.last_at;
  return quiet > 600 ? ['closed', t('s_quiet', { n: dur(quiet) })] : ['think', t('s_think')];
}
const running = j => j.state === 'on' && (j.labels.length > 0 || j.busy);
const empty = j => !running(j) && !j.mseq && !j.history.length && !j.agents.length;
const step = j => { const a = j.agents[0]; return a && a.step ? a.step : ''; };
const tris = j => models.get(j.id)?.tris ?? j.live.tris;
const many = (n, k) => `${num(n)} ${t(n === 1 ? k + '1' : k)}`;
const facts = j => [tris(j) != null && many(tris(j), 'tris'), j.objects && many(models.get(j.id)?.count ?? j.objects, 'objs'), j.state === 'on' && j.ram && `${num(j.ram)} MB`,
  j.born && dur((j.state === 'closed' ? j.end || j.last_at : now()) - j.born)].filter(Boolean);

// ---- bench
function bench() {
  const root = $('#bench'), list = S.jobs.filter(j => !empty(j)), groups = [['running', list.filter(running)], ['finished', list.filter(j => !running(j)).reverse()]];
  if (!list.length) { cards.clear(); root.replaceChildren(el('div', { className: 'empty' }, el('b', { textContent: t('empty') }), el('p', { textContent: t('emptyHint') }))); return; }
  const want = [];
  for (const [name, js] of groups) {
    if (!js.length) continue;
    let h = root.querySelector(`h2[data-g=${name}]`) || el('h2'), g = root.querySelector(`.grid[data-g=${name}]`) || el('div', { className: 'grid' });
    h.dataset.g = g.dataset.g = name; put(h, `${t(name)} (${js.length})`);
    const nodes = js.map(card); if (nodes.length !== g.children.length || nodes.some((n, i) => g.children[i] !== n)) g.replaceChildren(...nodes);
    want.push(h, g);
  }
  if (want.length !== root.children.length || want.some((n, i) => root.children[i] !== n)) root.replaceChildren(...want);
  for (const id of cards.keys()) if (!list.some(j => j.id === id)) cards.delete(id);
}

function card(j) {
  let c = cards.get(j.id);
  if (!c) {
    const cv = el('canvas', { width: 480, height: 360 }), none = el('div', { className: 'none' }), st = el('div'), b = el('b'), p = el('p'), s = el('p', { className: 'step' }), f = el('div', { className: 'facts' }), r = el('div', { className: 'ruler' }), x = el('button', { className: 'forget' }), q = el('div', { className: 'partial', hidden: true });
    x.onclick = e => { e.stopPropagation(); api('forget', { job: j.id }).catch(() => {}); };
    const root = el('div', { className: 'card', tabIndex: 0 }, el('div', { className: 'shot' }, cv, none, st, x, q), el('div', { className: 'info' }, b, p, s, f, r));
    root.setAttribute('role', 'button');
    root.onclick = () => open(j.id); root.onkeydown = e => { if (e.target === root && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); open(j.id); } };
    c = { root, cv, none, st, b, p, s, f, r, x, q, drawn: null }; cards.set(j.id, c);
  }
  const [cls, txt] = state(j), a = j.agents[0], m = models.get(j.id);
  if (c.st.className !== 'state ' + cls) c.st.className = 'state ' + cls;
  put(c.st, txt); put(c.b, title(j)); c.b.title = (a && a.task) || '';
  put(c.p, [a && t('by', { a: a.name }), j.agents.length > 1 && t('agents', { n: j.agents.length }), j.gui && t('window')].filter(Boolean).join('  ·  ') || j.worker);
  put(c.s, j.live_error ? t('liveError') : step(j) || (j.history.length ? what(j.history[j.history.length - 1]) : '\u00a0')); c.s.title = step(j);
  const fs = facts(j); if (c.f.childElementCount !== fs.length) c.f.replaceChildren(...fs.map(() => el('span'))); fs.forEach((x, i) => put(c.f.children[i], x));
  const hk = j.history.length + '/' + (j.history.at(-1)?.at ?? 0);
  if (c.hk !== hk) { c.hk = hk; c.r.replaceChildren(...j.history.slice(-44).map(e => { const n = (e.added || 0) + (e.changed || 0) + (e.removed || 0), i = el('i', { className: !e.ok ? 'bad' : e.cmd === 'turntable' || e.cmd === 'screenshot' ? 'pic' : '', title: what(e) + (e.note ? ': ' + e.note : '') }); i.style.height = Math.min(20, 3 + 4 * Math.log2(1 + n)) + 'px'; return i; })); }
  c.x.hidden = !!running(j); put(c.x, t('forget'));
  const geo = !!m && m.nodes.some(n => n.g);
  c.q.hidden = !(geo && m.partial); if (!c.q.hidden) { put(c.q, t('partialCard')); c.q.title = t('partial', { x: (m.omitted || []).join(', ') }); }
  c.none.hidden = geo && !!c.shown; if (!c.none.hidden) put(c.none, j.old ? t('old') : m ? t(!m.nodes.length ? 'nothing' : geo ? 'loading' : 'tooBig') : j.mseq || j.state === 'on' ? t('loading') : t('nopreview'));
  return c.root;
}

// ---- the small previews: drawn with the same renderer, only when the model changed
let thumbTimer = 0;
function thumbs() { if (!S.open && !thumbTimer) thumbTimer = setTimeout(() => { thumbTimer = 0; drawThumbs(); }, 30); }
const portrait = b => { const ctr = [0, 1, 2].map(i => (b[0][i] + b[1][i]) / 2), rad = Math.max(Math.hypot(...b[1].map((v, i) => v - b[0][i])) / 2, 1e-3), fov = .6, f = Camera.fit(ctr, rad, fov, 4 / 3); return { eye: f.eye, dir: f.dir, fov, near: Math.max(f.d - rad * 1.3, rad * .02), far: f.d + rad * 1.3 }; };
// with texture, one grey behind everything would hide the models of that grey: of two, the one this model stands out from
const lum = (d, i) => [.2126, .7152, .0722].reduce((s, k, c) => { const v = d[i + c] / 255; return s + k * (v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); }, 0);
const STAGE_L = STAGES.map(c => lum(c.map(v => v * 255), 0));
function stage(m, b) {
  if (m.lit !== m.key && !m.posing && b) {
    const d = R.sample(m, portrait(b), b); if (!d) return STAGES[m.stage || 0];
    const sum = [0, 0]; let n = 0;
    for (let i = 0; i < d.length; i += 4) if (d[i] !== d[0] || d[i + 1] !== d[1] || d[i + 2] !== d[2]) { const l = lum(d, i) + .05; n++; STAGE_L.forEach((s, k) => { s += .05; sum[k] += Math.min(l > s ? l / s : s / l, 1.6); }); }
    const k = m.stage || 0; if (n && sum[1 - k] > sum[k] * (m.stage === undefined ? 1 : 1.08)) m.stage = 1 - k; else m.stage = k;
    m.lit = m.key;
  }
  return STAGES[m.stage || 0];
}
function drawThumbs() {
  if (S.open || document.hidden) return;
  for (const [id, c] of cards) {
    const m = models.get(id); if (!m || !m.nodes.length || c.drawn === m.key) continue;
    for (const n of m.nodes) if (n.g) R.geometry(n.g);
    const b = bounds(m.nodes, R.geo, n => n.disp === 'wire') || bounds(m.nodes, R.geo); if (!b) continue;
    const bg = stage(m, b), ok = R.draw(m, portrait(b), { mode: 0, w: 480, h: 360, bg, bounds: b });
    c.cv.getContext('2d').drawImage(R.canvas, 0, 0); if (ok) c.drawn = m.key;
    c.shown = c.none.hidden = true;
  }
  tidy();
}
// video memory: old versions of what changed are freed a moment after the new one is on screen
let tidyTimer = 0;
function tidy() {
  if (tidyTimer) return;
  tidyTimer = setTimeout(() => {
    tidyTimer = 0; const keep = new Set(), walk = o => { for (const v of Object.values(o)) if (v && typeof v === 'object') { if (typeof v.tex === 'string') keep.add(v.tex); walk(v); } };
    if (S.rev) for (const id of models.keys()) if (!jobOf(id)) models.delete(id);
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

function drawModel() {
  const m = models.get(S.open); if (!m || document.hidden) return;
  const [w, h] = size(), b = bounds(visible(m), R.geo, n => n.disp === 'wire') || bounds(m.nodes, R.geo);
  if (b) { cam.setScene(b); if (!cam.touched && !cam.fly && (m.framed !== m.key || !m.whole) && !(m.framed && m.posing)) { cam.frame(b, false, false); m.framed = m.key; } }
  const t0 = performance.now(), D = m.diff, k = D && !m.posing ? Math.max(0, 1 - (t0 - D.at) / 2600) : 0;
  const tint = k > 0 && S.mode !== 4 ? id => D.add.has(id) ? [.16, .62, .31, .62 * k] : D.mod.has(id) ? [.89, .54, .08, .55 * k] : null : null, sel = S.sel, lit = id => id === sel && S.mode !== 4 ? [.95, .66, .16, .3] : tint ? tint(id) : null;
  const back = S.mode ? null : stage(m, bounds(m.nodes, R.geo, n => n.disp === 'wire') || b);
  m.whole = R.draw(m, cam.view(), { mode: S.mode, unlit: S.unlit, through: S.through, hidden: S.hidden, only: S.only, tint: lit, selected: sel, w, h, bg: S.mode ? BG[S.mode] : back, bounds: b });
  if (k > 0) redraw();
  if (m.whole) tidy();
  hint();
}

function open(id) {
  S.open = id; S.hidden = new Set(); S.only = null; S.sel = null; S.find = ''; $('#find').value = '';
  cam.touched = false; cam.enabled = true; const m = models.get(id); if (m) { m.framed = null; m.diff = null; }
  const j = jobOf(id); S.seenFocus[id] = j?.view?.seq || 0;
  $('#bench').hidden = true; $('#model').hidden = false; $('#back').hidden = false; partsKey = actKey = photoKey = null;
  modes(); render(); poke(); $('#gl').focus({ preventScroll: true }); redraw();
}
function close() { S.open = null; cam.enabled = false; $('#bench').hidden = false; $('#model').hidden = true; $('#back').hidden = true; for (const c of cards.values()) c.drawn = null; render(); poke(); thumbs(); }

function modes() {
  $('#stage').classList.toggle('light', S.mode === 3); $('#stage').classList.toggle('mid', S.mode === 0);
  const seg = (...b) => el('div', { className: 'seg' }, ...b);
  const btn = (txt, on, fn, title) => { const b = el('button', { textContent: txt, title: title || '', onclick: () => { fn(); modes(); redraw(); $('#gl').focus({ preventScroll: true }); } }); b.setAttribute('aria-pressed', on); return b; };
  $('#modes').replaceChildren(
    seg(...[0, 1, 2, 3, 4].map(i => btn(t('m' + i), S.mode === i, () => { S.mode = i; }, String(i + 1)))),
    ...(S.mode === 0 ? [seg(btn(t('unlit'), S.unlit, () => { S.unlit = !S.unlit; }))] : S.mode === 2 ? [seg(btn(t('through'), S.through, () => { S.through = !S.through; }))] : []),
    seg(btn(t('frame'), false, frame, 'F'), btn(t('follow'), S.follow, () => { S.follow = !S.follow; }, t('followT'))));
  $('#keys').replaceChildren(...t('keys').split('|').map(x => el('span', { textContent: x })));
}

function frame() { const m = models.get(S.open); if (!m) return; const s = S.sel && m.nodes.filter(n => n.id === S.sel); cam.frame(bounds(s && s.length ? s : visible(m), R.geo) || bounds(m.nodes, R.geo)); }

function hint() {
  const m = models.get(S.open), j = jobOf(S.open);
  put($('#hint'), !m ? (j?.old ? t('old') : j && (j.mseq || j.state === 'on') ? t('loading') : t('nopreview')) : !m.nodes.length ? t('nothing') : S.mode === 4 && !Object.values(m.mats).some(x => x.emit) ? t('noemit') : '');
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
    $('#now').replaceChildren(st, ...(a && a.task ? [el('p', { textContent: a.task, title: a.task })] : []), ...(step(j) ? [el('p', { className: 'step', title: step(j) }, el('span', { textContent: t('step') + ': ', style: 'color:var(--dim)' }), step(j))] : []), el('div', { className: 'facts' }));
  }
  const st = $('#now').firstChild; if (st.className !== 'state ' + cls) st.className = 'state ' + cls; put(st, txt);
  $('#now .facts').replaceChildren(...facts(j).map(x => el('span', { textContent: x })));
  photo(j);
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
  } catch { photoKey = null; }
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
  return el('li', { className: e.ok ? '' : 'bad' }, el('div', {}, el('span', { textContent: e.note || what(e) }), el('time', { textContent: t('ago', { t: dur(now() - e.at) }) })), (n || !e.ok || e.note) && el('small', { textContent: [e.note && what(e), n, !e.ok && `${t('failed')}: ${e.error || ''}`].filter(Boolean).join('  ·  ') }));
}

// ---- everything on screen
function render() {
  document.body.classList.toggle('in-model', !!S.open);
  let j = S.open && jobOf(S.open); if (S.open && !j && S.rev) { close(); return; }
  put($('#back'), t('back')); put($('#lang'), t('lang'));
  put($('#title'), j ? title(j) : 'Blender Hub'); document.title = j ? `${title(j)} · Blender Hub` : 'Blender Hub';
  put($('#sub'), j && j.agents[0] ? t('by', { a: j.agents[0].name }) : '');
  const run = S.jobs.filter(running); put($('#totals'), run.length ? `${run.length} ${t('running').toLowerCase()}  ·  ${num(S.jobs.filter(x => x.state === 'on').reduce((a, x) => a + (x.ram || 0), 0))} MB` : '');
  if (j) { side(j); hint(); } else bench();
}

// ---- models: manifest in, difference out
const loading = new Set(), misses = new Map();
async function sync() {
  const ids = S.open ? [S.open] : S.jobs.filter(j => !empty(j)).map(j => j.id);
  for (const id of ids) {
    const j = jobOf(id), m = models.get(id); if (!j || !j.mseq || m && m.mseq === j.mseq || loading.has(id)) continue;
    loading.add(id);
    api('manifest/' + id).then(r => r.json()).then(d => {
      const old = models.get(id), sig = n => n.g + n.m.join() + n.mats.map(k => k || '-').join() + (n.disp || '');
      const next = { mseq: d.mseq, nodes: d.nodes, mats: d.mats, tris: d.tris, count: d.nodes.length, partial: d.partial, omitted: d.omitted, bad: d.bad, sigs: new Map(d.nodes.map(n => [n.id, sig(n)])), posing: d.posing, before: d.posing && old ? old.posing ? old.before : { sigs: old.sigs } : null, stage: old?.stage, framed: old?.framed, whole: old?.whole, diff: old?.diff };
      next.key = [...next.sigs].map(x => x.join('=')).join('|'); if (next.key.length > 200) next.key = hash(next.key);
      if (old && old.key === next.key && !old.posing === !next.posing) { old.mseq = next.mseq; return; }
      // a motion test moves everything and puts it back: what comes after it is compared with what was there before it
      const was = !old || next.posing ? null : old.posing ? old.before : old;
      if (was) {
        const add = new Set(), mod = new Set(); for (const [k, s] of next.sigs) if (!was.sigs.has(k)) add.add(k); else if (was.sigs.get(k) !== s) mod.add(k);
        if (add.size + mod.size) { next.diff = { at: performance.now(), add, mod }; if (S.follow && id === S.open) setTimeout(() => { cam.touched = true; cam.frame(bounds(next.nodes.filter(n => add.has(n.id) || mod.has(n.id)), R.geo)); }, 260); }
        else if (old.posing && old.framed) next.framed = next.key;
      }
      models.set(id, next); render(); thumbs(); redraw();
    }).then(() => misses.delete(id), () => misses.set(id, (misses.get(id) || 0) + 1)).finally(() => { loading.delete(id); const j = jobOf(id); if (j && j.mseq > (models.get(id)?.mseq ?? 0)) setTimeout(sync, Math.min(400 * 3 ** (misses.get(id) || 0), 15000)); });
  }
}
const hash = s => { let a = 0xdeadbeef, b = 0x41c6ce57; for (let i = 0; i < s.length; i++) { const c = s.charCodeAt(i); a = Math.imul(a ^ c, 2654435761); b = Math.imul(b ^ c, 1597334677); } return (a >>> 0).toString(36) + (b >>> 0).toString(36); };

// ---- one long poll: it also tells the server which models are on screen, so nothing else is extracted
let gen = 0, fails = 0, gone = false, boot = null, line_ = null; // line_: the one open long poll (browsers allow 6 connections)
function watch() { const w = {}; if (S.open) w[S.open] = 'full'; else for (const j of S.jobs) if (j.state === 'on' && !j.old) w[j.id] = 'thumb'; return w; }
async function poll(my) {
  while (my === gen && !gone) {
    try {
      const vis = !document.hidden, r = await (await api('state', { since: S.rev, visible: vis, watch: vis ? watch() : {}, wait: S.rev ? 15 : 0 }, line_.signal)).json();
      if (my !== gen) return;
      if (boot !== r.boot) { if (boot) for (const m of models.values()) m.mseq = -1; boot = r.boot; } // another app server took over
      S.skew = r.now - Date.now() / 1000; fails = 0; $('#offline').hidden = true;
      if (r.jobs) { const before = S.jobs.map(j => j.id + j.state).join(); S.rev = r.rev; S.jobs = r.jobs; render(); sync(); if (before !== S.jobs.map(j => j.id + j.state).join()) { poke(); return; } }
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
$('#back').onclick = close;
$('#lang').onclick = () => { setLang(getLang() === 'pt' ? 'en' : 'pt'); cards.clear(); partsKey = actKey = photoKey = null; $('#note').dataset.k = ''; delete $('#focus').dataset.seq; if (S.open) modes(); render(); thumbs(); };
$('#find').oninput = e => { S.find = e.target.value; partsKey = null; render(); };
$('#showall').onclick = () => { S.hidden.clear(); S.only = null; upd(); };
$('#big').onclick = () => $('#big').close();
cam.onPick = (ray, clicks) => { const m = models.get(S.open); if (!m) return; const [w, h] = size(), r = R.canvas.getBoundingClientRect(), k = w / R.canvas.clientWidth; const x = cam.pickAt[0] - r.left, y = cam.pickAt[1] - r.top; S.sel = R.pick(m, cam.view(), { hidden: S.hidden, only: S.only, w, h }, x * k, y * k); if (clicks > 1 && S.sel) frame(); upd(); };
addEventListener('keydown', e => {
  if (!S.open || $('#big').open || e.ctrlKey || e.altKey || e.metaKey) return;
  const typing = /^(INPUT|TEXTAREA)$/.test(e.target.tagName);
  if (e.key === 'Escape') { if (typing && S.find) { $('#find').value = S.find = ''; upd(); } else if (S.sel) { S.sel = null; upd(); } else close(); return; }
  if (typing) return;
  if (e.code === 'KeyF') { frame(); e.preventDefault(); } else if (/^Digit[1-5]$/.test(e.code)) { S.mode = +e.code[5] - 1; modes(); redraw(); }
});
window.__hub = { S, models, cam, R, redraw }; // for the tests
setLang(getLang()); render(); poke();
