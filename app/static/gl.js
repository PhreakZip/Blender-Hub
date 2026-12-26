// WebGL2 renderer of the Blender Hub app. No dependencies. Z up, like Blender.
// It draws on request only: a still model costs nothing.

export const M4 = {
  mul(a, b) {
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++)
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    return o;
  },
  persp(fovy, aspect, n, f) {
    const t = 1 / Math.tan(fovy / 2);
    return new Float32Array([t / aspect, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0]);
  },
  ortho(r, t, n, f) {
    return new Float32Array([1 / r, 0, 0, 0, 0, 1 / t, 0, 0, 0, 0, -2 / (f - n), 0, 0, 0, -(f + n) / (f - n), 1]);
  },
  look(eye, dir, up = [0, 0, 1]) { // dir = view direction
    const f = V.norm(dir), s = V.norm(V.cross(f, up)), u = V.cross(s, f);
    return new Float32Array([s[0], u[0], -f[0], 0, s[1], u[1], -f[1], 0, s[2], u[2], -f[2], 0,
      -V.dot(s, eye), -V.dot(u, eye), V.dot(f, eye), 1]);
  },
  point(m, p) {
    return [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13], m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]];
  },
  cof(m) { // cofactor matrix = normal matrix up to scale; right for non-uniform scale and mirrors
    const [a, b, c, , d, e, f, , g, h, i] = m;
    return new Float32Array([e * i - f * h, f * g - d * i, d * h - e * g, c * h - b * i, a * i - c * g, b * g - a * h, b * f - c * e, c * d - a * f, a * e - b * d]);
  },
  det(m) { return m[0] * (m[5] * m[10] - m[6] * m[9]) - m[4] * (m[1] * m[10] - m[2] * m[9]) + m[8] * (m[1] * m[6] - m[2] * m[5]); },
};
export const V = {
  add: (a, b, s = 1) => [a[0] + b[0] * s, a[1] + b[1] * s, a[2] + b[2] * s],
  sub: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
  dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  len: a => Math.hypot(a[0], a[1], a[2]),
  norm(a) { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; },
};

// One material = these inputs. Each is a constant, an image or the colour attribute (live_export.py: _Mat).
const LEAVES = ['BA', 'BB', 'BF', 'EA', 'EB', 'EF', 'ME', 'RO', 'AL', 'NO', 'CO'];
const SHADOW = LEAVES.length, SCRATCH = LEAVES.length + 1; // texture units after the material's own
const OPS = { mix: 0, multiply: 1, add: 2, screen: 3, overlay: 4, subtract: 5, lighten: 6, darken: 7 };

const leafSrc = n => `
uniform int k${n}; uniform vec4 c${n}; uniform sampler2D t${n}; uniform vec4 x${n}; uniform vec2 r${n}; uniform ivec3 h${n};
vec4 leaf${n}(){
  if(k${n}==0) return c${n};
  vec4 v;
  if(k${n}==1){
    vec2 p=vUv*x${n}.zw; p=vec2(p.x*r${n}.x-p.y*r${n}.y, p.x*r${n}.y+p.y*r${n}.x)+x${n}.xy;
    if(h${n}.y==1 && (p.x<0.||p.y<0.||p.x>1.||p.y>1.)) v=vec4(0); else v=texture(t${n},p);
  } else v=vec4(toLin(vCol.rgb),vCol.a);
  if(h${n}.x==1) v=vec4(v.rrr,1); else if(h${n}.x==2) v=vec4(v.ggg,1); else if(h${n}.x==3) v=vec4(v.bbb,1); else if(h${n}.x==4) v=vec4(v.aaa,1);
  if(h${n}.z==1) v=vec4(1.-v.rgb,1);
  return v;
}`;

const VS = `#version 300 es
layout(location=0) in vec3 p; layout(location=1) in vec3 n; layout(location=2) in vec2 uv; layout(location=3) in vec4 c;
uniform mat4 uM, uVP, uSh; uniform mat3 uN; uniform float uPull;
out vec3 vP, vN; out vec2 vUv; out vec4 vCol, vSh;
void main(){
  vec4 w=uM*vec4(p,1); vP=w.xyz; vN=uN*n; vUv=uv; vCol=c; vSh=uSh*w;
  gl_Position=uVP*w; gl_Position.z-=uPull*gl_Position.w;
}`;

