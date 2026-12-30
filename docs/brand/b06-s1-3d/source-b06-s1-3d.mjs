import fs from 'node:fs'
const folder = 'C:/Users/Reality/AppData/Local/Temp/opencode/aifab-brand'
const dest =
  'D:/Engineering-Project/Virtual Path/virtual-path-ai-fab/docs/brand/b06-s1-3d'
fs.mkdirSync(dest, { recursive: true })

const K = 1.473684,
  CX = 256,
  CY = 256
const T = ([x, y]) => [+(CX + (x - 210) * K).toFixed(2), +(CY + (y - 156) * K).toFixed(2)]
const to512 = arr => arr.map(T)
const pts = arr => arr.map(p => p.join(',')).join(' ')
const area = p => {
  let s = 0
  for (let i = 0; i < p.length; i++) {
    const a = p[i],
      b = p[(i + 1) % p.length]
    s += a[0] * b[1] - b[0] * a[1]
  }
  return s / 2
}
const cw = p => (area(p) > 0 ? p : [...p].reverse())
const add = (p, v) => [p[0] + v[0], p[1] + v[1]]
const sub = (p, v) => [p[0] - v[0], p[1] - v[1]]
const norm = v => {
  const l = Math.hypot(v[0], v[1])
  return [v[0] / l, v[1] / l]
}
function chamfer(poly, idxs, c) {
  const n = poly.length,
    out = []
  for (let i = 0; i < n; i++) {
    const V = poly[i],
      prev = poly[(i - 1 + n) % n],
      next = poly[(i + 1) % n]
    if (idxs.includes(i)) {
      const d1 = norm(sub(prev, V)),
        d2 = norm(sub(next, V))
      out.push([V[0] + d1[0] * c, V[1] + d1[1] * c])
      out.push([V[0] + d2[0] * c, V[1] + d2[1] * c])
    } else out.push(V)
  }
  return out
}

function wallQuads(poly, dir, sign) {
  const r = cw(poly),
    out = []
  const n = r.length
  for (let i = 0; i < n; i++) {
    const a = r[i],
      b = r[(i + 1) % n]
    const dx = b[0] - a[0],
      dy = b[1] - a[1]
    const nx = dy,
      ny = -dx
    if ((nx * dir[0] + ny * dir[1]) * sign > 1e-6)
      out.push({ a, b, quad: [a, b, add(b, dir), add(a, dir)], nx, ny })
  }
  return out
}
function raisedSides(base, E) {
  const r = cw(base),
    out = []
  const n = r.length
  for (let i = 0; i < n; i++) {
    const a = r[i],
      b = r[(i + 1) % n]
    const dx = b[0] - a[0],
      dy = b[1] - a[1]
    const nx = dy,
      ny = -dx
    if (nx * E[0] + ny * E[1] < -1e-6)
      out.push({
        a,
        b,
        quad: [a, b, add(b, E), add(a, E)],
        nx,
        ny,
        vertical: Math.abs(dy) > Math.abs(dx),
      })
  }
  return out
}

const SLAB = [
  [96, 42],
  [286, 42],
  [324, 80],
  [324, 270],
  [134, 270],
  [96, 232],
]
const PANEL = [
  [150, 92],
  [278, 92],
  [296, 110],
  [296, 228],
  [168, 228],
  [150, 210],
]
const WHITE = [
  [166, 108],
  [280, 108],
  [280, 148],
  [206, 148],
  [206, 212],
  [166, 212],
]
const BLUE = [
  [206, 164],
  [280, 164],
  [280, 196],
  [240, 196],
  [224, 212],
  [206, 212],
]

const F_NUDGE = [3.5 / K, -3.0 / K]
const CUT = 14 / K
const WHITE_N = chamfer(
  WHITE.map(([x, y]) => [x + F_NUDGE[0], y + F_NUDGE[1]]),
  [1, 5],
  CUT,
)
const BLUE_N = chamfer(
  BLUE.map(([x, y]) => [x + F_NUDGE[0], y + F_NUDGE[1]]),
  [1, 2],
  CUT,
)
const slab = to512(SLAB),
  panel = to512(PANEL),
  whiteF = to512(WHITE_N),
  blueArm = to512(BLUE_N)

const DEFS = id => `<defs>
    <linearGradient id="${id}top" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFB35E"/><stop offset="1" stop-color="#FF9838"/></linearGradient>
    <linearGradient id="${id}chamfer" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FFA044"/><stop offset="1" stop-color="#F47A22"/></linearGradient>
    <linearGradient id="${id}right" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#E85618"/><stop offset="1" stop-color="#B2370A"/></linearGradient>
    <linearGradient id="${id}of" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FF8A2A"/><stop offset="1" stop-color="#FF5214"/></linearGradient>
    <linearGradient id="${id}wf" x1="0" y1="0" x2=".7" y2="1"><stop offset="0" stop-color="#FFFFFF"/><stop offset="1" stop-color="#EEF3FB"/></linearGradient>
    <linearGradient id="${id}bf" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#5F90FF"/><stop offset="1" stop-color="#2253F5"/></linearGradient>
  </defs>`
