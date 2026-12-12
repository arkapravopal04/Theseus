"""A self-contained interactive 3D page for one file's change: rotate, zoom, switch between
before / after / overlay / difference, slice with a section plane, measure, and jump to each
numbered finding.

The geometry is embedded in the page (the same layers the report images are drawn from), and so is
three.js (vendored in theseus/vendor/three), so the file works offline, opened straight from disk.
"""

from __future__ import annotations

import base64
import functools
import html
import json
import os

import numpy as np

from theseus import style
from theseus.render.scene import EDGE_COLOUR, Layer

THREE_VERSION = "0.160.0"
# three.js ships inside theseus (theseus/vendor/three, from the npm package, checksum-verified) and is
# built into every 3D page as a data: URL, so the page works offline and opened straight from a file.
_THREE_FILE = os.path.join(os.path.dirname(__file__), "vendor", "three", "three.module.min.js")


@functools.lru_cache(maxsize=1)
def three_module_url() -> str:
    with open(_THREE_FILE, "rb") as f:
        return "data:text/javascript;base64," + base64.b64encode(f.read()).decode("ascii")
MAX_TRIANGLES = 1_500_000  # beyond this the page gets too heavy to open comfortably


def _b64(array: np.ndarray, dtype) -> str:
    return base64.b64encode(np.ascontiguousarray(array, dtype=dtype).tobytes()).decode("ascii")


# Material that was cut away, drawn in the Difference view: see-through by default, so it never hides
# the part that's there now (a solid red block in front of the new shape reads as if nothing changed).
REMOVED_OPACITY = 0.4


class _Shapes:
    """The 3D page's table of part shapes: each distinct definition stored once, however many
    views and copies use it (a re-export's before, after and difference are the same parts)."""

    def __init__(self) -> None:
        self.table: list[dict] = []
        self._index: dict[bytes, int] = {}

    def add(self, local: np.ndarray, edges: np.ndarray) -> int:
        import hashlib

        positions = np.ascontiguousarray(local, dtype=np.float32)
        lines = np.ascontiguousarray(edges.reshape(-1, 3), dtype=np.float32)
        key = hashlib.sha1(positions.tobytes() + b"|" + lines.tobytes()).digest()
        if key not in self._index:
            self._index[key] = len(self.table)
            self.table.append({"positions": _b64(positions, np.float32),
                               "edges": _b64(lines, np.float32) if len(lines) else None})
        return self._index[key]


def _layer_json(layer: Layer, opacity: float | None = None, shapes: _Shapes | None = None) -> dict:
    if layer.pieces is not None and layer.scalars is None:
        # An assembly: each part definition once, with where its copies go. A printer's hundreds
        # of identical screws cost one screw.
        shapes = shapes if shapes is not None else _Shapes()
        return {
            "pieces": [{"shape": shapes.add(local, edges), "placements": _b64(rows.reshape(-1, 12), np.float32)}
                       for local, edges, rows in layer.pieces if len(local) and len(rows)],
            "color": list(layer.colour),
            "opacity": layer.opacity if opacity is None else opacity,
            "colors": None,
        }
    out = {
        "positions": _b64(layer.vertices, np.float32),
        "indices": _b64(layer.faces, np.uint32),
        "color": list(layer.colour),
        "opacity": layer.opacity if opacity is None else opacity,
        "colors": None,
        "edges": _b64(layer.edges.reshape(-1, 3), np.float32) if layer.edges is not None and len(layer.edges) else None,
    }
    if layer.scalars is not None:
        lo, hi = layer.value_range
        rgb = layer.colormap(np.clip((layer.scalars - lo) / ((hi - lo) or 1), 0, 1))[:, :3]
        out["colors"] = _b64(rgb, np.float32)
    return out


def _diff_opacity(view: str, layer: Layer) -> float | None:
    from theseus.diff.visual import REMOVED

    if view == "diff" and layer.scalars is None and layer.opacity >= 1 and \
            np.allclose(layer.colour[:3], REMOVED, atol=1e-3):
        return REMOVED_OPACITY
    return None


