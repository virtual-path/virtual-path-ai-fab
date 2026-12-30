import fs from 'node:fs'
const folder = 'C:/Users/Reality/AppData/Local/Temp/opencode/aifab-brand'
const baseDest =
  'D:/Engineering-Project/Virtual Path/virtual-path-ai-fab/docs/brand/b06-s1-3d/colorways'
fs.mkdirSync(baseDest, { recursive: true })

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
      out.push({ a, b, quad: [a, b, add(b, E), add(a, E)], nx, ny })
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
  CUT
)
const BLUE_N = chamfer(
  BLUE.map(([x, y]) => [x + F_NUDGE[0], y + F_NUDGE[1]]),
  [1, 2],
  CUT
)
const slab = to512(SLAB),
  panel = to512(PANEL),
  whiteF = to512(WHITE_N),
  blueArm = to512(BLUE_N)

function defs(p, id) {
  const g = (key, stops) =>
    `<linearGradient id="${id}${key}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${stops[0]}"/><stop offset="1" stop-color="${stops[1]}"/></linearGradient>`
  const gt = (key, stops, dir = 'h') =>
    `<linearGradient id="${id}${key}" x1="0" y1="0" x2="${dir === 'h' ? '1' : '0'}" y2="${dir === 'h' ? '0' : '1'}"><stop offset="0" stop-color="${stops[0]}"/><stop offset="1" stop-color="${stops[1]}"/></linearGradient>`
  return `<defs>
    ${gt('top', p.slab.top, 'h')}
    ${g('chamfer', p.slab.chamfer)}
    ${gt('right', p.slab.right, 'v')}
    ${g('of', p.slab.front)}
    ${g('wf', p.whiteF.front)}
    ${g('bf', p.arm.front)}
  </defs>`
}
const slabSideFill = (q, p, id) =>
  Math.abs(q.ny) > Math.abs(q.nx)
    ? `url(#${id}top)`
    : q.nx > 0 && q.ny < 0
      ? `url(#${id}chamfer)`
      : `url(#${id}right)`
const fSide = (kind, q, p) => {
  const ax = Math.abs(q.nx),
    ay = Math.abs(q.ny)
  const t = kind === 'w' ? p.whiteF : p.arm
  return ay > ax * 1.4 ? t.top : ax > ay * 1.4 ? t.right : t.diag
}