const FS = `#version 300 es
precision highp float; precision highp int; precision highp sampler2DShadow;
in vec3 vP, vN; in vec2 vUv; in vec4 vCol, vSh; out vec4 o;
uniform int uMode, uBop, uEop, uFlags; uniform vec3 uEye, uFwd, uTint; uniform float uEs, uFlip, uNs, uPass, uShade, uTexel, uTintA;
uniform sampler2DShadow tSh; uniform vec4 uLine;
vec3 toLin(vec3 c){ return mix(c/12.92, pow((c+.055)/1.055,vec3(2.4)), step(.04045,c)); }
vec3 toS(vec3 c){ c=clamp(c,0.,1.); return mix(c*12.92, 1.055*pow(c,vec3(1./2.4))-.055, step(.0031308,c)); }
${LEAVES.map(leafSrc).join('')}
vec3 blend(int op, vec3 a, vec3 b, float f){
  vec3 r;
  if(op==0) r=b; else if(op==1) r=a*b; else if(op==2) return a+b*f; else if(op==3) r=1.-(1.-a)*(1.-b);
  else if(op==4) r=mix(2.*a*b, 1.-2.*(1.-a)*(1.-b), step(.5,a)); else if(op==5) return a-b*f; else if(op==6) r=max(a,b); else r=min(a,b);
  return mix(a,r,f);
}
float shadow(vec3 n, vec3 l){
  vec3 q=vSh.xyz*.5+.5; if(q.z>1.||q.x<0.||q.y<0.||q.x>1.||q.y>1.) return 1.;
  float s=0., b=.0006+.0022*(1.-max(dot(n,l),0.));
  for(int i=-1;i<=1;i++) for(int j=-1;j<=1;j++) s+=texture(tSh, vec3(q.xy+vec2(i,j)*uTexel, q.z-b));
  return s/9.;
}
vec3 brdf(vec3 n, vec3 v, vec3 l, vec3 alb, vec3 f0, float met, float rgh){
  float nl=max(dot(n,l),0.); if(nl<=0.) return vec3(0);
  vec3 h=normalize(v+l); float nv=max(dot(n,v),1e-3), nh=max(dot(n,h),0.), vh=max(dot(v,h),0.), a=max(rgh*rgh,.002), a2=a*a;
  float d=nh*nh*(a2-1.)+1.; float D=a2/(3.14159265*d*d);
  float G=.5/(nl*sqrt(nv*nv*(1.-a2)+a2)+nv*sqrt(nl*nl*(1.-a2)+a2));
  vec3 F=f0+(1.-f0)*pow(1.-vh,5.);
  return ((1.-F)*(1.-met)*alb/3.14159265+D*G*F)*nl;
}
void main(){
  if(uMode==9){ o=uLine; return; }
  vec3 n=normalize(vN)*uFlip; bool back=!gl_FrontFacing; if(back) n=-n;
  vec3 v=normalize(uEye-vP);
  float cam=dot(n,v);
  if(uMode==8){ if((uFlags&2)!=0 && leafAL().r<.5) discard; o=vec4(1); return; }
  float al=(uFlags&2)!=0 ? clamp(leafAL().r,0.,1.) : 1.;
  if(uMode==0||uMode>=3){ if(uPass<.5){ if(al<.99) discard; al=1.; } else { if(al>=.99||al<.004) discard; } }
  else al=1.;
  vec3 col;
  if(uMode==1||uMode==2){ // no texture: the shape alone
    // three soft lights fixed to the camera (like a studio matcap) plus darkening where the surface turns away fast
    vec3 r=normalize(cross(uFwd,vec3(0,0,1))+vec3(1e-5,0,0)), up=cross(r,uFwd);
    float a=max(dot(n,normalize(-uFwd*.6-r*.55+up*.75)),0.), b=max(dot(n,normalize(-uFwd*.35+r*.9-up*.1)),0.), c2=max(dot(n,normalize(-uFwd*.2-up)),0.);
    float crv=clamp(length(fwidth(n))*1.1,0.,1.);
    col=(vec3(1.,.97,.92)*a*.62+vec3(.62,.72,.9)*b*.16+vec3(.5)*c2*.05+.035)*(uMode==1?.92:.085)*(1.-.35*crv);
  } else {
    vec3 base=leafBA().rgb; if((uFlags&4)!=0) base=toLin(vCol.rgb);
    if(uBop>=0) base=blend(uBop,base,leafBB().rgb,clamp(leafBF().r,0.,1.));
    vec3 em=vec3(0); if((uFlags&1)!=0){ em=leafEA().rgb; if(uEop>=0) em=blend(uEop,em,leafEB().rgb,clamp(leafEF().r,0.,1.)); em=max(em,0.)*uEs; base*=1.-clamp(leafCO().r,0.,1.); } // a glow mixed over a surface hides it
    if(uMode==0){ float k=clamp(cam*.5+.5,0.,1.); float top=.5+.5*n.z; col=(uFlags&8)!=0 ? base : (base*.985+.015)*(.5+.42*k*k+.12*top); if((uFlags&1)!=0) col=max(col,em/max(1.,max(em.r,max(em.g,em.b)))); }
    else if(uMode==4){ col=base*.05*(.4+.6*max(cam,0.))+em; }
    else {
      float met=clamp(leafME().r,0.,1.), rgh=clamp(leafRO().r,0.,1.);
      if((uFlags&16)!=0){ // tangent-space normal map, tangents from the screen derivatives
        vec3 nm=leafNO().rgb*2.-1.; nm.xy*=uNs; vec3 dx=dFdx(vP), dy=dFdy(vP); vec2 ux=dFdx(vUv), uy=dFdy(vUv); float dt=ux.x*uy.y-ux.y*uy.x;
        if(abs(dt)>1e-12){ vec3 T=normalize((dx*uy.y-dy*ux.y)*sign(dt)), Bt=(dy*ux.x-dx*uy.x)*sign(dt); T=normalize(T-n*dot(n,T)); vec3 B=cross(n,T); if(dot(B,Bt)<0.) B=-B; n=normalize(T*nm.x+B*nm.y+n*max(nm.z,.001)); }
      }
      vec3 f0=mix(vec3(.04),base,met); vec3 L1=vec3(.4393,-.6275,.6428), L2=vec3(-.5198,.7424,.4226), W=vec3(.25,.26,.28);
      // the same light as the hub's rendered sheets: key sun 4, fill sun 1, grey world, Standard view transform
      col=brdf(n,v,L1,base,f0,met,rgh)*4.*mix(1.,shadow(n,L1),uShade)+brdf(n,v,L2,base,f0,met,rgh);
      float nv=max(dot(n,v),0.); vec4 r=rgh*vec4(-1,-.0275,-.572,.022)+vec4(1,.0425,1.04,-.04); float a004=min(r.x*r.x,exp2(-9.28*nv))*r.x+r.y;
      vec2 ab=vec2(-1.04,1.04)*a004+r.zw; col+=W*(base*(1.-met)+f0*ab.x+ab.y)+em;
    }
  }
  col=mix(col,uTint,uTintA*(.35+.65*(1.-max(cam,0.))));
  o=vec4(toS(col),al);
}`;