def triangle_count(*layer_lists: list[Layer]) -> int:
    """How many triangles the 3D page stores: an assembly's part definitions once each."""
    return sum(sum(len(local) // 3 for local, _, _ in layer.pieces) if layer.pieces is not None and layer.scalars is None
               else len(layer.faces) for layers in layer_lists for layer in layers)


def _legend_json(legend) -> list:
    return [["#%02x%02x%02x" % tuple(int(c * 255) for c in colour), label] for colour, label in legend]


def use_technical_wording(path: str) -> None:
    """Switch a viewer page already written (by a worker process that doesn't know the wording
    setting) to the technical wording."""
    with open(path, encoding="utf-8") as f:
        page = f.read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(page.replace('"technical": false', '"technical": true', 1))


def write_viewer(out_path: str, title: str, views: dict[str, list[Layer]], bounds, findings: list[dict],
                 legend: list[tuple[tuple, str]], summary: str = "", technical: bool = False,
                 technical_legend: list[tuple[tuple, str]] | None = None) -> None:
    """views: {"before"|"after"|"diff": layers}. findings: [{"n": 1, "what": ..., "at": [x, y, z] | None}]."""
    shapes = _Shapes()
    data = {
        "title": title,
        "summary": summary,
        "views": {name: [_layer_json(layer, _diff_opacity(name, layer), shapes) for layer in layers]
                  for name, layers in views.items()},
        "shapes": shapes.table,
        "bounds": [[round(float(v), 3) + 0.0 for v in bounds[0]], [round(float(v), 3) + 0.0 for v in bounds[1]]],
        "technical": technical,
        "findings": findings,
        "legend": _legend_json(legend),
        "legendTechnical": _legend_json(technical_legend if technical_legend is not None else legend),
        "edgeColor": "#%02x%02x%02x" % tuple(int(c * 255) for c in EDGE_COLOUR),
    }
    page = _TEMPLATE.replace("__TITLE__", html.escape(title)).replace("__THREE__", THREE_VERSION).replace(
        "__THREE_URL__", three_module_url()).replace(
        "__BASE__", style.BASE_CSS).replace("__FAVICON__", style.FAVICON).replace(
        "__LOGO__", style.brand(small=True)).replace("__THEME_SCRIPT__", style.THEME_SCRIPT).replace(
        "__THEME_BUTTON__", style.THEME_BUTTON)
    # Every "<" escaped (still valid JSON): no file name can close or open a tag in the page.
    page = page.replace("__DATA__", json.dumps(data).replace("<", "\\u003c"))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(page)


_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ — 3D view</title>
__FAVICON__
__THEME_SCRIPT__
<style>__BASE__
  html, body { height: 100%; font-size: 14px; line-height: 1.45; }
  body { background-image: none; }
  #app { display: grid; grid-template-columns: minmax(0, 1fr) 340px; height: 100%; }
  #main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
  #bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 10px 12px; background: var(--sheet);
         border-bottom: 1px solid var(--line); }
  #bar .brand { margin-right: 4px; }
  #bar .theme { margin-left: auto; }
  #stage { position: relative; overflow: hidden; flex: 1; min-height: 0; }
  #stage canvas { display: block; }
  .group { display: flex; background: var(--sheet); border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
  .group button { border: 0; background: none; color: var(--ink); padding: 6px 11px; cursor: pointer; font: inherit; font-size: 13px; }
  .group button:hover { background: var(--paper); }
  .group button + button { border-left: 1px solid var(--line); }
  .group button.on { background: var(--ink); color: var(--sheet); }
  .group label { padding: 6px 10px; display: flex; gap: 6px; align-items: center; font-size: 13px; }
  .group select { font: inherit; }
  input[type=range] { accent-color: var(--accent); }
  #measure-out { position: absolute; bottom: 12px; left: 12px; background: var(--sheet); border: 1px solid var(--line); border-radius: 8px;
                 padding: 6px 10px; display: none; font-family: var(--mono); font-size: 13px; }
  #side { border-left: 1px solid var(--line); background: var(--sheet); padding: 16px 18px; overflow-y: auto; }
  h1 { font: 600 15px var(--mono); margin: 0 0 6px; word-break: break-all; }
  h3 { font: 600 11px var(--mono); letter-spacing: 1px; text-transform: uppercase; color: var(--muted); margin: 18px 0 6px; }
  .muted { color: var(--muted); }
  #side > p.muted { font-size: 12px; border-top: 1px solid var(--line); padding-top: 12px; }
  ol { padding-left: 0; list-style: none; margin: 0; }
  li.finding { padding: 8px; border-radius: 6px; cursor: pointer; display: flex; gap: 10px; }
  li.finding:hover { background: var(--paper); }
  .num { flex: none; width: 22px; height: 22px; border-radius: 50%; background: #1B2433; color: #fff; font: 600 12px var(--mono);
         display: grid; place-items: center; box-shadow: 0 0 0 2px #fff; }
  .legend { margin-top: 8px; font-size: 13px; } .legend div { margin: 2px 0; }
  .legend span { display: inline-block; width: 12px; height: 12px; border-radius: 3px; margin-right: 6px; vertical-align: -1px; }
  #pivot { position: absolute; width: 10px; height: 10px; margin: -5px 0 0 -5px; border-radius: 50%; background: var(--accent); border: 2px solid #fff; pointer-events: none; display: none; }
  .marker { position: absolute; transform: translate(-50%, -50%); pointer-events: none; }
  @media (max-width: 760px) { #app { grid-template-columns: 1fr; grid-template-rows: 62% 38%; }
                              #side { border-left: 0; border-top: 1px solid var(--line); } }
</style>
</head>
<body>
<div id="app">
  <div id="main">
    <div id="bar">
      __LOGO__
      <div class="group" id="views"></div>
      <div class="group" id="style" title="How surfaces are drawn">
        <button data-style="solid" class="on">Solid</button><button data-style="xray">See-through</button><button data-style="wire">Wireframe</button></div>
      <div class="group" id="std" title="Standard views">
        <button data-v="iso">Iso</button><button data-v="front">Front</button><button data-v="top">Top</button><button data-v="right">Right</button><button id="reset" title="Fit the whole part (F, or double-click)">Fit</button></div>
      <div class="group">
        <label>Cut <select id="axis"><option value="">off</option><option>X</option><option>Y</option><option>Z</option></select></label>
        <label><input id="cut" type="range" min="0" max="1000" value="500" disabled></label>
      </div>
      <div class="group"><button id="measure">Measure</button></div>
      __THEME_BUTTON__
    </div>
    <div id="stage" class="mat">
      <div id="measure-out"></div>
      <div id="pivot"></div>
    </div>
  </div>
  <aside id="side">
    <h1 id="title"></h1>
    <div class="muted" id="summary"></div>
    <div class="legend" id="legend"></div>
    <h3>Changes</h3>
    <ol id="findings"></ol>
    <p class="muted">Drag to rotate around the point under the mouse · right- or middle-drag (or Shift+drag) to pan ·
      scroll to zoom toward the mouse · double-click or F to fit · S toggles see-through. Units: mm.</p>
  </aside>
</div>
<script type="importmap">
{ "imports": { "three": "__THREE_URL__" } }
</script>
<script id="data" type="application/json">__DATA__</script>
<script type="module">
import * as THREE from "three";

const data = JSON.parse(document.getElementById("data").textContent);
const stage = document.getElementById("stage");
document.getElementById("title").textContent = data.title;
document.getElementById("summary").textContent = data.summary;
document.getElementById("legend").innerHTML = (data.technical ? data.legendTechnical : data.legend).map(([c, l]) => `<div><span style="background:${c}"></span>${l}</div>`).join("");

const decode = (b64, Type) => { const bin = atob(b64); const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i); return new Type(bytes.buffer); };

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });  // see-through: the mat shows behind the model
renderer.setPixelRatio(window.devicePixelRatio);
renderer.localClippingEnabled = true;
stage.appendChild(renderer.domElement);
const scene = new THREE.Scene();
scene.background = null;  // the page's cutting mat (light or dark) shows through the canvas
scene.add(new THREE.HemisphereLight(0xffffff, 0x8899aa, 1.6));
const key = new THREE.DirectionalLight(0xffffff, 1.6); scene.add(key);

