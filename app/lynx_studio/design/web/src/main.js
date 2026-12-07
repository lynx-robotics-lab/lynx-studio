// Lynx Studio, Design workspace: a sensor rig on a vehicle, its fields of view and its blind spots, in four views.
// Grown from the rig_design L200 viewer (coverage: GPU cube depth maps, an approximation of the rigsim_core evaluator).
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { TransformControls } from 'three/examples/jsm/controls/TransformControls.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { FRAG, VERT } from './shader.js';

const D = window.RIGDATA, $ = (id) => document.getElementById(id), deg = Math.PI / 180;
const ORIGIN = new THREE.Vector3(1.2, 0, 0);                 // truck centre (ring / wall reference)
const CAM_COL = [0xff5964, 0xffc93c, 0x6bd968, 0x35d0ba, 0x4aa3ff, 0xc77dff];
const CAM_ORDER = ['cam_FL', 'cam_F', 'cam_FR', 'cam_BL', 'cam_B', 'cam_BR'];
const MODEL_COL = { pandar40p: 0x353b45, mid360: 0xe8731a, zed2i_4mm: 0x20242a, oak_d_s2_poe: 0xd5dae0, vn200: 0x2e8b57 };
const b64 = (s) => { const t = atob(s), u = new Uint8Array(t.length); for (let i = 0; i < t.length; i++) u[i] = t.charCodeAt(i); return u.buffer; };
const geomOf = (m) => { const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(b64(m.v)), 3)); g.setIndex(new THREE.BufferAttribute(new Uint32Array(b64(m.f)), 1)); g.computeVertexNormals(); return g; };

// ---------- renderer / scene ----------
const view = $('main'), renderer = new THREE.WebGLRenderer({ antialias: true, canvas: $('gl') });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2)); renderer.autoClear = false;
if (!renderer.extensions.has('EXT_color_buffer_float')) console.warn('EXT_color_buffer_float missing: shadows may fail');
const scene = new THREE.Scene(); const SKY = new THREE.Color(0xb9cfe6), BG = new THREE.Color(0x0b0b0c); scene.background = BG;   // camera pictures keep a sky; the views take the theme
scene.add(new THREE.HemisphereLight(0xffffff, 0x667077, 1.3)); const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(-6, -8, 14); scene.add(sun);
const camMain = new THREE.PerspectiveCamera(50, 1, 0.1, 500); camMain.up.set(0, 0, 1); camMain.position.set(-11, -12, 8); camMain.layers.enable(1); camMain.layers.enable(2);
// four views: TOP (x up the screen, y left), FRONT (from ahead, +y right), LEFT (from the left, +x left), and the 3D view
const PANES = { top: $('p_top'), front: $('p_front'), left: $('p_left'), iso: $('p_iso') };
const ortho = {}; for (const k of ['top', 'front', 'left']) { const c = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 400); c.layers.enable(1); c.layers.enable(2); ortho[k] = c; }
ortho.top.up.set(1, 0, 0); ortho.front.up.set(0, 0, 1); ortho.left.up.set(0, 0, 1);
const ov = { c: new THREE.Vector3(1.2, 0, 1.0), span: 9 };   // the flat views share a centre and a span (m across, vertically): linked zoom
function placeOrtho() { const c = ov.c; ortho.top.position.set(c.x, c.y, c.z + 100); ortho.front.position.set(c.x + 100, c.y, c.z); ortho.left.position.set(c.x, c.y + 100, c.z); for (const k in ortho) { ortho[k].lookAt(c); } }
const orbit = new OrbitControls(camMain, PANES.iso); orbit.target.set(1.2, 0, 1.4); orbit.enableDamping = false; orbit.update();
let activeCam = camMain, viewMode = null, needMain = true, needCams = true, needCount = true, lastCount = 0;

const ground = new THREE.Mesh(new THREE.PlaneGeometry(400, 400), new THREE.MeshLambertMaterial({ color: 0x2a2a2d })); ground.position.set(1.2, 0, 0); scene.add(ground);
const grid = new THREE.GridHelper(200, 200, 0x45454b, 0x36363b); grid.rotation.x = Math.PI / 2; grid.position.set(1.2, 0, 0.002); scene.add(grid);
const overlay = (o) => { o.traverse((c) => c.layers.set(2)); return o; };
const rings = new THREE.Group(); for (const r of [5, 10, 20]) { const pts = []; for (let i = 0; i <= 180; i++) pts.push(new THREE.Vector3(ORIGIN.x + r * Math.cos(i / 180 * 2 * Math.PI), r * Math.sin(i / 180 * 2 * Math.PI), 0.01)); rings.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.55 }))); } scene.add(overlay(rings));

// decorative test scene (camera views only; not part of any coverage computation)
const decor = new THREE.Group(); const dm = (c) => new THREE.MeshLambertMaterial({ color: c });
for (const [x, y, w, d, h, c] of [[30, -14, 10, 12, 14, 0xb9a99a], [-24, 18, 12, 8, 19, 0x9aa7b5], [16, 36, 16, 8, 11, 0xc2b8a6], [-34, -22, 9, 9, 8, 0xa5b09c], [42, 18, 8, 14, 22, 0x8e97a3]]) { const m = new THREE.Mesh(new THREE.BoxGeometry(w, d, h), dm(c)); m.position.set(x, y, h / 2); decor.add(m); }
for (let i = 0; i < 12; i++) { const a = i / 12 * 2 * Math.PI, r = i % 2 ? 6 : 9; const m = new THREE.Mesh(new THREE.ConeGeometry(0.18, 0.7, 14).rotateX(Math.PI / 2), dm(0xff7a1a)); m.position.set(ORIGIN.x + r * Math.cos(a), r * Math.sin(a), 0.35); decor.add(m); }
for (const [x, y] of [[8, 1.5], [-7, -2], [3, -7], [2, 8]]) { const m = new THREE.Mesh(new THREE.CapsuleGeometry(0.22, 1.3, 4, 10).rotateX(Math.PI / 2), dm(0x3a5fcd)); m.position.set(x, y, 0.87); decor.add(m); }
scene.add(decor);