const slabSideFill = (s, id) => {
  if (Math.abs(s.ny) > Math.abs(s.nx)) return `url(#${id}top)`
  if (s.nx > 0 && s.ny < 0) return `url(#${id}chamfer)`
  return `url(#${id}right)`
}
const fSide = (kind, q) => {
  const ax = Math.abs(q.nx),
    ay = Math.abs(q.ny)
  if (kind === 'w')
    return ay > ax * 1.4 ? '#E6ECF7' : ax > ay * 1.4 ? '#B4C3DA' : '#CFDAEB'
  return ay > ax * 1.4 ? '#6D9AFF' : ax > ay * 1.4 ? '#1637BB' : '#4C7CFF'
}

function obliqueSVG(id = 'o', target = 412) {
  const Ds = [34, -28],
    E = [-7, 6]
  const slabSides = wallQuads(slab, Ds, 1)
  const wSides = raisedSides(whiteF, E),
    bSides = raisedSides(blueArm, E)
  const xs = [...slab, ...slab.map(p => add(p, Ds))].map(p => p[0])
  const ys = [...slab, ...slab.map(p => add(p, Ds))].map(p => p[1])
  const w = Math.max(...xs) - Math.min(...xs),
    h = Math.max(...ys) - Math.min(...ys)
  const s = +(target / Math.max(w, h)).toFixed(4)
  const dx = +(CX - (Math.min(...xs) + Math.max(...xs)) / 2).toFixed(2)
  const dy = +(CY - (Math.min(...ys) + Math.max(...ys)) / 2).toFixed(2)
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  ${DEFS(id)}
  <g transform="translate(${CX} ${CY}) scale(${s}) translate(${-CX} ${-CY})">
    <g transform="translate(${dx} ${dy})">
      ${slabSides.map(q => `<polygon points="${pts(q.quad)}" fill="${slabSideFill(q, id)}"/>`).join('')}
      <polygon points="${pts(slab)}" fill="url(#${id}of)"/>
      <polygon points="${pts(panel)}" fill="#050505"/>
      ${wSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('w', q)}"/>`).join('')}
      <polygon points="${pts(whiteF.map(p => add(p, E)))}" fill="url(#${id}wf)"/>
      ${bSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('b', q)}"/>`).join('')}
      <polygon points="${pts(blueArm.map(p => add(p, E)))}" fill="url(#${id}bf)"/>
    </g>
  </g>
</svg>`
}

function dimetricSVG(id = 'c', opts = {}) {
  const yaw = opts.yaw ?? (14 * Math.PI) / 180
  const pitch = opts.pitch ?? (34 * Math.PI) / 180
  const dUnit = opts.depth ?? 32
  const tUnit = opts.raise ?? 6
  const target = opts.target ?? 412
  const P = ([x, y]) => [(x - 210) * Math.cos(yaw), (x - 210) * Math.sin(yaw) + (y - 156)]
  const Ds = [Math.cos(pitch) * dUnit, -Math.sin(pitch) * dUnit]
  const E = [-Math.cos(pitch) * tUnit, Math.sin(pitch) * tUnit]
  const slab0 = SLAB.map(P),
    panel0 = PANEL.map(P),
    white0 = WHITE_N.map(P),
    blue0 = BLUE_N.map(P)
  const allPts = [
    ...slab0,
    ...slab0.map(p => add(p, Ds)),
    ...white0.map(p => add(p, E)),
    ...blue0.map(p => add(p, E)),
  ]
  const xmin = Math.min(...allPts.map(p => p[0])),
    xmax = Math.max(...allPts.map(p => p[0]))
  const ymin = Math.min(...allPts.map(p => p[1])),
    ymax = Math.max(...allPts.map(p => p[1]))
  const scale = Math.min(target / (xmax - xmin), target / (ymax - ymin))
  const ox = CX - ((xmin + xmax) / 2) * scale,
    oy = CY - ((ymin + ymax) / 2) * scale
  const Q = p => [+(p[0] * scale + ox).toFixed(2), +(p[1] * scale + oy).toFixed(2)]
  const slabP = slab0.map(Q),
    panelP = panel0.map(Q),
    whiteP = white0.map(Q),
    blueP = blue0.map(Q)
  const D = Ds.map(v => +(v * scale).toFixed(2)),
    Ep = E.map(v => +(v * scale).toFixed(2))
  const slabSides = wallQuads(slabP, D, 1)
  const wSides = raisedSides(whiteP, Ep),
    bSides = raisedSides(blueP, Ep)
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  ${DEFS(id)}
  <g>
    ${slabSides.map(q => `<polygon points="${pts(q.quad)}" fill="${slabSideFill(q, id)}"/>`).join('')}
    <polygon points="${pts(slabP)}" fill="url(#${id}of)"/>
    <polygon points="${pts(panelP)}" fill="#050505"/>
    ${wSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('w', q)}"/>`).join('')}
    <polygon points="${pts(whiteP.map(p => add(p, Ep)))}" fill="url(#${id}wf)"/>
    ${bSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('b', q)}"/>`).join('')}
    <polygon points="${pts(blueP.map(p => add(p, Ep)))}" fill="url(#${id}bf)"/>
  </g>