function markOblique(p, id, target = 412) {
  const Ds = [34, -28],
    E = [-7, 6]
  const slabSides = wallQuads(slab, Ds, 1)
  const wSides = raisedSides(whiteF, E),
    bSides = raisedSides(blueArm, E)
  const xs = [...slab, ...slab.map(q => add(q, Ds))].map(q => q[0])
  const ys = [...slab, ...slab.map(q => add(q, Ds))].map(q => q[1])
  const w = Math.max(...xs) - Math.min(...xs),
    h = Math.max(...ys) - Math.min(...ys)
  const s = +(target / Math.max(w, h)).toFixed(4)
  const dx = +(CX - (Math.min(...xs) + Math.max(...xs)) / 2).toFixed(2)
  const dy = +(CY - (Math.min(...ys) + Math.max(...ys)) / 2).toFixed(2)
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  ${defs(p, id)}
  <g transform="translate(${CX} ${CY}) scale(${s}) translate(${-CX} ${-CY})">
    <g transform="translate(${dx} ${dy})">
      ${slabSides.map(q => `<polygon points="${pts(q.quad)}" fill="${slabSideFill(q, p, id)}"/>`).join('')}
      <polygon points="${pts(slab)}" fill="url(#${id}of)"/>
      <polygon points="${pts(panel)}" fill="${p.window}"/>
      ${wSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('w', q, p)}"/>`).join('')}
      <polygon points="${pts(whiteF.map(q => add(q, E)))}" fill="url(#${id}wf)"/>
      ${bSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('b', q, p)}"/>`).join('')}
      <polygon points="${pts(blueArm.map(q => add(q, E)))}" fill="url(#${id}bf)"/>
    </g>
  </g>
</svg>`
}

function markDimetric(p, id, opts = {}) {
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
    ...slab0.map(q => add(q, Ds)),
    ...white0.map(q => add(q, E)),
    ...blue0.map(q => add(q, E)),
  ]
  const xmin = Math.min(...allPts.map(q => q[0])),
    xmax = Math.max(...allPts.map(q => q[0]))
  const ymin = Math.min(...allPts.map(q => q[1])),
    ymax = Math.max(...allPts.map(q => q[1]))
  const scale = Math.min(target / (xmax - xmin), target / (ymax - ymin))
  const ox = CX - ((xmin + xmax) / 2) * scale,
    oy = CY - ((ymin + ymax) / 2) * scale
  const Q = q => [+(q[0] * scale + ox).toFixed(2), +(q[1] * scale + oy).toFixed(2)]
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
  ${defs(p, id)}
  <g>
    ${slabSides.map(q => `<polygon points="${pts(q.quad)}" fill="${slabSideFill(q, p, id)}"/>`).join('')}
    <polygon points="${pts(slabP)}" fill="url(#${id}of)"/>
    <polygon points="${pts(panelP)}" fill="${p.window}"/>
    ${wSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('w', q, p)}"/>`).join('')}
    <polygon points="${pts(whiteP.map(q => add(q, Ep)))}" fill="url(#${id}wf)"/>
    ${bSides.map(q => `<polygon points="${pts(q.quad)}" fill="${fSide('b', q, p)}"/>`).join('')}
    <polygon points="${pts(blueP.map(q => add(q, Ep)))}" fill="url(#${id}bf)"/>
  </g>