const [lo, hi] = data.bounds.map(v => new THREE.Vector3(...v));
const center = lo.clone().add(hi).multiplyScalar(0.5);
const radius = Math.max(hi.clone().sub(lo).length() / 2, 1e-6);
const camera = new THREE.PerspectiveCamera(35, 1, radius / 1000, radius * 100);
// CAD-style navigation (as in SolidWorks / Fusion / Onshape): rotate around the point under the
// mouse, Z stays up while turning left-right, no lock at the top or bottom, zoom toward the mouse.
const target = center.clone();   // the point the view is centred on
const STD = { iso: [[1, -1, 0.8], [0, 0, 1]], front: [[0, -1, 0], [0, 0, 1]], top: [[0, 0, 1], [0, 1, 0]],
              right: [[1, 0, 0], [0, 0, 1]] };
function fitDistance() {
  const vfov = THREE.MathUtils.degToRad(camera.fov) / 2;
  const hfov = Math.atan(Math.tan(vfov) * camera.aspect);
  return radius * 1.15 / Math.sin(Math.min(vfov, hfov));
}
function setView(name) {
  const [dir, up] = STD[name];
  target.copy(center);
  camera.position.copy(center).add(new THREE.Vector3(...dir).normalize().multiplyScalar(fitDistance()));
  camera.up.set(...up); camera.lookAt(target);
}
function resetView() {  // fit the whole part, keeping the current direction
  const back = camera.position.clone().sub(target);
  if (back.lengthSq() === 0) return setView("iso");
  target.copy(center); camera.position.copy(center).add(back.normalize().multiplyScalar(fitDistance()));
}
setView("iso");