</svg>`
}

const OPT_A = { id: 'da' }
const OPT_B = {
  id: 'db',
  yaw: (14 * Math.PI) / 180,
  pitch: (34 * Math.PI) / 180,
  depth: 32,
  raise: 6,
}
const OPT_C = {
  id: 'dc',
  yaw: (24 * Math.PI) / 180,
  pitch: (38 * Math.PI) / 180,
  depth: 34,
  raise: 6,
}

const svgA = obliqueSVG('a'),
  svgB = dimetricSVG('b', OPT_B),
  svgC = dimetricSVG('c', OPT_C)
fs.writeFileSync(dest + '/b06-3d-a-oblique.svg', svgA)
fs.writeFileSync(dest + '/b06-3d-b-dimetric-14.svg', svgB)
fs.writeFileSync(dest + '/b06-3d-c-dimetric-24.svg', svgC)

const card = (num, title, note, svg) =>
  `<div class="card"><div class="cap"><span><b>${num}</b>${title}</span><em>${note}</em></div><div class="art">${svg}</div><div class="wm"><span class="brand">AI<i>-</i>FAB</span><span class="sub">Virtual Path · CAD × AI</span></div></div>`
const html = `<!doctype html><html><head><meta charset="utf-8"><style>
@font-face{font-family:'SG';src:url('fonts/SpaceGrotesk.ttf');font-weight:300 700;}
@font-face{font-family:'InterX';src:url('fonts/Inter.ttf');font-weight:100 900;}
*{box-sizing:border-box}html,body{margin:0;padding:0;}
body{width:1480px;background:#050505;padding:32px;font-family:'SG',sans-serif;color:#fff;}
.head{display:flex;justify-content:space-between;align-items:flex-end;margin:0 6px 22px;}
.head .t{font-weight:700;font-size:34px;letter-spacing:-.02em;}
.head .s{font-family:'InterX';font-weight:700;font-size:11px;letter-spacing:.22em;color:#FF7A2A;text-transform:uppercase;margin-top:5px;}
.head .r{font-family:'InterX';font-weight:700;font-size:10.5px;letter-spacing:.2em;color:#8E8E8E;text-align:right;line-height:1.7;text-transform:uppercase;}
.grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:22px;}
.card{background:#080808;border:1px solid #1E1E1E;height:590px;display:flex;flex-direction:column;min-width:0;overflow:hidden;}
.cap{font-family:'InterX';font-weight:700;font-size:10.5px;letter-spacing:.13em;color:#FF7A2A;text-transform:uppercase;padding:17px 20px;border-bottom:1px solid #161616;display:flex;justify-content:space-between;gap:10px;align-items:baseline;}
.cap b{font-family:'SG';font-weight:700;font-size:15px;letter-spacing:0;color:#FF7A2A;margin-right:8px;}
.cap em{font-style:normal;color:#8E8E8E;font-weight:600;font-size:9px;letter-spacing:.12em;white-space:nowrap;}
.art{flex:1;display:flex;align-items:center;justify-content:center;min-height:0;}
.art svg{width:440px;height:440px;display:block;}
.wm{display:flex;align-items:baseline;justify-content:space-between;padding:0 20px 16px;font-family:'InterX';}
.wm .brand{font-family:'SG';font-weight:700;font-size:28px;letter-spacing:.03em;line-height:.85;}
.wm .brand i{font-style:normal;color:#FF5A1F;}
.wm .sub{font-weight:600;font-size:8.5px;letter-spacing:.2em;color:#8E8E8E;text-transform:uppercase;}
</style></head><body>
<div class="head"><div><div class="t">B06-S1 · 3D vector logo</div><div class="s">flat geometric faces · extruded slab · raised F · diagonal corners cut 45° · centered</div></div><div class="r">black × orange × blue × white<br/>vector 3D · no render effects</div></div>
<div class="grid">
  ${card('A', 'OBLIQUE SLAB', 'FRONT FACE + DEPTH', svgA)}
  ${card('B', 'DIMETRIC 14°', 'BALANCED · RECOMMENDED', svgB)}
  ${card('C', 'DIMETRIC 24°', 'DEEPER ANGLE', svgC)}
</div>
</body></html>`
fs.writeFileSync(folder + '/b06-s1-3d-board.html', html)
console.log('built 3d final')