// The floor: one triangle over the whole view, the plane Z=0 is found per pixel. Its depth is clamped, so the near and far
// planes, which are tight around the model, never cut it; and it always loses to a face that lies exactly on it.
const GRID_VS = `#version 300 es
uniform vec3 uFwd, uRight, uUp; uniform vec2 uTan; out vec3 vD;
void main(){ vec2 p=vec2(gl_VertexID==1?3.:-1., gl_VertexID==2?3.:-1.); vD=uFwd+uRight*p.x*uTan.x+uUp*p.y*uTan.y; gl_Position=vec4(p,0,1); }`;
const GRID_FS = `#version 300 es
precision highp float;
in vec3 vD; out vec4 o; uniform vec3 uEye; uniform vec2 uOff, uNF; uniform float uS, uW, uAx; uniform vec4 uCol;
void main(){
  float t=-uEye.z/vD.z; vec2 q=vD.xy*t; // vD is one unit deep, so t is the depth in the view
  vec2 d=vec2(length(vec2(dFdx(q.x),dFdy(q.x))),length(vec2(dFdx(q.y),dFdy(q.y)))); float ft=fwidth(t);
  if(!(t>0.)||!(t<uS*1e6)) discard;
  float a=0., s=uS;
  for(int i=0;i<5;i++){ // each spacing fades in before it can be seen as a line of its own: nothing pops while zooming
    vec2 m=abs(fract((q+uOff)/s+.5)-.5)*s/d, c=clamp(.5*uW+.5-m,0.,1.)*smoothstep(4.,40.,s/d/uW); a=max(a,max(c.x,c.y)); s*=10.;
  }
  float fade=1.-pow(1.-abs(normalize(vD).z),4.);
  vec4 c=vec4(uCol.rgb,uCol.a*a); vec2 x=clamp(.65*uW+.5-abs(uEye.yx+q.yx)/d.yx,0.,1.)*uAx; // the X axis is where y is 0
  if(x.x>0.) c=vec4(.784,.196,.275,max(c.a,x.x)); if(x.y>x.x) c=vec4(.435,.643,.110,max(c.a,x.y)); c.a*=fade; // its own colour to the edge, not one mixed with the white of the grid
  if(!(c.a>.002)) discard;
  float z=t*1.0015+1.5*ft, n=uNF.x, f=uNF.y; gl_FragDepth=clamp(.5+.5*((f+n)/(f-n)-2.*f*n/((f-n)*z)),0.,1.);
  o=c;
}`;