// ---------- occluders: truck, structure, sensors ----------
const truck = new THREE.Group(); scene.add(truck); const truckMats = [];
new GLTFLoader().parse(b64(D.truck_glb), '', (g) => { g.scene.rotation.x = Math.PI / 2; g.scene.traverse((o) => { if (o.isMesh) { o.layers.enable(1); const ms = Array.isArray(o.material) ? o.material : [o.material]; ms.forEach((m) => { m.side = THREE.DoubleSide; truckMats.push(m); }); } }); truck.add(g.scene); needMain = needCams = true; }, (e) => console.error(e));
const structure = new THREE.Group(), structMat = new THREE.MeshStandardMaterial({ color: 0x9aa3ad, metalness: 0.5, roughness: 0.5, side: THREE.DoubleSide }); scene.add(structure);
const GROUPS = { mount: 'roof crossbars + clamps', frame: 'sensor frame (rails)', mast: 'mast + collar', arms: 'camera arms + adapters', mid: 'Mid-360 bracket', misc: 'antennas, IMU pad, sync box' };
const sensors = {};            // name -> {g, mesh, model, kind, T0, fr, quad, band, tint}
const hullGeo = {}; for (const k in D.hulls) hullGeo[k] = geomOf(D.hulls[k]);
const sensorRoot = new THREE.Group(); scene.add(sensorRoot);
const M_CAM2BODY = new THREE.Matrix4().set(0, 0, -1, 0, -1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1);   // three camera (x right, y up, -z fwd) -> body (x fwd, y left, z up)
const camRT = {}, camObj = {};

function frustum(colorHex, h, v, L) {
  const th = Math.tan(h / 2 * deg), tv = Math.tan(v / 2 * deg), c = [[L, L * th, L * tv], [L, -L * th, L * tv], [L, -L * th, -L * tv], [L, L * th, -L * tv]], o = [0, 0, 0];
  const fa = [], la = []; for (let i = 0; i < 4; i++) { const a = c[i], b = c[(i + 1) % 4]; fa.push(...o, ...a, ...b); la.push(...o, ...a, ...a, ...b); } fa.push(...c[0], ...c[1], ...c[2], ...c[0], ...c[2], ...c[3]);
  const g = new THREE.Group(), fg = new THREE.BufferGeometry(); fg.setAttribute('position', new THREE.Float32BufferAttribute(fa, 3));
  g.add(new THREE.Mesh(fg, new THREE.MeshBasicMaterial({ color: colorHex, transparent: true, opacity: 0.1, side: THREE.DoubleSide, depthWrite: false })));
  const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.Float32BufferAttribute(la, 3)); g.add(new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: colorHex })));
  return g;
}
function band(colorHex, e0, e1) {
  const t0 = (90 - e1) * deg, t1 = (90 - e0) * deg; const g = new THREE.SphereGeometry(1, 72, 20, 0, 2 * Math.PI, t0, t1 - t0).rotateX(Math.PI / 2);
  return new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: colorHex, transparent: true, opacity: 0.07, side: THREE.DoubleSide, depthWrite: false }));
}
function clearSensors() { for (const n in sensors) { sensorRoot.remove(sensors[n].g); } for (const k in sensors) delete sensors[k]; transform.detach(); selected = null; }
function setMatrix(o, T) { o.matrix.set(...T); o.matrix.decompose(o.position, o.quaternion, o.scale); o.updateMatrixWorld(true); }

let layoutKey = 'stacked'; const hiddenGroups = new Set();
function loadLayout(key) {
  layoutKey = key; const L = D.layouts[key]; clearSensors(); structure.children.slice().forEach((c) => { structure.remove(c); c.geometry.dispose(); });
  for (const [k, v] of Object.entries(L.structure)) { const o = new THREE.Mesh(geomOf(v), structMat); o.userData.grp = k; o.layers.enable(1); o.visible = !hiddenGroups.has(k); structure.add(o); }
  for (const [name, s] of Object.entries(L.sensors)) {
    const g = new THREE.Group(); g.name = name; const kind = name.startsWith('cam_') ? 'cam' : name === 'pandar' || name === 'mid360' ? 'lidar' : 'imu';
    const mat = new THREE.MeshStandardMaterial({ color: MODEL_COL[s.model], metalness: 0.3, roughness: 0.55, flatShading: true, emissive: 0x000000 });
    const mesh = new THREE.Mesh(hullGeo[s.model], mat); mesh.layers.enable(1); mesh.userData.sensor = name; g.add(mesh); setMatrix(g, s.T); sensorRoot.add(g);
    const rec = { g, mesh, model: s.model, kind, T0: s.T.slice(), fr: null, quad: null, band: null };
    if (kind === 'cam') {
      const sp = D.specs[s.model], ci = CAM_ORDER.indexOf(name), col = CAM_COL[ci]; rec.col = col; rec.sp = sp; rec.idx = ci;
      rec.fr = overlay(frustum(col, sp.color.h, sp.color.v, 1)); g.add(rec.fr);
      const aspect = Math.tan(sp.color.h / 2 * deg) / Math.tan(sp.color.v / 2 * deg);
      camObj[name] = new THREE.PerspectiveCamera(sp.color.v, aspect, 0.05, 300); camObj[name].up.set(0, 0, 1); camObj[name].matrixAutoUpdate = false;
      camRT[name] = camRT[name] || new THREE.WebGLRenderTarget(384, Math.round(384 / aspect), { colorSpace: THREE.LinearSRGBColorSpace });
      const holder = new THREE.Object3D(); holder.matrixAutoUpdate = false; holder.matrix.copy(M_CAM2BODY); g.add(holder);
      rec.quad = new THREE.Mesh(new THREE.PlaneGeometry(2 * Math.tan(sp.color.h / 2 * deg), 2 * Math.tan(sp.color.v / 2 * deg)), new THREE.MeshBasicMaterial({ map: camRT[name].texture, transparent: true, opacity: 0.8, side: THREE.DoubleSide, depthWrite: false, toneMapped: false }));
      holder.add(overlay(rec.quad)); rec.holder = holder; mesh.material.emissive.setHex(0x000000);
    } else if (kind === 'lidar') {
      const sp = D.specs[s.model]; const e0 = s.model === 'pandar40p' ? Math.min(...sp.elev) : sp.vmin, e1 = s.model === 'pandar40p' ? Math.max(...sp.elev) : sp.vmax;
      rec.band = overlay(band(s.model === 'pandar40p' ? 0x35a8ff : 0xff9a2a, e0, e1)); g.add(rec.band);
    }
    sensors[name] = rec;
  }
  rebuildList(); applyOverlays(); select(null); markDirty(); const m = L.metrics; $('refmeta').textContent = m ? `evaluator (Embree, full res) for this layout: rig top ${m.top.toFixed(3)} m, J ${m.J.toFixed(1)}, front-ground gap ${m.gap.toFixed(1)} m, worst cam self-occlusion ${(100 * m.selfocc).toFixed(1)} %` : '';
}