const clip = new THREE.Plane(new THREE.Vector3(1, 0, 0), 0);
const groups = {};
// The page's part shapes, each decoded once and shared by every view and copy that uses it.
const shapeCache = new Map();
function shapeOf(i) {
  if (!shapeCache.has(i)) {
    const s = data.shapes[i], geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(decode(s.positions, Float32Array), 3));
    shapeCache.set(i, { geom, edges: s.edges ? decode(s.edges, Float32Array) : null });
  }
  return shapeCache.get(i);
}
for (const [name, layers] of Object.entries(data.views)) {
  const group = new THREE.Group();
  for (const layer of layers) {
    const mat = new THREE.MeshStandardMaterial({ color: layer.colors ? 0xffffff : new THREE.Color(...layer.color),
      vertexColors: !!layer.colors, flatShading: true, roughness: 0.7, metalness: 0, side: THREE.DoubleSide,
      transparent: layer.opacity < 1, opacity: layer.opacity, depthWrite: layer.opacity >= 1,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
    let edges = layer.edges ? decode(layer.edges, Float32Array) : null;
    if (layer.pieces) {
      // An assembly: each part definition once, drawn at every copy's placement; its edges placed here.
      const lines = [];
      for (const piece of layer.pieces) {
        const shape = shapeOf(piece.shape), geom = shape.geom;
        const rows = decode(piece.placements, Float32Array), copies = rows.length / 12;
        const mesh = new THREE.InstancedMesh(geom, mat, copies), m = new THREE.Matrix4();
        for (let i = 0; i < copies; i++) {
          const r = rows.subarray(12 * i, 12 * i + 12);
          mesh.setMatrixAt(i, m.set(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], 0, 0, 0, 1));
        }
        mesh.computeBoundingSphere(); mesh.frustumCulled = false;
        group.add(mesh);
        if (!shape.edges) continue;
        const local = shape.edges, n = local.length / 3;
        const out = new Float32Array(local.length * copies);
        for (let i = 0; i < copies; i++) {
          const r = rows.subarray(12 * i, 12 * i + 12);
          for (let k = 0, o = i * local.length; k < n; k++, o += 3) {
            const x = local[3 * k], y = local[3 * k + 1], z = local[3 * k + 2];
            out[o] = r[0] * x + r[1] * y + r[2] * z + r[3];
            out[o + 1] = r[4] * x + r[5] * y + r[6] * z + r[7];
            out[o + 2] = r[8] * x + r[9] * y + r[10] * z + r[11];
          }
        }
        lines.push(out);
      }
      if (lines.length) {
        edges = new Float32Array(lines.reduce((s, a) => s + a.length, 0));
        let at = 0; for (const a of lines) { edges.set(a, at); at += a.length; }
      }
    } else {
      const geom = new THREE.BufferGeometry();
      geom.setAttribute("position", new THREE.BufferAttribute(decode(layer.positions, Float32Array), 3));
      geom.setIndex(new THREE.BufferAttribute(decode(layer.indices, Uint32Array), 1));
      if (layer.colors) geom.setAttribute("color", new THREE.BufferAttribute(decode(layer.colors, Float32Array), 3));
      geom.computeVertexNormals();
      group.add(new THREE.Mesh(geom, mat));
    }
    if (edges) {
      const eg = new THREE.BufferGeometry();
      eg.setAttribute("position", new THREE.BufferAttribute(edges, 3));
      const lineMat = new THREE.LineBasicMaterial({ color: data.edgeColor,
        transparent: layer.opacity < 1, opacity: Math.min(1, layer.opacity + 0.25) });
      // Wireframe draws the lines in the surface's own colour (added green, removed red, part grey).
      lineMat.userData.wireColor = layer.colors ? "#9ca3af" : new THREE.Color(...layer.color).getHexString();
      group.add(new THREE.LineSegments(eg, lineMat));
    }
  }
  groups[name] = group;
  scene.add(group);
}
// Overlay: the old version as a red ghost over the new one.
if (groups.before && groups.after) {
  const ghost = groups.before.clone(true);
  ghost.traverse(o => { if (o.material) { o.material = o.material.clone(); o.material.transparent = true;
    o.material.opacity = o.isLineSegments ? 0.35 : 0.3; o.material.depthWrite = false;
    // Drawn slightly toward the camera: where nothing changed, the ghost and the new part share
    // surfaces exactly and would otherwise flicker against each other.
    o.material.polygonOffset = true; o.material.polygonOffsetFactor = -2; o.material.polygonOffsetUnits = -2;
    if (o.isMesh) o.material.color = new THREE.Color(0.86, 0.22, 0.2); } });
  const overlay = new THREE.Group(); overlay.add(ghost, groups.after.clone(true));
  groups.overlay = overlay; scene.add(overlay);
}
for (const o of Object.values(groups)) o.traverse(m => { if (m.material) m.material.clippingPlanes = []; });

const labels = { before: "Before", after: "After", overlay: "Overlay", diff: "Difference" };
const viewBar = document.getElementById("views");
const order = ["before", "after", "overlay", "diff"].filter(n => groups[n]);
function show(name) {
  for (const [n, g] of Object.entries(groups)) g.visible = n === name;
  for (const b of viewBar.children) b.classList.toggle("on", b.dataset.view === name);
}
for (const n of order) { const b = document.createElement("button"); b.textContent = labels[n]; b.dataset.view = n;
  b.onclick = () => show(n); viewBar.appendChild(b); }
show(groups.diff ? "diff" : order[order.length - 1]);

// Section plane.
const axisSel = document.getElementById("axis"), cut = document.getElementById("cut");
function applyCut() {
  const axis = axisSel.value; cut.disabled = !axis;
  const planes = axis ? [clip] : [];
  if (axis) { const i = "XYZ".indexOf(axis); const n = new THREE.Vector3(); n.setComponent(i, -1);
    const t = cut.value / 1000; clip.normal.copy(n); clip.constant = lo.getComponent(i) + t * (hi.getComponent(i) - lo.getComponent(i)); }
  for (const g of Object.values(groups)) g.traverse(m => { if (m.material) m.material.clippingPlanes = planes; });
}
axisSel.onchange = applyCut; cut.oninput = applyCut;

// Findings: numbered markers that follow the model, and a list that flies the camera to each.
const markers = [];
const list = document.getElementById("findings");
for (const f of data.findings) {
  const li = document.createElement("li"); li.className = "finding";
  li.innerHTML = `<span class="num">${f.n}</span><span></span>`; li.lastChild.textContent = data.technical && f.tech ? f.tech : f.what;
  list.appendChild(li);
  if (!f.at) continue;
  const el = document.createElement("div"); el.className = "marker num"; el.textContent = f.n; stage.appendChild(el);
  const p = new THREE.Vector3(...f.at); markers.push([el, p]);
  li.onclick = () => { const d = camera.position.clone().sub(target).normalize().multiplyScalar(radius * 0.9);
    target.copy(p); camera.position.copy(p).add(d); };
}
if (!data.findings.length) list.innerHTML = '<li class="muted">Nothing changed.</li>';

// Surfaces: solid, see-through (X-ray: every surface faint, all edges visible) or wireframe.
let style = "solid";
function applyStyle() {
  for (const g of Object.values(groups)) g.traverse(o => {
    if (!o.material) return;
    const m = o.material, base = (m.userData.base ??= { opacity: m.opacity, transparent: m.transparent, depthWrite: m.depthWrite });
    if (o.isMesh) {
      m.visible = style !== "wire";
      m.transparent = style === "xray" || base.transparent;
      m.opacity = style === "xray" ? Math.min(base.opacity, 0.28) : base.opacity;
      m.depthWrite = style === "xray" ? false : base.depthWrite;
    } else {
      base.color ??= m.color.getHex();
      m.color.set(style === "wire" ? "#" + String(m.userData.wireColor).replace("#", "") : base.color);
      m.transparent = base.transparent; m.opacity = style === "solid" ? base.opacity : Math.max(base.opacity, 0.9);
    }
    m.needsUpdate = true;
  });
  for (const b of document.querySelectorAll("#style button")) b.classList.toggle("on", b.dataset.style === style);
}
for (const b of document.querySelectorAll("#style button")) b.onclick = () => { style = b.dataset.style; applyStyle(); };
for (const b of document.querySelectorAll("#std button[data-v]")) b.onclick = () => setView(b.dataset.v);
document.getElementById("reset").onclick = resetView;

// Picking: the visible surface under a screen point (or null).
const ray = new THREE.Raycaster();
function pick(clientX, clientY) {
  const r = renderer.domElement.getBoundingClientRect();
  ray.setFromCamera(new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1), camera);
  const visible = Object.values(groups).filter(g => g.visible);
  const hit = ray.intersectObjects(visible, true).find(h => h.object.isMesh && !isClipped(h.point));
  return hit ? hit.point.clone() : null;
}
function isClipped(p) { return !!axisSel.value && clip.distanceToPoint(p) < 0; }
// Where the view plane through the target meets the ray under the mouse: used when nothing is hit.
function onTargetPlane(clientX, clientY) {
  const r = renderer.domElement.getBoundingClientRect();
  ray.setFromCamera(new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1), camera);
  const n = camera.getWorldDirection(new THREE.Vector3());
  const out = new THREE.Vector3();
  return ray.ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(n, target), out) ? out : target.clone();
}

