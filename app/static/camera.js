// Roblox Studio camera: right button turns the view in place, WASD + Q/E fly, Shift slows down, wheel moves in and out,
// middle button pans, F frames, Alt + left button (or a drag on the gizmo) orbits. Nothing but the user (or Follow) ever moves it.
import { V } from './gl.js';

const RAD = Math.PI / 180;
export const TOP = 89.9 * RAD; // straight down, as far as a picture that knows its up can go
const KEYS = { KeyW: [0, 1, 0], KeyS: [0, -1, 0], KeyA: [-1, 0, 0], KeyD: [1, 0, 0], KeyE: [0, 0, 1], KeyQ: [0, 0, -1],
  ArrowUp: [0, 1, 0], ArrowDown: [0, -1, 0], ArrowLeft: [-1, 0, 0], ArrowRight: [1, 0, 0] };

export class Camera {
  constructor(el, redraw) {
    this.el = el; this.redraw = redraw; this.fov = 50 * RAD; this.touched = false; this.enabled = false;
    this.eye = [0, -5, 2]; this.yaw = 0; this.pitch = -.2; this.vel = [0, 0, 0]; this.keys = new Set(); this.dist = 5; this.R = 1; this.C = [0, 0, 0];
    this.drag = null; this.onPick = null;
    el.addEventListener('contextmenu', e => e.preventDefault());
    el.addEventListener('pointerdown', e => this.down(e));
    el.addEventListener('pointermove', e => this.move(e));
    for (const t of ['pointerup', 'pointercancel']) el.addEventListener(t, e => this.up(e));
    el.addEventListener('wheel', e => this.wheel(e), { passive: false });
    el.addEventListener('auxclick', e => e.preventDefault());
    addEventListener('keydown', e => this.key(e, true));
    addEventListener('keyup', e => this.key(e, false));
    addEventListener('blur', () => { this.keys.clear(); this.shift = false; });
  }

  get dir() { const c = Math.cos(this.pitch); return [Math.sin(this.yaw) * c, Math.cos(this.yaw) * c, Math.sin(this.pitch)]; }
  get right() { return [Math.cos(this.yaw), -Math.sin(this.yaw), 0]; }

  view() {
    const far = V.len(V.sub(this.C, this.eye)) + this.R * 3, near = Math.max(Math.min(this.R * .01, this.dist * .05), far / 60000);
    return { eye: this.eye, dir: this.dir, fov: this.fov, near, far: Math.max(far, near * 10) };
  }

  setScene(b) { if (!b) return; this.C = [0, 1, 2].map(i => (b[0][i] + b[1][i]) / 2); this.R = Math.max(V.len(V.sub(b[1], b[0])) / 2, 1e-3); }

  static fit(center, radius, fov, aspect, az = -60, el = 20) { // the angle of the hub's own pictures
    const half = Math.min(fov / 2, Math.atan(Math.tan(fov / 2) * aspect)), d = radius / Math.sin(half) * 1.04, a = az * RAD, e = el * RAD;
    const eye = V.add(center, [Math.cos(e) * Math.cos(a), Math.cos(e) * Math.sin(a), Math.sin(e)], d), dir = V.norm(V.sub(center, eye));
    return { eye, dir, d };
  }

  frame(b, animate = true, keepAngle = true) {
    if (!b) return;
    const c = [0, 1, 2].map(i => (b[0][i] + b[1][i]) / 2), r = Math.max(V.len(V.sub(b[1], b[0])) / 2, 1e-3);
    let to;
    if (keepAngle) { const half = Math.min(this.fov / 2, Math.atan(Math.tan(this.fov / 2) * this.aspect())), d = r / Math.sin(half) * 1.04, at = this.fly ? this.fly.to : this, look = [Math.sin(at.yaw) * Math.cos(at.pitch), Math.cos(at.yaw) * Math.cos(at.pitch), Math.sin(at.pitch)]; to = { eye: V.add(c, look, -d), yaw: at.yaw, pitch: at.pitch, dist: d }; } // asked while it moves: the angle it was going to
    else { const f = Camera.fit(c, r, this.fov, this.aspect()); to = { eye: f.eye, yaw: Math.atan2(f.dir[0], f.dir[1]), pitch: Math.asin(f.dir[2]), dist: f.d }; }
    if (!animate) { Object.assign(this, to); this.fly = null; this.redraw(); return; }
    let turn = to.yaw - this.yaw; turn -= Math.round(turn / (2 * Math.PI)) * 2 * Math.PI;
    this.fly = { t0: performance.now(), from: { eye: this.eye, yaw: this.yaw, pitch: this.pitch, dist: this.dist }, to: { ...to, yaw: this.yaw + turn } };
    this.loop();
  }