// ---------- cube depth maps (car shadow) ----------
const distMat = new THREE.ShaderMaterial({ side: THREE.DoubleSide, uniforms: { uC: { value: new THREE.Vector3() } }, vertexShader: 'varying vec3 vWP; void main(){ vWP=(modelMatrix*vec4(position,1.0)).xyz; gl_Position=projectionMatrix*viewMatrix*vec4(vWP,1.0);} ', fragmentShader: 'varying vec3 vWP; uniform vec3 uC; void main(){ gl_FragColor=vec4(distance(vWP,uC),0.0,0.0,1.0);} ', toneMapped: false });
const cubeRT = {}, cubeCam = {};
function cubeFor(name, size) {
  if (!cubeRT[name]) { cubeRT[name] = new THREE.WebGLCubeRenderTarget(size, { type: THREE.FloatType, format: THREE.RGBAFormat, generateMipmaps: false, minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter, depthBuffer: true }); cubeCam[name] = new THREE.CubeCamera(0.02, 120, cubeRT[name]); cubeCam[name].layers.set(1); }
  return [cubeRT[name], cubeCam[name]];
}
const origin3 = (T) => new THREE.Vector3(T[3], T[7], T[11]);
function renderCube(name) {
  const rec = sensors[name], [rt, cc] = cubeFor(name, rec.kind === 'lidar' ? 512 : 256), c = new THREE.Vector3().setFromMatrixPosition(rec.g.matrixWorld);
  cc.position.copy(c); cc.updateMatrixWorld(true); distMat.uniforms.uC.value.copy(c); rec.mesh.visible = false;
  const bg = scene.background, ov = scene.overrideMaterial, ac = renderer.autoClear, cl = renderer.getClearAlpha(), cc0 = renderer.getClearColor(new THREE.Color());
  scene.background = null; scene.overrideMaterial = distMat; renderer.autoClear = true; renderer.setClearColor(0x000000, 0); cc.update(renderer, scene);
  renderer.setClearColor(cc0, cl); renderer.autoClear = ac; scene.overrideMaterial = ov; scene.background = bg; rec.mesh.visible = true; return rt.texture;
}

// ---------- coverage shader ----------
const ZERO = new THREE.CubeTexture();
const U = { uMode: { value: 0 }, uSurf: { value: 0 }, uH: { value: 0.5 }, uAlpha: { value: 0.55 },
  uLP: { value: [new THREE.Vector3(), new THREE.Vector3()] }, uLR: { value: [new THREE.Matrix3(), new THREE.Matrix3()] }, uLon: { value: [0, 0] }, uLmin: { value: [0.3, 0.1] }, uLmax: { value: [200, 40] },
  uPe: { value: new Array(40).fill(0) }, uMv0: { value: -7 * deg }, uMv1: { value: 52 * deg }, uLc0: { value: ZERO }, uLc1: { value: ZERO },
  uCP: { value: Array.from({ length: 6 }, () => new THREE.Vector3()) }, uCR: { value: Array.from({ length: 6 }, () => new THREE.Matrix3()) }, uCon: { value: new Array(6).fill(0) },
  uCtH: { value: new Array(6).fill(1) }, uCtV: { value: new Array(6).fill(1) }, uCzmin: { value: new Array(6).fill(0) }, uCzmax: { value: new Array(6).fill(1) } };
for (let i = 0; i < 6; i++) U['uCc' + i] = { value: ZERO };
const matDisp = new THREE.ShaderMaterial({ uniforms: U, vertexShader: VERT, fragmentShader: FRAG, transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false });
const matCount = new THREE.ShaderMaterial({ uniforms: { ...U, uRoi: { value: null }, uRoiRect: { value: new THREE.Vector4() }, uMode: { value: 5 }, uSurf: { value: 0 } }, vertexShader: VERT, fragmentShader: FRAG, side: THREE.DoubleSide, toneMapped: false });
const planeGeo = new THREE.PlaneGeometry(70, 70), wallGeo = new THREE.PlaneGeometry(40, 28).rotateX(Math.PI / 2);
const plane = new THREE.Mesh(planeGeo, matDisp); plane.position.set(1.2, 0, 0.5); plane.renderOrder = 5; scene.add(overlay(plane));
const wall = new THREE.Mesh(wallGeo, matDisp); wall.renderOrder = 5; scene.add(overlay(wall));
const countScene = new THREE.Scene(), countPlane = new THREE.Mesh(new THREE.PlaneGeometry(40, 40), matCount); countScene.add(countPlane);
const CW = 512, CH = 448, CX0 = -11.5, CY0 = -11.2, CS = 0.05, countCam = new THREE.OrthographicCamera(CX0, CX0 + CW * CS, CY0 + CH * CS, CY0, 0.1, 50); countCam.position.z = 20; countCam.up.set(0, 1, 0);
const countRT = new THREE.WebGLRenderTarget(CW, CH, { type: THREE.UnsignedByteType, minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter }), countBuf = new Uint8Array(CW * CH * 4);
// ROI mask: outside the truck's convex xy hull, within 10 m of it (same definition as rigsim_core Grid)
const roi = new Uint8Array(CW * CH); let roiN = 0;
(function () { const P = D.footprint, n = P.length; for (let j = 0; j < CH; j++) for (let i = 0; i < CW; i++) { const x = CX0 + (i + 0.5) * CS, y = CY0 + (j + 0.5) * CS; let inside = false, dmin = 1e9; for (let a = 0, b = n - 1; a < n; b = a++) { const [x1, y1] = P[a], [x2, y2] = P[b]; if ((y1 > y) !== (y2 > y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1) inside = !inside; const dx = x2 - x1, dy = y2 - y1, l2 = dx * dx + dy * dy, t = l2 > 0 ? Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / l2)) : 0; dmin = Math.min(dmin, Math.hypot(x - x1 - t * dx, y - y1 - t * dy)); } if (!inside && dmin <= 10) { roi[j * CW + i] = 1; roiN++; } } })();
const roiTex = new THREE.DataTexture(roi.map((v) => v * 255), CW, CH, THREE.RedFormat, THREE.UnsignedByteType); roiTex.minFilter = roiTex.magFilter = THREE.NearestFilter; roiTex.needsUpdate = true; U.uRoi = { value: roiTex }; U.uRoiRect = { value: new THREE.Vector4(CX0, CY0, CW * CS, CH * CS) };
const roiArea = () => roiN * CS * CS;
function countBlind(h) {
  matCount.uniforms.uH.value = h; countPlane.position.set(0, 0, h); renderer.setRenderTarget(countRT); renderer.setClearColor(0x000000, 1); renderer.clear(); renderer.render(countScene, countCam); renderer.setRenderTarget(null);
  renderer.readRenderTargetPixels(countRT, 0, 0, CW, CH, countBuf); let bl = 0, bf = 0; for (let i = 0; i < CW * CH; i++) if (roi[i]) { if (countBuf[i * 4] > 127) bl++; if (countBuf[i * 4 + 1] > 127) bf++; } return [bl * CS * CS, bf * CS * CS];
}