</svg>`
}

// ---------------- palettes ----------------
const palettes = [
  {
    num: '01',
    slug: '01-orange-blue',
    name: 'ORANGE × BLUE',
    mode: 'DARK UI · ORIGINAL REFERENCE',
    theme: 'dark',
    ui: {
      bg: 'radial-gradient(120% 120% at 50% 0%, #161616 0%, #080808 62%, #050505 100%)',
      border: '#1E1E1E',
      text: '#FFFFFF',
      sub: '#8E8E8E',
      tag: '#FF7A2A',
      hy: '#FF5A1F',
      chipBorder: 'rgba(255,255,255,.12)',
    },
    slab: {
      front: ['#FF8A2A', '#FF5214'],
      top: ['#FFB35E', '#FF9838'],
      chamfer: ['#FFA044', '#F47A22'],
      right: ['#E85618', '#B2370A'],
    },
    window: '#050505',
    whiteF: { front: ['#FFFFFF', '#EEF3FB'], top: '#E6ECF7', right: '#B4C3DA', diag: '#CFDAEB' },
    arm: { front: ['#5F90FF', '#2253F5'], top: '#6D9AFF', right: '#1637BB', diag: '#4C7CFF' },
    swatches: [
      ['#FF6A1F', 'Slab'],
      ['#FFB35E', 'Top'],
      ['#050505', 'Window'],
      ['#F5F7FB', 'F'],
      ['#2F5CFF', 'Arm'],
    ],
  },
  {
    num: '02',
    slug: '02-path-blue',
    name: 'PATH BLUE',
    mode: 'LIGHT UI · SOFTWARE BLUE',
    theme: 'light',
    ui: {
      bg: 'linear-gradient(165deg, #FBFDFF 0%, #F0F6FB 52%, #E1ECF6 100%)',
      border: '#D3E1EE',
      text: '#06131F',
      sub: '#465C74',
      tag: '#1F6FB2',
      hy: '#1F6FB2',
      chipBorder: 'rgba(11,40,67,.14)',
    },
    slab: {
      front: ['#4AA6E0', '#1F6FB2'],
      top: ['#A9DFF8', '#54A9DC'],
      chamfer: ['#7BC9F0', '#2F86C4'],
      right: ['#175585', '#0B2843'],
    },
    window: '#06131F',
    whiteF: { front: ['#FFFFFF', '#EDF5FC'], top: '#DCEBF8', right: '#B6D0E7', diag: '#C9DDF0' },
    arm: { front: ['#8ED8F6', '#2F86C4'], top: '#C4ECFB', right: '#176092', diag: '#5FB5E2' },
    swatches: [
      ['#1F6FB2', 'Path Blue'],
      ['#2F86C4', 'Steel'],
      ['#54A9DC', 'Sky'],
      ['#67BBE9', 'Ice'],
      ['#06131F', 'Deep Ink'],
    ],
  },
  {
    num: '03',
    slug: '03-deep-ink',
    name: 'DEEP INK',
    mode: 'DARK UI · NIGHT BLUE',
    theme: 'dark',
    ui: {
      bg: 'radial-gradient(120% 120% at 50% 0%, #12314E 0%, #081B2E 48%, #06131F 100%)',
      border: '#16344F',
      text: '#EAF2FA',
      sub: '#9FB3C8',
      tag: '#67BBE9',
      hy: '#54A9DC',
      chipBorder: 'rgba(160,200,235,.18)',
    },
    slab: {
      front: ['#3B8FCB', '#174E80'],
      top: ['#8FD4F3', '#3E97D6'],
      chamfer: ['#5FB2E2', '#2F86C4'],
      right: ['#123B5C', '#071A2F'],
    },
    window: '#020A12',
    whiteF: { front: ['#FFFFFF', '#EEF6FD'], top: '#D9EBF9', right: '#B4CFE7', diag: '#C7DDF0' },
    arm: { front: ['#A5E7FA', '#54A9DC'], top: '#D2F3FD', right: '#1F6FB2', diag: '#67BBE9' },
    swatches: [
      ['#174E80', 'Navy Light'],
      ['#1F6FB2', 'Path Blue'],
      ['#54A9DC', 'Sky'],
      ['#67BBE9', 'Ice'],
      ['#06131F', 'Deep Ink'],
    ],
  },
  {
    num: '04',
    slug: '04-graphite',
    name: 'GRAPHITE SLATE',
    mode: 'LIGHT UI · NEUTRAL',
    theme: 'light',
    ui: {
      bg: 'linear-gradient(165deg, #FCFDFE 0%, #F2F6FA 52%, #E4ECF4 100%)',
      border: '#D6E0EA',
      text: '#0B1B2B',
      sub: '#465C74',
      tag: '#2F4257',
      hy: '#1F6FB2',
      chipBorder: 'rgba(11,40,67,.14)',
    },
    slab: {
      front: ['#7C8FA4', '#2F4257'],
      top: ['#B9C8D8', '#7E93A9'],
      chamfer: ['#9DAFC2', '#5C7189'],
      right: ['#223346', '#0F1B28'],
    },
    window: '#071A2F',
    whiteF: { front: ['#FFFFFF', '#EEF4FA'], top: '#DDE8F3', right: '#B9CCDF', diag: '#CBD9E8' },
    arm: { front: ['#5FB4E4', '#1F6FB2'], top: '#96D6F5', right: '#154E80', diag: '#2F86C4' },
    swatches: [
      ['#5C7189', 'Slate'],
      ['#2F4257', 'Graphite'],
      ['#B9C8D8', 'Silver'],
      ['#EDF3F8', 'Mist'],
      ['#1F6FB2', 'Path Blue'],
    ],
  },
  {
    num: '05',
    slug: '05-violet',
    name: 'VIOLET ICE',
    mode: 'DARK UI · VIOLET ACCENT',
    theme: 'dark',
    ui: {
      bg: 'radial-gradient(120% 120% at 50% 0%, #23224C 0%, #12112A 52%, #090915 100%)',
      border: '#24234A',
      text: '#F3F2FF',
      sub: '#A9A8CF',
      tag: '#B3B1F2',
      hy: '#9A97E8',
      chipBorder: 'rgba(180,175,245,.18)',
    },
    slab: {
      front: ['#8A87EB', '#3D3B84'],
      top: ['#C2C0FA', '#8A87EB'],
      chamfer: ['#A9A6F3', '#6B68C9'],
      right: ['#2E2C63', '#1B1A3D'],
    },
    window: '#07081A',
    whiteF: { front: ['#FFFFFF', '#F1F1FF'], top: '#E4E4FA', right: '#BDBBE8', diag: '#D1D0F1' },
    arm: { front: ['#8ED8F6', '#2F86C4'], top: '#C4ECFB', right: '#176092', diag: '#5FB5E2' },
    swatches: [
      ['#3D3B84', 'Violet Ink'],
      ['#6B68C9', 'Violet'],
      ['#B3B1F2', 'Lavender'],
      ['#54A9DC', 'Sky'],
      ['#07081A', 'Window'],
    ],
  },
  {
    num: '06',
    slug: '06-emerald',
    name: 'EMERALD OPS',
    mode: 'LIGHT UI · SUCCESS GREEN',
    theme: 'light',
    ui: {
      bg: 'linear-gradient(165deg, #FAFDFC 0%, #EEF7F3 52%, #E0F0E9 100%)',
      border: '#D2E5DC',
      text: '#072E22',
      sub: '#3F6B5D',
      tag: '#0C7354',
      hy: '#0C7354',
      chipBorder: 'rgba(7,46,34,.14)',
    },
    slab: {
      front: ['#22AC80', '#0C7354'],
      top: ['#7CE0BD', '#2BB98C'],
      chamfer: ['#4ACCA3', '#14916C'],
      right: ['#07523C', '#043828'],
    },
    window: '#04140F',
    whiteF: { front: ['#FFFFFF', '#EFF9F4'], top: '#DCF0E9', right: '#B4D5CA', diag: '#C9E3DA' },
    arm: { front: ['#6FC2EE', '#1F6FB2'], top: '#A9E2FA', right: '#144A7A', diag: '#3E97D6' },
    swatches: [
      ['#0C7354', 'OK Green'],
      ['#17A578', 'Emerald'],
      ['#7CE0BD', 'Mint'],
      ['#54A9DC', 'Sky'],
      ['#04140F', 'Window'],
    ],
  },
]

const variants = {
  a: { file: 'a-oblique', label: 'A · OBLIQUE' },
  b: { file: 'b-dimetric-14', label: 'B · DIMETRIC 14°' },
  c: { file: 'c-dimetric-24', label: 'C · DIMETRIC 24°' },
}

for (const p of palettes) {
  const dir = `${baseDest}/${p.slug}`
  fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(dir + '/a-oblique.svg', markOblique(p, 'a'))
  fs.writeFileSync(
    dir + '/b-dimetric-14.svg',
    markDimetric(p, 'b', {
      yaw: (14 * Math.PI) / 180,
      pitch: (34 * Math.PI) / 180,
      depth: 32,
      raise: 6,
    })
  )
  fs.writeFileSync(
    dir + '/c-dimetric-24.svg',
    markDimetric(p, 'c', {
      yaw: (24 * Math.PI) / 180,
      pitch: (38 * Math.PI) / 180,
      depth: 34,
      raise: 6,
    })
  )
}

const slugs = palettes.map(p => p.slug)
const pngJobs = []
for (const p of palettes) {
  for (const v of Object.keys(variants)) {
    pngJobs.push({
      svg: `${baseDest}/${p.slug}/${variants[v].file}.svg`,
      png: `${baseDest}/${p.slug}/${variants[v].file}.png`,
    })
  }
}
fs.writeFileSync(folder + '/colorways-png-jobs.json', JSON.stringify(pngJobs, null, 2))

// ---------------- board ----------------
const cards = palettes
  .map(p => {
    const art = markOblique(p, `b${p.num}`).replace(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">',
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    )
    const chips = p.swatches
      .map(([c, label]) => `<div class="chip" style="background:${c};box-shadow:inset 0 0 0 1px ${p.ui.chipBorder};" title="${label} ${c}"></div>`)
      .join('')
    const tokens = p.swatches.map(([c, label]) => `${label} ${c}`).join(' · ')
    return `<div class="card" style="background:${p.ui.bg};border-color:${p.ui.border};color:${p.ui.text};">
    <div class="top"><span class="name"><b>${p.num}</b>${p.name}</span><span class="mode" style="color:${p.ui.sub};">${p.mode}</span></div>
    <div class="art">${art}</div>
    <div class="chips" style="border-color:${p.ui.border};">${chips}</div>
    <div class="bottom">
      <span class="brand">AI<i style="color:${p.ui.hy};">-</i>FAB</span>
      <span class="sub" style="color:${p.ui.sub};">${tokens}</span>
    </div>
  </div>`
  })
  .join('')

const html = `<!doctype html><html><head><meta charset="utf-8"><style>
@font-face{font-family:'SG';src:url('fonts/SpaceGrotesk.ttf');font-weight:300 700;}
@font-face{font-family:'InterX';src:url('fonts/Inter.ttf');font-weight:100 900;}
*{box-sizing:border-box}html,body{margin:0;padding:0;}
body{width:1480px;background:#050505;padding:32px;font-family:'SG',sans-serif;color:#fff;}
.head{display:flex;justify-content:space-between;align-items:flex-end;margin:0 6px 22px;}
.head .t{font-weight:700;font-size:34px;letter-spacing:-.02em;color:#fff;}
.head .s{font-family:'InterX';font-weight:700;font-size:11px;letter-spacing:.22em;color:#FF7A2A;text-transform:uppercase;margin-top:5px;}
.head .r{font-family:'InterX';font-weight:700;font-size:10.5px;letter-spacing:.2em;color:#8E8E8E;text-align:right;line-height:1.7;text-transform:uppercase;}
.grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:22px;}
.card{border:1px solid;height:596px;display:flex;flex-direction:column;min-width:0;overflow:hidden;}
.top{display:flex;justify-content:space-between;align-items:baseline;padding:16px 20px 0;font-family:'InterX';font-weight:700;font-size:10px;letter-spacing:.14em;text-transform:uppercase;gap:8px;}
.top .name{white-space:nowrap;}
.top .name b{font-family:'SG';font-weight:700;font-size:16px;letter-spacing:0;margin-right:8px;}
.top .mode{font-weight:600;font-size:8.5px;letter-spacing:.12em;white-space:nowrap;}
.art{flex:1;display:flex;align-items:center;justify-content:center;min-height:0;}
.art svg{width:344px;height:344px;display:block;}
.chips{display:flex;gap:5px;height:26px;margin:0 20px 12px;}
.chip{flex:1;border-radius:3px;}
.bottom{display:flex;align-items:baseline;justify-content:space-between;padding:0 20px 16px;gap:12px;}
.brand{font-weight:700;font-size:28px;line-height:.85;letter-spacing:.03em;white-space:nowrap;}
.brand i{font-style:normal;}
.sub{font-family:'InterX';font-weight:600;font-size:7.5px;letter-spacing:.08em;text-transform:uppercase;text-align:right;line-height:1.5;}
</style></head><body>
<div class="head"><div><div class="t">B06-S1 · 3D logo colorways</div><div class="s">palettes from the ai-fab brand book &amp; UI tokens · optional themes · original kept</div></div><div class="r">black × orange kept as 01<br/>software-compatible sets 02—06</div></div>
<div class="grid">${cards}</div>
</body></html>`
fs.writeFileSync(folder + '/b06-colorways-board.html', html)
console.log('colorways built:', palettes.length, 'palettes,', pngJobs.length, 'svg files')