const ROT = 0.006;  // radians per pixel
function orbit(dx, dy, pivot) {
  const turn = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 0, 1), -dx * ROT);
  const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion);
  const tilt = new THREE.Quaternion().setFromAxisAngle(right, -dy * ROT);
  const q = turn.multiply(tilt);
  for (const v of [camera.position, target]) v.sub(pivot).applyQuaternion(q).add(pivot);
  camera.quaternion.premultiply(q);
}
function pan(dx, dy) {
  const dist = camera.position.distanceTo(target);
  const perPixel = 2 * dist * Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2) / stage.clientHeight;
  const move = new THREE.Vector3(-dx * perPixel, dy * perPixel, 0).applyQuaternion(camera.quaternion);
  camera.position.add(move); target.add(move);
}
function zoomAt(factor, point) {  // factor < 1 moves closer; the point under the mouse stays put
  const toCam = camera.position.clone().sub(point);
  if (factor < 1 && toCam.length() < radius * 1e-3) return;
  camera.position.copy(point).add(toCam.multiplyScalar(factor));
  target.sub(point).multiplyScalar(factor).add(point);
}

// Pointer handling: left = rotate, right / middle / Shift+left = pan, two fingers = pinch-zoom and pan.
const el = renderer.domElement, pivotDot = document.getElementById("pivot");
const pointers = new Map();
let drag = null, moved = 0, lastPinch = null;
el.addEventListener("contextmenu", e => e.preventDefault());
el.addEventListener("pointerdown", e => {
  el.setPointerCapture(e.pointerId); pointers.set(e.pointerId, [e.clientX, e.clientY]); moved = 0;
  if (pointers.size === 2) { drag = null; lastPinch = null; pivotDot.style.display = "none"; return; }
  const panning = e.button === 1 || e.button === 2 || e.shiftKey;
  drag = { mode: panning ? "pan" : "orbit", x: e.clientX, y: e.clientY,
           pivot: panning ? null : (pick(e.clientX, e.clientY) || target.clone()) };
  if (drag.pivot) { const r = el.getBoundingClientRect(); pivotDot.style.left = `${e.clientX - r.left}px`;
    pivotDot.style.top = `${e.clientY - r.top}px`; pivotDot.style.display = "block"; }
});
el.addEventListener("pointermove", e => {
  if (!pointers.has(e.pointerId)) return;
  pointers.set(e.pointerId, [e.clientX, e.clientY]);
  if (pointers.size === 2) {
    const [[x1, y1], [x2, y2]] = [...pointers.values()];
    const now = { d: Math.hypot(x2 - x1, y2 - y1), x: (x1 + x2) / 2, y: (y1 + y2) / 2 };
    if (lastPinch) { pan(now.x - lastPinch.x, now.y - lastPinch.y);
      zoomAt(lastPinch.d / Math.max(now.d, 1), pick(now.x, now.y) || onTargetPlane(now.x, now.y)); }
    lastPinch = now; moved += 10; return;
  }
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y; drag.x = e.clientX; drag.y = e.clientY;
  moved += Math.abs(dx) + Math.abs(dy);
  if (drag.mode === "pan") pan(dx, dy); else orbit(dx, dy, drag.pivot);
  if (drag.pivot) { const v = drag.pivot.clone().project(camera);
    pivotDot.style.left = `${(v.x + 1) / 2 * stage.clientWidth}px`; pivotDot.style.top = `${(1 - v.y) / 2 * stage.clientHeight}px`; }
});
function endPointer(e) { pointers.delete(e.pointerId); if (pointers.size < 2) lastPinch = null;
  if (!pointers.size) { drag = null; pivotDot.style.display = "none"; } }