function updateUniforms() {
  const p = sensors.pandar, m = sensors.mid360;
  [p, m].forEach((r, i) => { U.uLon.value[i] = r && r.g.visible ? 1 : 0; if (!r) return; U.uLP.value[i].setFromMatrixPosition(r.g.matrixWorld); U.uLR.value[i].setFromMatrix4(r.g.matrixWorld); });
  U.uPe.value = D.specs.pandar40p.elev.map((e) => e * deg); U.uLmin.value = [D.specs.pandar40p.min, D.specs.mid360.min]; U.uLmax.value = [D.specs.pandar40p.max, D.specs.mid360.max]; U.uMv0.value = D.specs.mid360.vmin * deg; U.uMv1.value = D.specs.mid360.vmax * deg;
  for (let i = 0; i < 6; i++) { const n = CAM_ORDER[i], r = sensors[n]; U.uCon.value[i] = r && r.g.visible && r.stereoOn !== false ? 1 : 0; if (!r) continue; const s = r.sp.stereo; U.uCP.value[i].setFromMatrixPosition(r.g.matrixWorld); U.uCR.value[i].setFromMatrix4(r.g.matrixWorld); U.uCtH.value[i] = Math.tan(s.h / 2 * deg); U.uCtV.value[i] = Math.tan(s.v / 2 * deg); U.uCzmin.value[i] = s.zmin; U.uCzmax.value[i] = s.zmax; }
  U.uH.value = +$('h').value; U.uSurf.value = $('surf').value === 'wall' ? 1 : 0; U.uMode.value = +$('mode').value; U.uAlpha.value = +$('alpha').value;
}
function refreshCubes() {
  if (sensors.pandar) U.uLc0.value = renderCube('pandar'); if (sensors.mid360) U.uLc1.value = renderCube('mid360');
  for (let i = 0; i < 6; i++) { const n = CAM_ORDER[i]; if (sensors[n]) U['uCc' + i].value = renderCube(n); }
}
function placeWall() { const az = +$('waz').value * deg, d = +$('wd').value; wall.position.set(ORIGIN.x + d * Math.cos(az), d * Math.sin(az), 14); wall.rotation.set(0, 0, az - Math.PI / 2); }

// ---------- camera views ----------
const tileScene = new THREE.Scene(), tileCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1), tileMat = new THREE.MeshBasicMaterial({ toneMapped: false }), tileQuad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), tileMat); tileScene.add(tileQuad);
const overlayObjs = () => [rings, plane, wall, ...Object.values(sensors).flatMap((r) => [r.fr, r.quad, r.band].filter(Boolean))];
function renderCamViews() {
  const hid = overlayObjs().map((o) => [o, o.visible]); const tv = transform.getHelper().visible;
  transform.getHelper().visible = false; hid.forEach(([o]) => { o.visible = false; });
  for (const n of CAM_ORDER) { const r = sensors[n]; if (!r) continue; const c = camObj[n]; c.matrix.copy(r.g.matrixWorld).multiply(M_CAM2BODY); c.matrixWorld.copy(c.matrix); c.matrixWorldInverse.copy(c.matrixWorld).invert(); c.updateProjectionMatrix();
    const wasVis = r.mesh.visible; r.mesh.visible = false; scene.background = SKY; renderer.setRenderTarget(camRT[n]); renderer.setClearColor(SKY, 1); renderer.clear(); renderer.render(scene, c); r.mesh.visible = wasVis; }
  scene.background = BG; renderer.setRenderTarget(null); hid.forEach(([o, v]) => { o.visible = v; }); transform.getHelper().visible = tv;
}
const tiles = $('tiles'); const tileEls = {};
for (const n of CAM_ORDER) { const d = document.createElement('div'); d.className = 'tile'; d.dataset.cam = n; d.innerHTML = `<span class="tl"></span>`; d.onclick = () => setViewMode(viewMode === n ? null : n); tiles.appendChild(d); tileEls[n] = d; }
function setViewMode(n) {
  if (n) showSingle('iso'); viewMode = n; orbit.enabled = !n; for (const k in tileEls) tileEls[k].classList.toggle('on', k === n); $('viewbadge').style.display = n ? 'block' : 'none'; if (n) $('viewbadge').textContent = `${n} view (colour FOV), click tile or Esc to leave`; transform.getHelper().visible = !n; needMain = true;
}

// ---------- selection / transform ----------
const transform = new TransformControls(camMain, PANES.iso); scene.add(transform.getHelper()); let selected = null, dragging = false;
transform.addEventListener('dragging-changed', (e) => { orbit.enabled = !e.value && !viewMode; dragging = e.value; if (!e.value) { markDirty(); remember(); } });
transform.addEventListener('objectChange', () => { fieldsFromSel(); markDirty(); });
function select(n) {
  if (selected && sensors[selected]) sensors[selected].mesh.material.emissive.setHex(0x000000); selected = n;
  if (n && sensors[n] && dragMode !== 'off') { transform.attach(sensors[n].g); sensors[n].mesh.material.emissive.setHex(0x3a2a66); fieldsFromSel(); } else { transform.detach(); if (n && sensors[n]) { sensors[n].mesh.material.emissive.setHex(0x3a2a66); fieldsFromSel(); } }
  document.querySelectorAll('#list .row').forEach((r) => r.classList.toggle('sel', r.dataset.n === n)); $('selname').textContent = n || 'nothing selected (click a sensor)'; needMain = true;
}
const eul = new THREE.Euler();
function fieldsFromSel() {
  if (!selected) return; const g = sensors[selected].g; eul.setFromQuaternion(g.quaternion, 'ZYX');
  const v = { fx: g.position.x, fy: g.position.y, fz: g.position.z, fyaw: eul.z / deg, fpitch: -eul.y / deg, froll: eul.x / deg };
  for (const k in v) if (document.activeElement !== $(k)) $(k).value = (+v[k]).toFixed(k.length === 2 ? 3 : 2);
}
function selFromFields() {
  if (!selected) return; const g = sensors[selected].g; g.position.set(+$('fx').value, +$('fy').value, +$('fz').value);
  g.quaternion.setFromEuler(eul.set(+$('froll').value * deg, -$('fpitch').value * deg, +$('fyaw').value * deg, 'ZYX')); g.updateMatrixWorld(true); markDirty();
}
['fx', 'fy', 'fz', 'fyaw', 'fpitch', 'froll'].forEach((k) => { $(k).addEventListener('input', selFromFields); $(k).addEventListener('change', () => remember()); });
const ray = new THREE.Raycaster();