  // One of the six straight views, around what the camera looks at; asked again from there: the opposite one.
  axis(yaw, pitch) {
    if (!this.enabled || this.drag || this.fly?.turn) return;
    const look = (y, p) => [Math.sin(y) * Math.cos(p), Math.cos(y) * Math.cos(p), Math.sin(p)];
    const o = this.fly ? this.fly.to : this, was = look(o.yaw, o.pitch); // asked while it frames: from where that ends
    if (V.dot(was, look(yaw, pitch)) > .99996) { if (pitch) pitch = -pitch; else yaw += Math.PI; }
    const at = V.add(o.eye, was, o.dist), near = V.len(V.sub(at, this.C)) < this.R * 1.5, to = { at: near ? at : this.C, dist: near ? o.dist : Math.max(V.len(V.sub(this.C, o.eye)), this.R * .04), pitch };
    let turn = yaw - this.yaw; turn -= Math.round(turn / (2 * Math.PI)) * 2 * Math.PI; to.yaw = this.yaw + turn; this.touched = true;
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) { this.fly = null; Object.assign(this, { yaw: to.yaw, pitch, dist: to.dist }); this.eye = V.add(to.at, this.dir, -to.dist); this.redraw(); return; }
    this.fly = { t0: performance.now(), turn: true, from: { at: V.add(this.eye, this.dir, this.dist), dist: this.dist, yaw: this.yaw, pitch: this.pitch }, to }; this.loop();
  }

  grab(e) { // a drag that began on the gizmo
    if (!this.enabled || this.drag) return;
    this.drag = { mode: 'orbit', id: e.pointerId, x: e.clientX, y: e.clientY, far: 0 }; this.fly = null;
    try { this.el.setPointerCapture(e.pointerId); } catch { /* synthetic pointer */ }
  }

  aspect() { return Math.max(this.el.clientWidth, 1) / Math.max(this.el.clientHeight, 1); }

  down(e) {
    if (!this.enabled || this.drag) return;
    const mode = e.button === 2 ? 'look' : e.button === 1 ? 'pan' : e.button === 0 && e.altKey ? 'orbit' : e.button === 0 ? 'pick' : null;
    if (!mode) return;
    e.preventDefault(); this.el.focus({ preventScroll: true });
    this.drag = { mode, id: e.pointerId, x: e.clientX, y: e.clientY, far: 0 };
    try { this.el.setPointerCapture(e.pointerId); } catch { /* synthetic pointer */ }
  }

  move(e) {
    const d = this.drag; if (!d || e.pointerId !== d.id) return;
    const locked = document.pointerLockElement === this.el;
    const dx = locked ? e.movementX : e.clientX - d.x, dy = locked ? e.movementY : e.clientY - d.y; d.x = e.clientX; d.y = e.clientY;
    if (!dx && !dy) return;
    d.far += Math.abs(dx) + Math.abs(dy);
    if (d.mode === 'pick') return;
    this.fly = null; this.touched = true;
    if (d.mode !== 'pan' && !locked && !d.asked && d.far > 6 && this.el.requestPointerLock) { // turn without hitting the edge of the screen
      d.asked = true; try { const p = this.el.requestPointerLock(); if (p && p.catch) p.catch(() => {}); } catch { /* not allowed: capture still works */ }
    }
    if (d.mode === 'look') this.turn(dx, dy);
    else if (d.mode === 'pan') {
      const k = 2 * Math.tan(this.fov / 2) * this.dist / Math.max(this.el.clientHeight, 1), up = V.cross(this.right, this.dir);
      this.eye = V.add(V.add(this.eye, this.right, -dx * k), up, dy * k);
    } else { const c = V.add(this.eye, this.dir, this.dist); this.turn(dx, dy); this.eye = V.add(c, this.dir, -this.dist); }
    this.redraw();
  }

  turn(dx, dy) { this.yaw += dx * .3 * RAD; this.pitch = Math.max(-TOP, Math.min(TOP, this.pitch - dy * .3 * RAD)); }

  up(e) {
    const d = this.drag; if (!d || e.pointerId !== d.id) return;
    this.drag = null;
    if (document.pointerLockElement === this.el) document.exitPointerLock();
    if (d.mode === 'pick' && d.far < 5 && this.onPick) { const r = this.el.getBoundingClientRect(); this.pickAt = [e.clientX, e.clientY]; this.onPick(this.ray(e.clientX - r.left, e.clientY - r.top), e.detail); }
  }

  ray(x, y) {
    const t = Math.tan(this.fov / 2), nx = (2 * x / this.el.clientWidth - 1) * t * this.aspect(), ny = (1 - 2 * y / this.el.clientHeight) * t, up = V.cross(this.right, this.dir);
    return { o: this.eye, d: V.norm(V.add(V.add(this.dir, this.right, nx), up, ny)) };
  }

  wheel(e) {
    if (!this.enabled) return;
    e.preventDefault(); this.fly = null; this.touched = true;
    const n = Math.max(-3, Math.min(3, (e.deltaMode ? e.deltaY * 33 : e.deltaY) / 100)), r = this.el.getBoundingClientRect(), ray = this.ray(e.clientX - r.left, e.clientY - r.top);
    const step = Math.max(this.dist, this.R * .04) * (n > 0 ? 1 - 1.12 ** n : 1 - 1 / 1.12 ** -n) * (e.shiftKey ? .3 : 1);
    this.eye = V.add(this.eye, ray.d, step); this.dist = Math.max(this.dist - step, this.R * .04); this.redraw();
  }

  key(e, on) {
    this.shift = e.shiftKey;
    if (on && (!this.enabled || e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName))) return;
    if (!KEYS[e.code]) return;
    if (on) { e.preventDefault(); if (!this.keys.has(e.code)) this.fly = null; this.keys.add(e.code); this.touched = true; this.loop(); } else this.keys.delete(e.code);
  }

  loop() {
    if (this.running) return;
    this.running = true; let last = performance.now();
    const tick = now => {
      const dt = Math.min((now - last) / 1000, .05); last = now; let more = false;
      if (this.fly) {
        const f = this.fly, k = Math.min((now - f.t0) / 220, 1), s = k * k * (3 - 2 * k), mix = (a, b) => a + (b - a) * s;
        const P = f.turn ? 'at' : 'eye', p = f.from[P].map((v, i) => mix(v, f.to[P][i])); this.yaw = mix(f.from.yaw, f.to.yaw); this.pitch = mix(f.from.pitch, f.to.pitch); this.dist = mix(f.from.dist, f.to.dist);
        this.eye = f.turn ? V.add(p, this.dir, -this.dist) : p; // a turn goes around the model, not through it
        if (k >= 1) this.fly = null; more = true;
      } else {
        const want = [0, 0, 0]; for (const c of this.keys) KEYS[c].forEach((v, i) => { want[i] += v; });
        const speed = Math.max(this.R * .15, Math.min(this.R * 10, this.dist)) * (this.shift ? .2 : 1), ease = 1 - Math.exp(-dt / .045), up = V.cross(this.right, this.dir);
        this.vel = this.vel.map((v, i) => v + (want[i] * speed - v) * ease);
        if (V.len(this.vel) > this.R * .02) { this.eye = V.add(V.add(V.add(this.eye, this.right, this.vel[0] * dt), this.dir, this.vel[1] * dt), up, this.vel[2] * dt); more = true; } else this.vel = [0, 0, 0];
        more = more || this.keys.size > 0;
      }
      this.redraw(true);
      if (more && this.enabled) requestAnimationFrame(tick); else { this.running = false; this.vel = [0, 0, 0]; }
    };
    requestAnimationFrame(tick);
  }
}