const compile = (gl, t, s) => {
  const x = gl.createShader(t); gl.shaderSource(x, s); gl.compileShader(x);
  if (!gl.getShaderParameter(x, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(x));
  return x;
};
const toS = c => c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055;

export class Renderer {
  constructor(canvas, loadBlob, onReady) {
    this.canvas = canvas; this.loadBlob = loadBlob; this.onReady = onReady;
    this.failed = new Map();
    canvas.addEventListener('webglcontextlost', e => e.preventDefault());
    canvas.addEventListener('webglcontextrestored', () => { this.init(); this.onReady(); });
    this.init();
  }

  init() {
    const gl = this.gl = this.canvas.getContext('webgl2', { antialias: true, alpha: false, powerPreference: 'low-power', preserveDrawingBuffer: false });
    if (!gl) throw new Error('WebGL2');
    this.geo = new Map(); this.tex = new Map(); this.waits = new Set(); this.want = new Set();
    const link = (vs, fs) => {
      const p = gl.createProgram(), u = {}; gl.attachShader(p, compile(gl, gl.VERTEX_SHADER, vs)); gl.attachShader(p, compile(gl, gl.FRAGMENT_SHADER, fs)); gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p));
      for (let i = 0, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i < n; i++) { const a = gl.getActiveUniform(p, i); u[a.name] = gl.getUniformLocation(p, a.name); }
      return [p, u];
    };
    [this.gridProg, this.gu] = link(GRID_VS, GRID_FS);
    const [p, u] = link(VS, FS); this.prog = p; this.u = u;
    gl.useProgram(p);
    LEAVES.forEach((n, i) => gl.uniform1i(this.u['t' + n], i)); gl.uniform1i(this.u.tSh, SHADOW);
    this.white = this.solid([255, 255, 255, 255]);
    this.missing = this.checker();
    // every sampler needs a texture of its own kind bound, used or not: otherwise WebGL drops the draw call
    LEAVES.forEach((_, i) => { gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, this.white.t); });
    this.shNone = this.depth(1); this.shSize = 2048; this.shTex = this.depth(this.shSize);
    this.shFb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, this.shFb);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, this.shTex, 0); gl.drawBuffers([gl.NONE]); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    this.aniso = gl.getExtension('EXT_texture_filter_anisotropic');
    this.shadowOf = null;
  }

  depth(size) {
    const gl = this.gl, t = gl.createTexture(); gl.activeTexture(gl.TEXTURE0 + SHADOW); gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, size, size);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    return t;
  }

  solid(rgba) { const gl = this.gl, t = gl.createTexture(); gl.activeTexture(gl.TEXTURE0 + SCRATCH); gl.bindTexture(gl.TEXTURE_2D, t); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(rgba)); return { t }; }

  checker() { // an image Blender could not find either: loud on purpose
    const gl = this.gl, t = gl.createTexture(), d = new Uint8Array(8 * 8 * 4);
    for (let i = 0; i < 64; i++) d.set(((i & 7) >> 2 ^ i >> 5) & 1 ? [255, 0, 200, 255] : [40, 0, 32, 255], i * 4);
    gl.activeTexture(gl.TEXTURE0 + SCRATCH); gl.bindTexture(gl.TEXTURE_2D, t); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 8, 8, 0, gl.RGBA, gl.UNSIGNED_BYTE, d);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    return { t };
  }

  retry(id) { const f = this.failed.get(id); return !f || performance.now() - f > 4000; }

  geometry(id) {
    const hit = this.geo.get(id);
    if (hit !== undefined) { if (hit) hit.used = performance.now(); return hit; }
    if (!this.retry(id)) return null;
    this.geo.set(id, null);
    this.loadBlob(id).then(buf => { this.geo.set(id, this.upload(buf)); this.failed.delete(id); this.onReady(); })
      .catch(() => { this.geo.delete(id); this.failed.set(id, performance.now()); setTimeout(() => this.onReady(), 4200); });
    return null;
  }

  upload(buf) {
    const gl = this.gl, dv = new DataView(buf), n = dv.getUint32(4, true), h = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, n)));
    let at = 8 + n;
    const vb = gl.createBuffer(), ib = gl.createBuffer(), eb = gl.createBuffer();
    const attribs = () => {
      gl.bindBuffer(gl.ARRAY_BUFFER, vb);
      [[0, 3, gl.FLOAT, false, 0], [1, 4, gl.SHORT, true, 12], [2, 2, gl.FLOAT, false, 20], [3, 4, gl.UNSIGNED_BYTE, true, 28]].forEach(([l, s, t, z, o]) => { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, s, t, z, 32, o); });
    };
    const vao = gl.createVertexArray(), evao = gl.createVertexArray();
    gl.bindVertexArray(vao); gl.bindBuffer(gl.ARRAY_BUFFER, vb); gl.bufferData(gl.ARRAY_BUFFER, new Uint8Array(buf, at, h.nv * 32), gl.STATIC_DRAW); at += h.nv * 32; attribs();
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint8Array(buf, at, h.nt * 12), gl.STATIC_DRAW); at += h.nt * 12;
    gl.bindVertexArray(evao); attribs(); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, eb); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint8Array(buf, at, h.ne * 8), gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    return { ...h, vao, evao, bufs: [vb, ib, eb], bytes: buf.byteLength, used: performance.now() };
  }

  texture(leaf) {
    if (!leaf.tex) return this.missing;
    const key = leaf.tex + (leaf.lin ? 'L' : 'S');
    const hit = this.tex.get(key);
    if (hit) { hit.used = performance.now(); return hit; }
    this.want.add(key); if (hit === null) this.waits.add(key);
    if (hit === null || !this.retry(key)) return this.white;
    this.tex.set(key, null); this.waits.add(key);
    this.loadBlob(leaf.tex).then(b => this.uploadImage(b, leaf.lin)).then(t => { this.tex.set(key, t); this.failed.delete(key); this.onReady(); })
      .catch(() => { this.tex.delete(key); this.failed.set(key, performance.now()); setTimeout(() => this.onReady(), 4200); });
    return this.white;
  }

  async uploadImage(buf, lin) {
    const gl = this.gl, u8 = new Uint8Array(buf); let w, h, src;
    if (u8[0] === 66 && u8[1] === 72 && u8[2] === 73 && u8[3] === 49) { // BHI1: raw rows, bottom up (already WebGL's order)
      const dv = new DataView(buf); w = dv.getUint32(4, true); h = dv.getUint32(8, true); src = new Uint8Array(buf, 12, w * h * 4);
    } else {
      src = await createImageBitmap(new Blob([buf]), { imageOrientation: 'flipY', premultiplyAlpha: 'none', colorSpaceConversion: 'none' }); w = src.width; h = src.height;
    }
    const t = gl.createTexture(); gl.activeTexture(gl.TEXTURE0 + SCRATCH); gl.bindTexture(gl.TEXTURE_2D, t);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.texStorage2D(gl.TEXTURE_2D, Math.floor(Math.log2(Math.max(w, h))) + 1, lin ? gl.RGBA8 : gl.SRGB8_ALPHA8, w, h);
    if (src instanceof Uint8Array) gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, src);
    else { gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, src); src.close(); }
    gl.generateMipmap(gl.TEXTURE_2D);
    if (this.aniso) gl.texParameterf(gl.TEXTURE_2D, this.aniso.TEXTURE_MAX_ANISOTROPY_EXT, 8);
    return { t, w, h, bytes: w * h * 5.4, used: performance.now() };
  }

  // Frees what no model on the bench refers to (old versions) and, when it is a lot, what was not drawn lately
  // (the server gives it again in a moment). `keep`: ids of every current model.
  sweep(keep, limit = 400e6) {
    const gl = this.gl, id = k => k[0] === 't' ? k.slice(0, -1) : k; let total = 0, freed = false; const all = [], t0 = performance.now();
    for (const [k, g] of this.geo) if (g) { total += g.bytes; all.push([g.used, k, this.geo, g]); }
    for (const [k, t] of this.tex) if (t) { total += t.bytes; all.push([t.used, k, this.tex, t]); }
    for (const [used, k, map, x] of all.sort((a, b) => a[0] - b[0])) {
      if (keep.has(id(k)) ? total < limit || used > t0 - 20000 : used > t0 - 1500) continue;
      map.delete(k); freed = true; total -= x.bytes;
      if (x.t) gl.deleteTexture(x.t); else { x.bufs.forEach(b => gl.deleteBuffer(b)); gl.deleteVertexArray(x.vao); gl.deleteVertexArray(x.evao); }
    }
    if (freed) gl.finish(); // the video card gets it back only when it is told, and a still page tells it nothing
    return total;
  }

  setLeaf(n, i, L, dflt) {
    const gl = this.gl, u = this.u;
    if (!L) L = { c: dflt };
    const kind = L.c ? 0 : L.vc !== undefined ? 2 : 1;
    gl.uniform1i(u['k' + n], kind);
    if (kind === 0) { gl.uniform4fv(u['c' + n], L.c); return; }
    gl.uniform3i(u['h' + n], { r: 1, g: 2, b: 3, a: 4 }[L.ch] || 0, L.ext === 'clip' ? 1 : 0, L.inv ? 1 : 0);
    if (kind === 1) {
      const xf = L.xf || [0, 0, 0, 1, 1];
      gl.uniform4f(u['x' + n], xf[0], xf[1], xf[3], xf[4]); gl.uniform2f(u['r' + n], Math.cos(xf[2]), Math.sin(xf[2]));
      const t = this.texture(L);
      gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, t.t);
      if (t.w) {
        const wrap = L.ext === 'mirror' ? gl.MIRRORED_REPEAT : L.ext ? gl.CLAMP_TO_EDGE : gl.REPEAT;
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, L.near ? gl.NEAREST : gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      }
    }
  }

  setMaterial(m, g, mode, unlit) {
    const gl = this.gl, u = this.u;
    const base = m.base || { a: { c: [.8, .8, .8, 1] } }, leaves = [base.a, base.b, base.f].filter(Boolean);
    // colour painted on the vertices with a material that never reads it: show it, as Blender's solid view can
    const auto = mode === 0 && g.col && leaves.length === 1 && base.a.c;
    let f = 0;
    if (m.emit) f |= 1; if (m.alpha) f |= 2; if (auto) f |= 4; if (unlit) f |= 8; if (m.normal && g.uv) f |= 16;
    gl.uniform1i(u.uFlags, f);
    gl.uniform1i(u.uBop, base.b ? OPS[base.op] : -1);
    const W = [1, 1, 1, 1];
    this.setLeaf('BA', 0, base.a, W); this.setLeaf('BB', 1, base.b, W); this.setLeaf('BF', 2, base.f, W);
    const e = m.emit;
    gl.uniform1i(u.uEop, e && e.b ? OPS[e.op] : -1); gl.uniform1f(u.uEs, e ? e.s : 0);
    this.setLeaf('EA', 3, e && e.a, [0, 0, 0, 1]); this.setLeaf('EB', 4, e && e.b, W); this.setLeaf('EF', 5, e && e.f, W);
    this.setLeaf('ME', 6, m.metal, [0, 0, 0, 1]); this.setLeaf('RO', 7, m.rough, [.5, .5, .5, 1]); this.setLeaf('AL', 8, m.alpha, W);
    this.setLeaf('NO', 9, m.normal, [.5, .5, 1, 1]); gl.uniform1f(u.uNs, m.normal ? m.normal.s : 1);
    this.setLeaf('CO', 10, m.cover, [0, 0, 0, 1]);
  }

  /* model: {nodes, mats, key}; view: {eye, dir, fov, near, far}; opt: {mode, unlit, through, hidden, only, tint, selected, bg, w, h, grid}
     Returns true when everything it needed was there (false: still loading, will call onReady). */
  draw(model, view, opt) {
    const gl = this.gl, u = this.u, w = opt.w, h = opt.h, { mode } = opt;
    if (gl.isContextLost()) return false;
    if (this.canvas.width !== w || this.canvas.height !== h) { this.canvas.width = w; this.canvas.height = h; }
    let ready = true; this.waits = new Set(); this.want = new Set(); // the pictures on their way; all that this model lacks, also what could not be loaded
    const items = [];
    for (const n of model.nodes) {
      if (opt.hidden && opt.hidden.has(n.id) || opt.only && !opt.only.has(n.id)) continue;
      if (mode === 3 && n.norender) continue;
      const g = n.g && this.geometry(n.g);
      if (n.g && !g) { ready = false; this.want.add(n.g); continue; }
      if (g) items.push({ n, g, det: M4.det(n.m) });
    }
    gl.useProgram(this.prog); gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.disable(gl.BLEND); gl.depthMask(true);
    const bb = opt.bounds, R = bb ? Math.max(V.len(V.sub(bb[1], bb[0])) / 2, 1e-4) : 1, C = bb ? [0, 1, 2].map(i => (bb[0][i] + bb[1][i]) / 2) : [0, 0, 0];
    const L = [.4393, -.6275, .6428], sh = M4.mul(M4.ortho(R, R, 0, 4 * R), M4.look(V.add(C, L, 2 * R), [-L[0], -L[1], -L[2]]));
    if (mode === 3) this.shadows(items, model, sh, [model.key, ready, items.length, C, R].join());
    gl.activeTexture(gl.TEXTURE0 + SHADOW); gl.bindTexture(gl.TEXTURE_2D, this.shTex);
    gl.viewport(0, 0, w, h); const bg = opt.bg; gl.clearColor(bg[0], bg[1], bg[2], 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const VP = M4.mul(M4.persp(view.fov, w / h, view.near, view.far), M4.look(view.eye, view.dir));
    gl.uniformMatrix4fv(u.uVP, false, VP); gl.uniformMatrix4fv(u.uSh, false, sh); gl.uniform3fv(u.uEye, view.eye); gl.uniform3fv(u.uFwd, view.dir); gl.uniform1f(u.uShade, 1); gl.uniform1f(u.uTexel, 1 / this.shSize); gl.uniform1f(u.uPull, 0);
    const passes = mode === 2 ? [0] : [0, 1];
    const lines = [];
    for (const pass of passes) {
      if (pass) {
        if (!items.some(x => x.clear)) break;
        gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false);
        items.sort((a, b) => V.len(V.sub(b.n.m.slice(12, 15), view.eye)) - V.len(V.sub(a.n.m.slice(12, 15), view.eye)));
      }
      gl.uniform1f(u.uPass, pass);
      for (const it of items) {
        const { n, g } = it;
        if (n.disp === 'wire') { if (!pass) lines.push([it, [.86, .66, .28, 1]]); continue; }
        if (mode === 2 && !pass) lines.push([it, [.80, .79, .76, 1]]);
        if (mode === 2 && opt.through || !g.nt) continue;
        gl.uniformMatrix4fv(u.uM, false, n.m); gl.uniformMatrix3fv(u.uN, false, M4.cof(n.m)); gl.uniform1f(u.uFlip, it.det < 0 ? -1 : 1);
        gl.frontFace(it.det < 0 ? gl.CW : gl.CCW);
        const t = opt.tint && opt.tint(n.id); gl.uniform1f(u.uTintA, t ? t[3] : 0); if (t) gl.uniform3f(u.uTint, t[0], t[1], t[2]);
        gl.uniform1i(u.uMode, mode); gl.bindVertexArray(g.vao);
        if (mode === 2) { gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1, 1); }
        for (const [slot, start, count] of g.groups) {
          const m = model.mats[n.mats[Math.min(slot, n.mats.length - 1)]] || {};
          if (m.alpha) it.clear = true; else if (pass) continue;
          if (mode !== 1 && mode !== 2) this.setMaterial(m, g, mode, opt.unlit);
          if (m.cull && (mode === 0 || mode === 3)) gl.enable(gl.CULL_FACE); else gl.disable(gl.CULL_FACE);
          gl.drawElements(gl.TRIANGLES, count, gl.UNSIGNED_INT, start * 4);
        }
        gl.disable(gl.POLYGON_OFFSET_FILL);
      }
      if (!pass && opt.grid) this.floor(view, opt); // before what is see-through, so that glass is in front of it
    }
    gl.disable(gl.BLEND); gl.depthMask(true); gl.disable(gl.CULL_FACE);
    if (opt.selected) for (const it of items) if (opt.selected === it.n.id) lines.push([it, [.95, .757, .306, .3]]);
    gl.uniform1i(u.uMode, 9); gl.uniform1f(u.uTintA, 0); gl.uniform1f(u.uPull, .00004); gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    for (const [{ n, g }, c] of lines) { gl.uniformMatrix4fv(u.uM, false, n.m); gl.uniform4fv(u.uLine, c); gl.bindVertexArray(g.evao); gl.drawElements(gl.LINES, g.ne * 2, gl.UNSIGNED_INT, 0); }
    gl.bindVertexArray(null); gl.disable(gl.BLEND);
    return ready && !this.waits.size;
  }

  // The plane Z=0 with its X and Y axes. grid: {px: device pixels per CSS pixel, dist: how far the camera looks, line: rgba, axis: alpha}
  floor(view, { w, h, grid }) {
    const gl = this.gl, u = this.gu, { eye, dir } = view, T = Math.tan(view.fov / 2), r = V.norm(V.cross(dir, [0, 0, 1])), up = V.cross(r, dir);
    const step = 10 ** Math.floor(Math.log10(4 * Math.max(Math.abs(eye[2]), grid.dist * .05, 1e-6) * 2 * T * grid.px / h)), far = step * 1e4;
    gl.useProgram(this.gridProg); gl.bindVertexArray(null); gl.disable(gl.CULL_FACE); gl.depthMask(false); gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.uniform3fv(u.uFwd, dir); gl.uniform3fv(u.uRight, r); gl.uniform3fv(u.uUp, up); gl.uniform2f(u.uTan, T * w / h, T); gl.uniform3fv(u.uEye, eye); gl.uniform2f(u.uNF, view.near, view.far);
    gl.uniform2f(u.uOff, eye[0] % far, eye[1] % far); gl.uniform1f(u.uS, step); gl.uniform1f(u.uW, grid.px); gl.uniform4fv(u.uCol, grid.line); gl.uniform1f(u.uAx, grid.axis);
    gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.BLEND); gl.depthMask(true); gl.useProgram(this.prog);
  }

  // Which node is under a pixel: every node in a flat colour, one pixel read back, then the caller redraws.
  pick(model, view, opt, x, y) {
    const gl = this.gl, u = this.u; if (gl.isContextLost()) return null;
    const list = model.nodes.filter(n => n.g && this.geo.get(n.g) && !(opt.hidden && opt.hidden.has(n.id)) && !(opt.only && !opt.only.has(n.id)) && n.disp !== 'wire');
    gl.useProgram(this.prog); gl.disable(gl.BLEND); gl.disable(gl.CULL_FACE); gl.enable(gl.DEPTH_TEST); gl.depthMask(true); gl.viewport(0, 0, opt.w, opt.h); gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.uniformMatrix4fv(u.uVP, false, M4.mul(M4.persp(view.fov, opt.w / opt.h, view.near, view.far), M4.look(view.eye, view.dir))); gl.uniform1i(u.uMode, 9); gl.uniform1f(u.uPull, 0);
    list.forEach((n, i) => { const g = this.geo.get(n.g), k = i + 1; gl.uniformMatrix4fv(u.uM, false, n.m); gl.uniform4f(u.uLine, (k & 255) / 255, (k >> 8 & 255) / 255, (k >> 16) / 255, 1); gl.bindVertexArray(g.vao); gl.drawElements(gl.TRIANGLES, g.nt * 3, gl.UNSIGNED_INT, 0); });
    gl.bindVertexArray(null); const px = new Uint8Array(4); gl.readPixels(Math.round(x), Math.round(opt.h - y), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    const k = px[0] + px[1] * 256 + px[2] * 65536; return k ? list[k - 1]?.id ?? null : null;
  }

  shadows(items, model, sh, key) {
    if (this.shadowOf === key) return;
    this.shadowOf = key;
    const gl = this.gl, u = this.u;
    gl.activeTexture(gl.TEXTURE0 + SHADOW); gl.bindTexture(gl.TEXTURE_2D, this.shNone); // not the one being written
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.shFb); gl.viewport(0, 0, this.shSize, this.shSize); gl.clear(gl.DEPTH_BUFFER_BIT);
    gl.uniformMatrix4fv(u.uVP, false, sh); gl.uniform1i(u.uMode, 8); gl.uniform1f(u.uPull, 0); gl.disable(gl.CULL_FACE); gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1.5, 2);
    for (const { n, g } of items) {
      if (n.disp === 'wire' || !g.nt) continue;
      gl.uniformMatrix4fv(u.uM, false, n.m); gl.bindVertexArray(g.vao);
      for (const [slot, start, count] of g.groups) { this.setMaterial(model.mats[n.mats[Math.min(slot, n.mats.length - 1)]] || {}, g, 3, false); gl.drawElements(gl.TRIANGLES, count, gl.UNSIGNED_INT, start * 4); }
    }
    gl.disable(gl.POLYGON_OFFSET_FILL); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  }
}