// ---------- UI ----------
function rebuildList() {
  const L = $('list'); L.innerHTML = ''; const order = ['pandar', 'mid360', ...CAM_ORDER, 'vn200'];
  for (const n of order) { const r = sensors[n]; if (!r) continue; const d = document.createElement('div'); d.className = 'row'; d.dataset.n = n;
    const chip = r.col ? `#${r.col.toString(16).padStart(6, '0')}` : n === 'pandar' ? '#35a8ff' : n === 'mid360' ? '#ff9a2a' : '#2e8b57';
    d.innerHTML = `<i style="background:${chip}"></i><span class="nm">${n}</span><label title="show sensor, FOV and include it in coverage"><input type="checkbox" data-a="vis" checked>show</label>` + (r.kind === 'cam' ? `<label title="frustum and picture"><input type="checkbox" data-a="fr" checked>FOV</label>` : r.kind === 'lidar' ? `<label title="vertical FOV band"><input type="checkbox" data-a="fr" checked>FOV</label>` : '');
    d.onclick = (e) => { if (e.target.tagName !== 'INPUT') select(n); };
    d.querySelectorAll('input').forEach((i) => i.addEventListener('change', () => { r.visOn = d.querySelector('[data-a=vis]').checked; r.g.visible = r.visOn; const f = d.querySelector('[data-a=fr]'); r.frOn = f ? f.checked : true; applyOverlays(); markDirty(); }));
    L.appendChild(d); r.frOn = true; r.visOn = true; }
}
function applyOverlays() {
  const showFr = $('o_fr').checked, showImg = $('o_img').checked, showBand = $('o_band').checked, L = +$('flen').value;
  for (const r of Object.values(sensors)) {
    if (r.fr) { r.fr.visible = showFr && r.frOn; r.fr.scale.set(L, L, L); r.quad.visible = showImg && r.frOn; r.holder.children[0].position.set(0, 0, -L); r.quad.scale.set(L, L, 1); }
    if (r.band) { r.band.visible = showBand && r.frOn; r.band.scale.setScalar(+$('blen').value); }
  }
  rings.visible = $('o_ring').checked; decor.visible = $('o_decor').checked; truckMats.forEach((m) => { m.transparent = +$('to').value < 1; m.opacity = +$('to').value; m.depthWrite = +$('to').value >= 1; });
  const wallOn = $('surf').value === 'wall', mode = +$('mode').value; plane.visible = !wallOn && mode !== 6; wall.visible = wallOn && mode !== 6; $('wallctl').style.display = wallOn ? 'block' : 'none'; plane.position.z = +$('h').value; placeWall(); needMain = true;
}
['o_fr', 'o_img', 'o_band', 'o_ring', 'o_decor', 'flen', 'blen', 'to', 'surf', 'mode', 'alpha', 'wd', 'waz'].forEach((k) => $(k).addEventListener('input', () => { applyOverlays(); markDirty(false); }));
$('h').addEventListener('input', () => { $('hv').textContent = (+$('h').value).toFixed(2) + ' m'; applyOverlays(); markDirty(false); });
document.querySelectorAll('[data-h]').forEach((b) => b.onclick = () => { $('h').value = b.dataset.h; $('h').dispatchEvent(new Event('input')); });
const sg = $('sgroups'); for (const [k, v] of Object.entries(GROUPS)) { const l = document.createElement('label'); l.innerHTML = `<input type="checkbox" checked> ${v}`; l.firstChild.onchange = (e) => { e.target.checked ? hiddenGroups.delete(k) : hiddenGroups.add(k); structure.children.forEach((o) => { if (o.userData.grp === k) o.visible = e.target.checked; }); markDirty(); }; sg.appendChild(l); sg.appendChild(document.createElement('br')); }
document.querySelectorAll('#tabs button').forEach((b) => { b.onclick = () => { document.querySelectorAll('#tabs button').forEach((x) => x.classList.toggle('on', x === b)); document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('on', t.id === 't_' + b.dataset.t)); }; });
$('layout').innerHTML = Object.entries(D.layouts).map(([k, v]) => `<option value="${k}">${v.label}</option>`).join(''); $('layout').onchange = () => { loadLayout($('layout').value); remember(true); };
$('reset').onclick = () => { loadLayout(layoutKey); remember(); };
function markDirty(counts = true) { needMain = needCams = true; if (counts) needCount = true; }
function topZ() { const b = new THREE.Box3(); b.expandByObject(structure); for (const r of Object.values(sensors)) if (r.g.visible) b.expandByObject(r.mesh); return b.max.z; }
function updateHud() {
  const hs = [0.15, 0.5, 1.0, 1.75], ra = roiArea(), L = D.layouts[layoutKey].metrics, cur = +$('h').value, rows = [];
  for (const h of hs) { const [bl, bf] = countBlind(h); const ev = L ? L.B_fused[h] : null, el = L ? L.B_lidar[h] : null; rows.push(`<tr><td>${h}</td><td>${bl.toFixed(1)}</td><td>${bf.toFixed(1)}</td><td class=ref>${el == null ? '' : el.toFixed(1)}</td><td class=ref>${ev == null ? '' : ev.toFixed(1)}</td></tr>`); }
  const [bl, bf] = countBlind(cur);
  $('hud').innerHTML = `<b>Blind area within 10 m of the truck</b> (ROI ${ra.toFixed(0)} m²)<table><tr><th>object h (m)</th><th>LiDAR</th><th>fused</th><th class=ref>LiDAR*</th><th class=ref>fused*</th></tr>${rows.join('')}</table><div class=ref>live (m²) vs * = rigsim_core evaluator for the loaded layout, unmoved</div><div>at h = ${cur.toFixed(2)} m: LiDAR blind ${(100 * bl / ra).toFixed(0)} %, fused blind ${(100 * bf / ra).toFixed(0)} %</div><div>rig top z = <b>${topZ().toFixed(3)} m</b> (hard cap 2.50 m)</div>`;
}