el.addEventListener("pointerup", endPointer); el.addEventListener("pointercancel", endPointer);
el.addEventListener("wheel", e => {
  e.preventDefault();
  const step = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
  zoomAt(Math.exp(Math.max(-0.5, Math.min(0.5, step * 0.0015))), pick(e.clientX, e.clientY) || onTargetPlane(e.clientX, e.clientY));
}, { passive: false });
el.addEventListener("dblclick", resetView);
window.addEventListener("keydown", e => {
  if (e.target.closest && e.target.closest("input, select, textarea")) return;
  if (e.key === "f" || e.key === "F") resetView();
  if (e.key === "s" || e.key === "S") { style = style === "xray" ? "solid" : "xray"; applyStyle(); }
});

// Measure: click two points on the model.
let measuring = false, picks = [], line = null;
const out = document.getElementById("measure-out");
document.getElementById("measure").onclick = e => { measuring = !measuring; e.target.classList.toggle("on", measuring);
  picks = []; if (line) { scene.remove(line); line = null; } out.style.display = measuring ? "block" : "none";
  out.textContent = "Click the first point"; };
el.addEventListener("click", e => {
  if (!measuring || moved > 4) return;  // the end of a drag isn't a pick
  const point = pick(e.clientX, e.clientY);
  if (!point) return;
  picks.push(point); if (picks.length > 2) picks = [point];
  if (line) { scene.remove(line); line = null; }
  if (picks.length === 2) {
    line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(picks), new THREE.LineBasicMaterial({ color: 0xE8762C, depthTest: false }));
    scene.add(line);
    const d = picks[0].distanceTo(picks[1]);
    out.textContent = `${d.toFixed(d < 1 ? 4 : 3)} mm  (Δ ${picks[1].clone().sub(picks[0]).toArray().map(v => v.toFixed(3)).join(", ")})`;
  } else out.textContent = "Click the second point";
});

function resize() { const w = stage.clientWidth, h = stage.clientHeight; renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix(); }
new ResizeObserver(resize).observe(stage); resize(); setView("iso");
renderer.setAnimationLoop(() => {
  key.position.copy(camera.position);
  renderer.render(scene, camera);
  for (const [el, p] of markers) { const v = p.clone().project(camera);
    el.style.left = `${(v.x + 1) / 2 * stage.clientWidth}px`; el.style.top = `${(1 - v.y) / 2 * stage.clientHeight}px`;
    el.style.display = v.z < 1 ? "grid" : "none"; }
});
window.theseusReady = true;
</script>
</body>
</html>
"""