export const srgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
export { toS };

// World bounds of the nodes (from each geometry's own box, so nothing has to be downloaded twice).
export function bounds(nodes, geo, skip) {
  const lo = [1e18, 1e18, 1e18], hi = [-1e18, -1e18, -1e18]; let any = false;
  for (const n of nodes) {
    const g = n.g && geo.get(n.g); if (!g || skip && skip(n)) continue;
    for (let i = 0; i < 8; i++) { const p = M4.point(n.m, [g.bbox[i & 1][0], g.bbox[i >> 1 & 1][1], g.bbox[i >> 2 & 1][2]]); for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], p[k]); hi[k] = Math.max(hi[k], p[k]); } any = true; }
  }
  return any ? [lo, hi] : null;
}

// What a view of the model should show: neither guides in wire nor a floor that dwarfs what stands on it.
export function subject(nodes, geo) {
  const size = b => Math.hypot(...b[1].map((v, i) => v - b[0][i])), join = (a, b) => a ? [a[0].map((v, i) => Math.min(v, b[0][i])), a[1].map((v, i) => Math.max(v, b[1][i]))] : b;
  let rest = null; const flat = [];
  for (const n of nodes) {
    const b = n.disp !== 'wire' && bounds([n], geo); if (!b) continue;
    if (b[1][2] - b[0][2] <= .02 * Math.max(b[1][0] - b[0][0], b[1][1] - b[0][1])) flat.push(b); else rest = join(rest, b);
  }
  const most = rest ? 4 * size(rest) : Infinity;
  for (const b of flat) if (size(b) <= most) rest = join(rest, b);
  return rest || bounds(nodes, geo);
}