// ---------- loop ----------
function resize() { const w = view.clientWidth, h = view.clientHeight; renderer.setSize(w, h, false); needMain = true; }
addEventListener('resize', resize); orbit.addEventListener('change', () => { needMain = true; }); transform.addEventListener('change', () => { needMain = true; });
let lastCube = 0, pendingCube = true;
function paneRect(k) { const m = view.getBoundingClientRect(), r = PANES[k].getBoundingClientRect(); return { x: r.left - m.left, y: m.bottom - r.bottom, w: r.width, h: r.height }; }
function shownPanes() { return Object.keys(PANES).filter((k) => PANES[k].offsetWidth > 0); }
function setOrtho(k, w, h) { const c = ortho[k], hh = ov.span / 2, hw = hh * w / Math.max(h, 1); c.left = -hw; c.right = hw; c.top = hh; c.bottom = -hh; c.updateProjectionMatrix(); }
function frame(t) {
  requestAnimationFrame(frame);
  if (needCams && (!dragging || t - lastCube > 90)) { lastCube = t; updateUniforms(); refreshCubes(); renderCamViews(); needCams = false; needMain = true; }
  if (needCount && !dragging && t - lastCount > 250 && Object.keys(sensors).length) { updateUniforms(); updateHud(); needCount = false; lastCount = performance.now(); }
  if (!needMain && !wantShot) return; needMain = false; updateUniforms(); placeOrtho();
  renderer.setScissorTest(false); renderer.setViewport(0, 0, view.clientWidth, view.clientHeight); renderer.setClearColor(BG, 1); renderer.clear();
  renderer.setScissorTest(true);
  for (const k of shownPanes()) {
    const r = paneRect(k); if (r.w < 2 || r.h < 2) continue; let cam;
    if (k === 'iso') {
      if (viewMode) { const c = camObj[viewMode], s = sensors[viewMode]; c.layers.enable(1); c.layers.enable(2); c.aspect = r.w / r.h; const asp0 = Math.tan(s.sp.color.h / 2 * deg) / Math.tan(s.sp.color.v / 2 * deg); c.fov = c.aspect >= asp0 ? s.sp.color.v : 2 * Math.atan(Math.tan(s.sp.color.h / 2 * deg) / c.aspect) / deg; c.updateProjectionMatrix(); cam = c; }
      else { camMain.aspect = r.w / r.h; camMain.updateProjectionMatrix(); cam = camMain; }
      transform.getHelper().visible = !viewMode && !!selected && dragMode !== 'off';
    } else { setOrtho(k, r.w, r.h); cam = ortho[k]; transform.getHelper().visible = false; PANES[k].querySelector('.tag').textContent = `${k.toUpperCase()} · ${ov.span.toFixed(1)} m across`; }
    renderer.setViewport(r.x, r.y, r.w, r.h); renderer.setScissor(r.x, r.y, r.w, r.h); renderer.clear(); renderer.render(scene, cam);
  }
  transform.getHelper().visible = !viewMode && !!selected && dragMode !== 'off';
  const cr = view.getBoundingClientRect();
  if ($('tiles').classList.contains('on')) for (const n of CAM_ORDER) { const el = tileEls[n], r = el.getBoundingClientRect(); if (!sensors[n] || !r.width) continue; tileMat.map = camRT[n].texture; tileMat.needsUpdate = true; const x = r.left - cr.left, y = cr.bottom - r.bottom; renderer.setViewport(x, y, r.width, r.height); renderer.setScissor(x, y, r.width, r.height); renderer.clear(true, true, false); renderer.render(tileScene, tileCam); }
  renderer.setScissorTest(false);
  if (wantShot) { const cb = wantShot; wantShot = null; cb(renderer.domElement.toDataURL('image/png')); }
}

// ---------- drag modes, views, picking ----------
let dragMode = 'translate', wantShot = null, quad = false, maxPane = 'iso';
function setDrag(m) { dragMode = m; document.querySelectorAll('#drag button').forEach((b) => b.classList.toggle('on', b.dataset.m === m)); if (m !== 'off') transform.setMode(m); select(selected); needMain = true; }
document.querySelectorAll('#drag button').forEach((b) => { b.onclick = () => setDrag(b.dataset.m); });
// quad: the user chose four views; maxPane: the one view filling the window (null: all four shown)
function showQuad() { quad = true; maxPane = null; $('panes').classList.remove('single'); Object.values(PANES).forEach((p) => p.classList.remove('max')); syncViewButtons(); resize(); }
function showSingle(k) { maxPane = k; $('panes').classList.add('single'); Object.entries(PANES).forEach(([n, p]) => p.classList.toggle('max', n === k)); syncViewButtons(); resize(); }
function syncViewButtons() { document.querySelectorAll('#vmode button').forEach((b) => b.classList.toggle('on', b.dataset.v === (quad ? 'quad' : 'iso'))); $('tiles').classList.toggle('on', maxPane === 'iso' && $('o_tiles').checked); }
document.querySelectorAll('#vmode button').forEach((b) => { b.onclick = () => { if (b.dataset.v === 'quad') showQuad(); else { quad = false; showSingle('iso'); } }; });
const setTM = () => { if (dragMode !== 'off') transform.setMode(dragMode); transform.setSpace($('ts').value); const sn = $('snap').checked; transform.setTranslationSnap(sn ? 0.01 : null); transform.setRotationSnap(sn ? deg : null); needMain = true; };
['ts', 'snap'].forEach((k) => $(k).addEventListener('change', setTM));
$('o_tiles').addEventListener('change', () => { syncViewButtons(); needMain = true; });
function ndc(e, k) { const r = PANES[k].getBoundingClientRect(); return new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1); }
function camOf(k) { return k === 'iso' ? (viewMode ? camObj[viewMode] : camMain) : ortho[k]; }
function pickSensor(e, k) { ray.setFromCamera(ndc(e, k), camOf(k)); ray.layers.set(1); const h = ray.intersectObjects(Object.values(sensors).filter((r) => r.g.visible).map((r) => r.mesh), false)[0]; return h ? h.object.userData.sensor : null; }
const occluders = () => { const o = []; truck.traverse((c) => { if (c.isMesh) o.push(c); }); structure.children.forEach((c) => { if (c.visible) o.push(c); }); return o; };
let sdrag = null;   // dragging a sensor itself: across the vehicle's surface, or (Alt) along a level plane
for (const [k, el] of Object.entries(PANES)) {
  let down = null, pan = null;
  el.addEventListener('pointerdown', (e) => {
    down = [e.clientX, e.clientY];
    if (k === 'iso' && e.button === 0 && dragMode === 'translate' && selected && !viewMode && !transform.axis && pickSensor(e, k) === selected) {
      sdrag = { g: sensors[selected].g, z: sensors[selected].g.position.z }; orbit.enabled = false; dragging = true; el.setPointerCapture(e.pointerId); e.stopImmediatePropagation(); return;
    }
    if (k !== 'iso' && (e.button === 0 || e.button === 1 || e.button === 2)) { pan = [e.clientX, e.clientY]; el.setPointerCapture(e.pointerId); }
  }, true);
  el.addEventListener('pointermove', (e) => {
    if (sdrag && k === 'iso') { surfaceDrag(e); return; }
    if (pan) { const r = el.getBoundingClientRect(), m = ov.span / r.height, dx = (e.clientX - pan[0]) * m, dy = (e.clientY - pan[1]) * m; pan = [e.clientX, e.clientY];
      if (k === 'top') { ov.c.x += dy; ov.c.y += dx; } else if (k === 'front') { ov.c.y -= dx; ov.c.z += dy; } else { ov.c.x += dx; ov.c.z += dy; } needMain = true; }
  });
  el.addEventListener('pointerup', (e) => {
    if (sdrag) { sdrag = null; orbit.enabled = !viewMode; dragging = false; markDirty(); remember(); return; }
    pan = null;
    if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4 && e.button === 0 && !(k === 'iso' && (viewMode || transform.dragging))) { const n = pickSensor(e, k); if (n || !e.shiftKey) select(n); }
    down = null;
  });
  el.addEventListener('wheel', (e) => { if (k === 'iso') return; e.preventDefault(); ov.span = Math.min(200, Math.max(1, ov.span * (e.deltaY > 0 ? 1.15 : 1 / 1.15))); needMain = true; }, { passive: false });
  el.addEventListener('dblclick', () => { if (!maxPane) showSingle(k); else if (quad) showQuad(); });
  el.addEventListener('contextmenu', (e) => e.preventDefault());
}
function surfaceDrag(e) {
  const g = sdrag.g, rec = sensors[selected]; ray.setFromCamera(ndc(e, 'iso'), camMain); ray.layers.set(1);
  let p = null, n = new THREE.Vector3(0, 0, 1);
  if (!e.altKey) { const h = ray.intersectObjects(occluders(), false)[0]; if (h) { p = h.point; n = h.face.normal.clone().transformDirection(h.object.matrixWorld); } }
  if (!p) { const pl = new THREE.Plane(new THREE.Vector3(0, 0, 1), -sdrag.z), q = new THREE.Vector3(); if (ray.ray.intersectPlane(pl, q)) p = q; else return; n.set(0, 0, 1); }
  // rest the sensor on the surface: its origin is lifted along the normal by how far its body reaches below it
  const box = (rec.mesh.geometry.boundingBox || (rec.mesh.geometry.computeBoundingBox(), rec.mesh.geometry.boundingBox)); let reach = 0;
  if (!e.altKey) for (let i = 0; i < 8; i++) { const c = new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).applyQuaternion(g.quaternion); reach = Math.max(reach, -c.dot(n)); }
  const to = p.clone().addScaledVector(n, reach); if ($('snap').checked) to.set(Math.round(to.x * 100) / 100, Math.round(to.y * 100) / 100, Math.round(to.z * 100) / 100);
  g.position.copy(to); g.updateMatrixWorld(true); fieldsFromSel(); markDirty(false); needCams = true;
}

// ---------- undo / redo (sensor poses and visibility) ----------
const hist = [], future = [];
const snapshot = () => JSON.stringify(Object.fromEntries(Object.entries(sensors).map(([n, r]) => [n, { T: r.g.matrix.clone().transpose().toArray().map((v) => +v.toFixed(6)), vis: r.g.visible }])));
function remember(reset) { const s = snapshot(); if (reset) { hist.length = 0; future.length = 0; } if (hist[hist.length - 1] !== s) { hist.push(s); future.length = 0; } syncUndo(); }
function applySnap(s) { const o = JSON.parse(s); for (const [n, v] of Object.entries(o)) { const r = sensors[n]; if (!r) continue; setMatrix(r.g, v.T); r.g.visible = v.vis; } select(selected); markDirty(); fieldsFromSel(); }
function undo() { if (hist.length < 2) return; future.push(hist.pop()); applySnap(hist[hist.length - 1]); syncUndo(); }
function redo() { if (!future.length) return; const s = future.pop(); hist.push(s); applySnap(s); syncUndo(); }
function syncUndo() { $('undo').disabled = hist.length < 2; $('redo').disabled = !future.length; }
$('undo').onclick = undo; $('redo').onclick = redo;

// ---------- the design file (.lynxrig: rig.json inside; the app zips it) ----------
const COV = ['mode', 'surf', 'h', 'alpha', 'wd', 'waz'];
function rigJSON() {
  const out = { format: 'lynxrig', version: 1, frame: 'base_link: x forward, y left, z up (REP-103); metres; T is a row-major 4x4 sensor pose',
    vehicle: { model: 'L200 (adapted, CC-BY-4.0)', source: 'builtin:l200' }, layout: layoutKey, structure_hidden: [...hiddenGroups], sensors: {}, coverage: {} };
  for (const [n, r] of Object.entries(sensors)) out.sensors[n] = { model: r.model, T: r.g.matrix.clone().transpose().toArray().map((v) => +v.toFixed(6)), visible: r.g.visible };
  for (const k of COV) out.coverage[k] = $(k).value;
  return out;
}
function loadRig(o) {
  if (!o || o.format !== 'lynxrig') { toast('Not a Lynx Studio design'); return; }
  if (D.layouts[o.layout]) { $('layout').value = o.layout; }
  hiddenGroups.clear(); (o.structure_hidden || []).forEach((k) => hiddenGroups.add(k));
  document.querySelectorAll('#sgroups input').forEach((i, j) => { i.checked = !hiddenGroups.has(Object.keys(GROUPS)[j]); });
  loadLayout(D.layouts[o.layout] ? o.layout : layoutKey);
  for (const [n, v] of Object.entries(o.sensors || {})) { const r = sensors[n]; if (!r) continue; setMatrix(r.g, v.T); r.g.visible = v.visible !== false;
    const row = document.querySelector(`#list .row[data-n="${n}"] [data-a=vis]`); if (row) row.checked = r.g.visible; }
  for (const k of COV) if (o.coverage && o.coverage[k] != null) $(k).value = o.coverage[k];
  $('hv').textContent = (+$('h').value).toFixed(2) + ' m'; applyOverlays(); markDirty(); remember(true); toast('Design opened');
}
function posesJSON() {
  const out = { layout: layoutKey, frame: 'base_link (x fwd, y left, z up), m / deg; yaw CCW about +z, pitch + = nose up, roll about x', sensors: {} };
  for (const [n, r] of Object.entries(sensors)) { eul.setFromQuaternion(r.g.quaternion, 'ZYX'); out.sensors[n] = { model: r.model, xyz: r.g.position.toArray().map((v) => +v.toFixed(4)), yaw_deg: +(eul.z / deg).toFixed(3), pitch_deg: +(-eul.y / deg).toFixed(3), roll_deg: +(eul.x / deg).toFixed(3), T_row_major: r.g.matrix.clone().transpose().toArray().map((v) => +v.toFixed(6)) }; }
  return out;
}
function download(name, href) { const a = document.createElement('a'); a.href = href; a.download = name; a.click(); }
function save() { const j = JSON.stringify(rigJSON(), null, 1); if (bridge) bridge.save(j); else download('design.lynxrig.json', URL.createObjectURL(new Blob([j], { type: 'application/json' }))); }
function open_() { if (bridge) { bridge.open(); return; } const i = document.createElement('input'); i.type = 'file'; i.accept = '.json'; i.onchange = () => i.files[0].text().then((t) => loadRig(JSON.parse(t))); i.click(); }
$('save').onclick = save; $('open').onclick = open_;
$('exportsel').onchange = () => { const v = $('exportsel').value; $('exportsel').value = ''; if (v === 'poses') { const j = JSON.stringify(posesJSON(), null, 1); if (bridge) bridge.exportFile('poses', j); else download(`rig_poses_${layoutKey}.json`, URL.createObjectURL(new Blob([j], { type: 'application/json' }))); }
  if (v === 'picture') picture((url) => { if (bridge) bridge.exportFile('picture', url); else download('design.png', url); }); };
// a picture of the views as they are, with the watermark when it is on
function picture(cb) {
  wantShot = (url) => { const img = new Image(); img.onload = () => { const c = document.createElement('canvas'); c.width = img.width; c.height = img.height; const x = c.getContext('2d'); x.drawImage(img, 0, 0);
    if (!$('wm').classList.contains('off')) { const s = c.width / view.clientWidth, mk = $('wmimg'); x.globalAlpha = 0.42; const m = 22 * s, pad = 14 * s; x.font = `600 ${13 * s}px Geist, sans-serif`; const tw = x.measureText('Lynx Studio').width;
      x.drawImage(mk, c.width - pad - tw - 6 * s - m, c.height - 12 * s - m, m, m); x.fillStyle = getComputedStyle(document.body).color; x.textBaseline = 'middle'; x.fillText('Lynx Studio', c.width - pad - tw, c.height - 12 * s - m / 2); }
    cb(c.toDataURL('image/png')); }; img.src = url; };
  needMain = true;
}
function toast(t) { const el = $('toast'); el.textContent = t; el.style.display = 'block'; clearTimeout(toast.h); toast.h = setTimeout(() => { el.style.display = 'none'; }, 2600); }

// ---------- theme, watermark, the app (Qt WebChannel) ----------
function applyTheme(t) {
  const css = { void: t.void, chrome: t.chrome, raised: t.raised, line: t.line, edge: t.edge, fg: t.fg, fg2: t.fg2, fg3: t.fg3, fg4: t.fg4, acc: t.acc_fill, 'acc-ink': t.acc_ink, 'on-acc': t.on_acc, ok: t.ok, warn: t.warn, rec: t.rec };
  for (const [k, v] of Object.entries(css)) if (v) document.documentElement.style.setProperty('--' + k, v);
  const light = t.mode === 'White'; BG.set(light ? 0xf2f2f3 : 0x0b0b0c); ground.material.color.set(light ? 0xd9d9dc : 0x2a2a2d);
  grid.material.color && grid.geometry.dispose(); scene.remove(grid); const g2 = new THREE.GridHelper(200, 200, light ? 0xb9b9be : 0x45454b, light ? 0xcacace : 0x36363b); g2.rotation.x = Math.PI / 2; g2.position.copy(grid.position); scene.add(g2); grid.geometry = g2.geometry; grid.material = g2.material; scene.remove(g2); scene.add(grid);
  rings.children.forEach((l) => l.material.color.set(light ? 0x555560 : 0xffffff)); needMain = needCams = true;
}
function setWatermark(on) { $('wm').classList.toggle('off', !on); }
let bridge = null;
if (window.qt && window.QWebChannel) new QWebChannel(qt.webChannelTransport, (ch) => { bridge = window.__bridge = ch.objects.bridge;
  bridge.rigOpened.connect((s) => loadRig(JSON.parse(s))); bridge.themeChanged.connect((s) => applyTheme(JSON.parse(s))); bridge.watermarkChanged.connect(setWatermark); bridge.message.connect(toast); bridge.ready(); });
addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return; const c = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
  if (c && k === 'z' && !e.shiftKey) { e.preventDefault(); undo(); } else if (c && (k === 'y' || (k === 'z' && e.shiftKey))) { e.preventDefault(); redo(); }
  else if (c && k === 's') { e.preventDefault(); save(); } else if (c && k === 'o') { e.preventDefault(); open_(); }
  else if (e.key === 'Escape') { if (viewMode) setViewMode(null); else if (quad && maxPane) showQuad(); else select(null); }
  else if (!c && k === 'w') setDrag('translate'); else if (!c && k === 'e') setDrag('rotate');
});

window.__rig = { sensors, U, countBlind, roiArea, select, loadLayout, THREE, scene, renderer, markDirty, setViewMode, camObj, rigJSON, loadRig, undo, redo, showQuad, showSingle };   // tests and checks
resize(); placeWall(); loadLayout('stacked'); remember(true); $('hv').textContent = '0.50 m'; setTM(); requestAnimationFrame(frame);
