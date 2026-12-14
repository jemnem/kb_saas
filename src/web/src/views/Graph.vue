<script setup lang="ts">
/**
 * 知识图谱页（MVP3 Stage 3）：Canvas 力导向图 + 双主题 + 搜索/详情面板。
 *
 * - 数据源：三个只读接口（api/graph.ts）——总览取关联度前 50，其余靠
 *   「展开邻居 / 搜索定位」按需加载；按 id 去重合并，边按 src+tgt 去重
 * - 渲染：移植原型 mvp3-prototype.html 的命中拾取 / 相机 / 标签碰撞逻辑；
 *   画布内部状态（节点位置、相机、力导向 alpha）全用普通对象，只有 UI 需要
 *   的少量状态（选中面板、主题、图例、统计）做成响应式
 * - 布局：总览预计算收敛一次后静止；展开时新节点散布在所点节点附近
 *   （半径 80~150），只对受影响区域做局部力导向收敛，alpha 衰减到阈值即停
 * - 双主题：神经元网络（深绿底）/ 宇宙星空（深蓝底），切换走 0.3s 黑场渐变
 * - ?focus= 溯源：search 定位实体 → expand 一层邻居 → 居中 + 脉冲高亮；
 *   from=chat 时显示「返回问答」胶囊
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { graphApi, type GraphData } from '../api/graph'
import { entityTypeZh } from '../utils/entityTypes'
import { kbApi } from '../api/kb'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

// ---------- 画布内部数据结构（普通对象，刻意不做成响应式） ----------

interface CanvasNode {
  id: string // 实体名（LightRAG 图存储以实体名为主键）
  type: string // entity_type 原文
  description: string
  filePath: string
  degree: number
  r: number // 基础半径
  x: number
  y: number
  vx: number
  vy: number
  born: number // 出场动画起点（stagger）
  tw: number // 闪烁相位
  ang: number // 突触触角基准角
  active: boolean // 是否参与当前力导向收敛（受影响区域）
  fixed: boolean // 拖拽中，不参与积分
}

interface CanvasEdge {
  src: string
  tgt: string
  keywords: string
  description: string
  weight: number | null
  filePath: string
  key: string // src+tgt 去重键
}

// ---------- 详情面板（响应式快照） ----------

interface PanelNode {
  kind: 'node'
  id: string
  type: string
  typeLabel: string
  color: string
  tagBg: string
  tagBorder: string
  degree: number
  description: string
  filePath: string
  rels: { edgeIndex: number; keywords: string; dir: string; otherId: string }[]
}

interface PanelEdge {
  kind: 'edge'
  edgeIndex: number
  keywords: string
  weight: number | null
  srcId: string
  tgtId: string
  description: string
  filePath: string
}

type PanelData = PanelNode | PanelEdge

interface LegendItem {
  type: string
  label: string
  color: string
  on: boolean
}

// ---------- 常量 ----------

const MAX_NODES = 300 // 画布节点上限（超过提示缩小范围）
const OVERVIEW_LIMIT = 50 // 总览实体数（接口默认值）
const ZOOM_MIN = 0.35
const ZOOM_MAX = 2.6

/** 实体类型的中文显示名（未知类型原样展示） */
/** 双主题画布配色（移植原型 GPAL） */const PALETTES = {
  neuron: {
    bg: '#04100b',
    edge: 'rgba(63,208,140,.32)',
    edgeHi: '#8dffca',
    pulse: '#eafff3',
    text: '#cfe8d8',
    dim: 0.16,
  },
  cosmic: {
    bg: '#070a18',
    edge: 'rgba(159,208,255,.30)',
    edgeHi: '#ffe9b8',
    pulse: '#ffffff',
    text: '#c9d5ee',
    dim: 0.14,
  },
} as const

type ThemeName = keyof typeof PALETTES

// ---------- 路由与上下文 ----------

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const kbId = String(route.params.kbId)

const focusLabel = ref(route.query.focus ? String(route.query.focus) : '')
const fromChat = route.query.from === 'chat'
const backDismissed = ref(false)
const showBack = computed(() => fromChat && focusLabel.value !== '' && !backDismissed.value)

function backToChat() {
  // 携带 restore 标记：Chat 页凭它读取 sessionStorage 面板快照，重开来源面板并定位条目
  router.push({ name: 'chat', params: { kbId }, query: { restore: '1' } })
}

// ---------- 响应式 UI 状态 ----------

const loading = ref(true)
const errorMsg = ref<string | null>(null)
const emptyState = ref(false)
const theme = ref<ThemeName>('neuron')
const panel = ref<PanelData | null>(null)
const descFull = ref(false) // 走查增强 #3：详情描述默认收起，切换选中项时复位
watch(panel, () => (descFull.value = false))
const legend = ref<LegendItem[]>([])
const shownCount = ref(0)
const totalCount = ref(0)
const truncated = ref(false)

const searchOpen = ref(false)
const searchQuery = ref('')
const searchResults = ref<string[]>([])
const searchLoading = ref(false)
const searchInputEl = ref<HTMLInputElement | null>(null)

const canvasEl = ref<HTMLCanvasElement | null>(null)

// ---------- 画布普通状态 ----------

let ctx: CanvasRenderingContext2D | null = null
let cssW = 0
let cssH = 0
let dpr = 1

const nodes: CanvasNode[] = []
const byId = new Map<string, CanvasNode>()
const edges: CanvasEdge[] = []
const edgeKeys = new Set<string>() // src+tgt（无向）去重
const hidden = new Set<string>() // 图例勾选隐藏的实体类型
const depthHidden = new Set<string>() // 层级筛选：距展开原点超过 expandDepth 的节点 id
let originId: string | null = null // 展开原点：最近一次 expand / locate 成功的节点

type Sel = { kind: 'node'; id: string } | { kind: 'edge'; index: number } | null
let sel: Sel = null
let neighbors = new Set<string>()
let pulse: { id: string; start: number } | null = null

type Cam = { tx: number; ty: number; k: number }
let cam: Cam = { tx: 0, ty: 0, k: 1 }
let camTarget: Cam | null = null

let alpha = 0 // 力导向活跃度：衰减到 0 后停止重算
let fade = 0 // 主题切换黑场渐变

let drag: { n: CanvasNode; moved: boolean; sx: number; sy: number } | null = null
let pan: { sx: number; sy: number; tx: number; ty: number } | null = null
let down: { x: number; y: number } | null = null
let hoverNode: CanvasNode | null = null
let hoverEdge: number | null = null
let labelBoxes: { x: number; y: number; w: number; h: number }[] = []

// 背景装饰（两主题各一份，随主题二选一绘制）
let stars: {
  x: number
  y: number
  r: number
  par: number
  ph: number
  spd: number
  warm: boolean
  cross: boolean
}[] = []
let nebulas: { x: number; y: number; r: number; c: string; base?: boolean }[] = []
let meteor: { x: number; y: number; vx: number; vy: number; life: number } | null = null
let meteorNext = 0

// 大脑轮廓（神经元主题背景，移植原型 BRAIN_CTRLS）：局部坐标采样一次，
// 绘制时按 brainAnchor（节点云质心 + 缩放）变换到世界坐标，随布局收敛重锚
let BRAIN_PTS: { x: number; y: number }[] = [] // catmull 平滑后的局部轮廓点
let brainWorldPts: { x: number; y: number }[] = [] // 变换到世界坐标的轮廓点
let brainPath: Path2D | null = null
let brainDeco: { x: number; y: number; r: number; ph: number; spd: number; cortex: boolean }[] = []
let brainDecoLinks: [number, number][] = []
let brainBB: { minX: number; maxX: number; minY: number; maxY: number } | null = null
let brainAnchor = { cx: 0, cy: 0, s: 1 }
let brainReady = false
let brainDirty = true

let vignette: CanvasGradient | null = null
const haloSprites = new Map<string, HTMLCanvasElement>()

// ---------- 配色 ----------

function typeHue(t: string): number {
  let h = 0
  for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) >>> 0
  return h % 360
}

/** 节点主色：按 entity_type 哈希分配色相，同类型同色；两主题明度/饱和度不同 */
function typeColor(t: string): string {
  const h = typeHue(t)
  return theme.value === 'neuron' ? `hsl(${h},62%,60%)` : `hsl(${(h + 40) % 360},85%,74%)`
}

/** 带透明度的同款颜色（光晕 / 标签底色用） */
function colorWithAlpha(t: string, a: number): string {
  const h = typeHue(t)
  return theme.value === 'neuron' ? `hsla(${h},62%,60%,${a})` : `hsla(${(h + 40) % 360},85%,74%,${a})`
}

function typeLabel(t: string): string {
  // 实体类型中文固化（共享映射表，未收录类型原样展示）
  return entityTypeZh(t)
}

function hexA(hex: string, a: number): string {
  return `rgba(${parseInt(hex.slice(1, 3), 16)},${parseInt(hex.slice(3, 5), 16)},${parseInt(hex.slice(5, 7), 16)},${a})`
}

// ---------- 坐标与几何（移植原型） ----------

function w2s(p: { x: number; y: number }) {
  return { x: p.x * cam.k + cam.tx, y: p.y * cam.k + cam.ty }
}

function s2w(p: { x: number; y: number }) {
  return { x: (p.x - cam.tx) / cam.k, y: (p.y - cam.ty) / cam.k }
}

/** 轴突：带自然蜿蜒的多段路径（世界坐标），两主题共用 */
function edgePath(e: CanvasEdge, i: number) {
  const a = byId.get(e.src)
  const b = byId.get(e.tgt)
  if (!a || !b) return []
  const dx = b.x - a.x
  const dy = b.y - a.y
  const len = Math.hypot(dx, dy) || 1
  const nx = -dy / len
  const ny = dx / len
  const bow = Math.min(34, len * 0.16)
  const seed = (i * 97) % 13
  const pts: { x: number; y: number }[] = []
  for (let t = 0; t <= 14; t++) {
    const u = t / 14
    const off = Math.sin(Math.PI * u) * bow + Math.sin(u * 9 + seed) * Math.min(6, len * 0.02)
    pts.push({ x: a.x + dx * u + nx * off, y: a.y + dy * u + ny * off })
  }
  return pts
}

function polyLen(pts: { x: number; y: number }[]): number {
  let l = 0
  for (let i = 1; i < pts.length; i++) l += Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y)
  return l
}

function polyPoint(pts: { x: number; y: number }[], d: number) {
  let acc = 0
  for (let i = 1; i < pts.length; i++) {
    const seg = Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y)
    if (acc + seg >= d) {
      const u = (d - acc) / (seg || 1)
      return { x: pts[i - 1].x + (pts[i].x - pts[i - 1].x) * u, y: pts[i - 1].y + (pts[i].y - pts[i - 1].y) * u }
    }
    acc += seg
  }
  return pts[pts.length - 1]
}

function easeOutBack(t: number): number {
  const c1 = 1.70158
  const c3 = c1 + 1
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2)
}

function rr(c: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  c.beginPath()
  c.moveTo(x + r, y)
  c.arcTo(x + w, y, x + w, y + h, r)
  c.arcTo(x + w, y + h, x, y + h, r)
  c.arcTo(x, y + h, x, y, r)
  c.arcTo(x, y, x + w, y, r)
  c.closePath()
}

// ---------- 命中检测（移植原型 mouse 命中逻辑） ----------

/** 节点是否可见：图例类型隐藏与层级筛选任一命中即隐藏 */
function nodeVisible(n: CanvasNode): boolean {
  return !hidden.has(n.type) && !depthHidden.has(n.id)
}

function pickNode(p: { x: number; y: number }): CanvasNode | null {
  for (let i = nodes.length - 1; i >= 0; i--) {
    const n = nodes[i]
    if (!nodeVisible(n)) continue
    const s = w2s(n)
    if (Math.hypot(p.x - s.x, p.y - s.y) < n.r * cam.k + 7) return n
  }
  return null
}

function pickEdge(p: { x: number; y: number }): number | null {
  for (let i = 0; i < edges.length; i++) {
    const e = edges[i]
    const a = byId.get(e.src)
    const b = byId.get(e.tgt)
    if (!a || !b) continue
    if (!nodeVisible(a) || !nodeVisible(b)) continue
    const pts = edgePath(e, i).map(w2s)
    for (let k = 0; k < pts.length - 1; k++) {
      const dx = pts[k + 1].x - pts[k].x
      const dy = pts[k + 1].y - pts[k].y
      const l2 = dx * dx + dy * dy || 1
      let t = ((p.x - pts[k].x) * dx + (p.y - pts[k].y) * dy) / l2
      t = Math.max(0, Math.min(1, t))
      if (Math.hypot(p.x - (pts[k].x + dx * t), p.y - (pts[k].y + dy * t)) < 8) return i
    }
  }
  return null
}

// ---------- 相机 ----------

function fitView(instant: boolean) {
  if (!nodes.length) {
    const c = { tx: cssW / 2, ty: cssH / 2, k: 1 }
    if (instant) {
      cam = { ...c }
      camTarget = null
    } else camTarget = c
    return
  }
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const n of nodes) {
    if (n.x < minX) minX = n.x
    if (n.x > maxX) maxX = n.x
    if (n.y < minY) minY = n.y
    if (n.y > maxY) maxY = n.y
  }
  minX -= 90
  maxX += 90
  minY -= 90
  maxY += 90
  const w = maxX - minX
  const h = maxY - minY
  const k = Math.max(0.3, Math.min((cssW - 120) / w, (cssH - 120) / h, 1.15))
  const tx = cssW / 2 - ((minX + maxX) / 2) * k
  const ty = cssH / 2 - ((minY + maxY) / 2) * k
  if (instant) {
    cam = { tx, ty, k }
    camTarget = null
  } else camTarget = { tx, ty, k }
}

function focusCam(n: CanvasNode, kBoost: number) {
  const k = Math.max(0.6, Math.min(2.2, kBoost))
  camTarget = { tx: cssW / 2 - n.x * k, ty: cssH / 2 - n.y * k, k }
}

function zoomStep(f: number) {
  const p = { x: cssW / 2, y: cssH / 2 }
  const k2 = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, cam.k * f))
  camTarget = {
    tx: p.x - (p.x - cam.tx) * (k2 / cam.k),
    ty: p.y - (p.y - cam.ty) * (k2 / cam.k),
    k: k2,
  }
}

function resetView() {
  clearSelection()
  // 重置视图同时清掉展开原点与层级筛选，回到总览基线
  originId = null
  depthHidden.clear()
  updateShownCount()
  fitView(false)
}

// ---------- 力导向（总览预计算 + 展开后局部收敛，alpha 衰减到阈值即停） ----------

function stepForces(a: number) {
  // 斥力：O(n²)，n≤300 时每帧 4.5 万对，可接受
  for (let i = 0; i < nodes.length; i++) {
    const na = nodes[i]
    for (let j = i + 1; j < nodes.length; j++) {
      const nb = nodes[j]
      if (!na.active && !nb.active) continue
      let dx = na.x - nb.x
      let dy = na.y - nb.y
      let d2 = dx * dx + dy * dy
      if (d2 < 1) d2 = 1
      const d = Math.sqrt(d2)
      const f = Math.min(2400 / d2, 40) * a
      const ux = dx / d
      const uy = dy / d
      if (na.active) {
        na.vx += ux * f
        na.vy += uy * f
      }
      if (nb.active) {
        nb.vx -= ux * f
        nb.vy -= uy * f
      }
    }
  }
  // 弹簧：沿边收敛到目标长度
  for (const e of edges) {
    const ea = byId.get(e.src)
    const eb = byId.get(e.tgt)
    if (!ea || !eb || (!ea.active && !eb.active)) continue
    const dx = eb.x - ea.x
    const dy = eb.y - ea.y
    const d = Math.hypot(dx, dy) || 1
    const f = (d - 150) * 0.014 * a
    const ux = dx / d
    const uy = dy / d
    if (ea.active) {
      ea.vx += ux * f
      ea.vy += uy * f
    }
    if (eb.active) {
      eb.vx -= ux * f
      eb.vy -= uy * f
    }
  }
  // 向心力 + 积分（只有活动节点位移；拖拽固定例外）
  for (const n of nodes) {
    if (!n.active || n.fixed) continue
    n.vx -= n.x * 0.004 * a
    n.vy -= n.y * 0.004 * a
    n.vx *= 0.82
    n.vy *= 0.82
    const sp = Math.hypot(n.vx, n.vy)
    if (sp > 16) {
      n.vx *= 16 / sp
      n.vy *= 16 / sp
    }
    n.x += n.vx
    n.y += n.vy
  }
}

/** 总览加载后同步预计算收敛（几十毫秒级），再减去质心让 fitView 居中 */
function precomputeLayout() {
  for (let it = 0; it < 300; it++) stepForces(1)
  if (!nodes.length) return
  let cx = 0
  let cy = 0
  for (const n of nodes) {
    cx += n.x
    cy += n.y
  }
  cx /= nodes.length
  cy /= nodes.length
  for (const n of nodes) {
    n.x -= cx
    n.y -= cy
    n.vx = 0
    n.vy = 0
  }
}

// ---------- 背景装饰 ----------

function buildStars() {
  stars = []
  const layers = [
    { n: 90, par: 0.12, s0: 0.5, s1: 1.1 },
    { n: 70, par: 0.28, s0: 1, s1: 1.8 },
    { n: 46, par: 0.5, s0: 1.6, s1: 2.6 },
  ]
  for (const l of layers) {
    for (let i = 0; i < l.n; i++) {
      stars.push({
        x: Math.random(),
        y: Math.random(),
        r: l.s0 + Math.random() * (l.s1 - l.s0),
        par: l.par,
        ph: Math.random() * 7,
        spd: 0.4 + Math.random() * 1.6,
        warm: Math.random() < 0.12,
        cross: l.s1 > 2 && Math.random() < 0.3,
      })
    }
  }
}

/** 星云锚定知识簇质心：按实体类型聚类，取数量前 3 的类型 */
function buildNebulas() {
  const counts = new Map<string, { n: number; cx: number; cy: number }>()
  for (const n of nodes) {
    const g = counts.get(n.type)
    if (g) {
      g.n += 1
      g.cx += n.x
      g.cy += n.y
    } else counts.set(n.type, { n: 1, cx: n.x, cy: n.y })
  }
  const groups = [...counts.values()].sort((a, b) => b.n - a.n).slice(0, 3)
  const colors = ['63,208,140', '96,130,255', '255,206,120']
  nebulas = groups.map((g, gi) => {
    const cx = g.cx / g.n
    const cy = g.cy / g.n
    let rad = 130
    for (const n of nodes) {
      const d = Math.hypot(n.x - cx, n.y - cy)
      rad = Math.max(rad, d * 1.35 + 110)
    }
    return { x: cx, y: cy, r: rad, c: colors[gi % colors.length] }
  })
  nebulas.push({ x: 0, y: 0, r: 470, c: '120,140,200', base: true })
}

/* --- 大脑轮廓（侧视 · 面向右侧 · 局部坐标，同原型 BRAIN_CTRLS） ---
   保留单一力导向布局：轮廓作为背景装饰锚定到节点云质心，而非锚定节点坐标 */
const BRAIN_CTRLS: number[][] = [
  [585, 640], [560, 600], [480, 585], [400, 590], [330, 585], [300, 545],
  [280, 585], [220, 600], [170, 570], [160, 520], [150, 460], [140, 390],
  [160, 320], [210, 250], [290, 190], [380, 150], [480, 125], [580, 115],
  [680, 125], [760, 165], [820, 220], [850, 290], [855, 360], [820, 430],
  [760, 480], [690, 505], [640, 555], [610, 600],
]

function catmullClosed(pts: number[][], seg: number) {
  const out: { x: number; y: number }[] = []
  for (let i = 0; i < pts.length; i++) {
    const p0 = pts[(i - 1 + pts.length) % pts.length]
    const p1 = pts[i]
    const p2 = pts[(i + 1) % pts.length]
    const p3 = pts[(i + 2) % pts.length]
    for (let t = 0; t < seg; t++) {
      const u = t / seg
      const u2 = u * u
      const u3 = u2 * u
      out.push({
        x: 0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * u + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * u2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * u3),
        y: 0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * u + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * u2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * u3),
      })
    }
  }
  return out
}

function pointInBrain(p: { x: number; y: number }): boolean {
  const P = BRAIN_PTS
  let inside = false
  for (let i = 0, j = P.length - 1; i < P.length; j = i++) {
    if (P[i].y > p.y !== P[j].y > p.y && p.x < ((P[j].x - P[i].x) * (p.y - P[i].y)) / (P[j].y - P[i].y) + P[i].x)
      inside = !inside
  }
  return inside
}

function distToBrainEdge(p: { x: number; y: number }): number {
  let best = 1e9
  const P = BRAIN_PTS
  for (let i = 0; i < P.length; i++) {
    const a = P[i]
    const b = P[(i + 1) % P.length]
    const dx = b.x - a.x
    const dy = b.y - a.y
    const l2 = dx * dx + dy * dy || 1
    let t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / l2
    t = Math.max(0, Math.min(1, t))
    best = Math.min(best, Math.hypot(p.x - (a.x + dx * t), p.y - (a.y + dy * t)))
  }
  return best
}

/** 采样一次（局部坐标）：皮层密（距轮廓 62 内 110 点）、内核疏（34 点），近邻连突触 */
function buildBrainLocal() {
  BRAIN_PTS = catmullClosed(BRAIN_CTRLS, 10)
  const xs = BRAIN_PTS.map((p) => p.x)
  const ys = BRAIN_PTS.map((p) => p.y)
  brainBB = {
    minX: Math.min(...xs),
    maxX: Math.max(...xs),
    minY: Math.min(...ys),
    maxY: Math.max(...ys),
  }
  brainDeco = []
  brainDecoLinks = []
  let cortex = 0
  let inner = 0
  let tries = 0
  while ((cortex < 110 || inner < 34) && tries < 6000) {
    tries++
    const p = {
      x: brainBB.minX + Math.random() * (brainBB.maxX - brainBB.minX),
      y: brainBB.minY + Math.random() * (brainBB.maxY - brainBB.minY),
    }
    if (!pointInBrain(p)) continue
    const isCortex = distToBrainEdge(p) < 62
    if (isCortex && cortex < 110) {
      brainDeco.push({ x: p.x, y: p.y, r: 1.3 + Math.random() * 1.5, ph: Math.random() * 7, spd: 0.6 + Math.random() * 1.5, cortex: true })
      cortex++
    } else if (!isCortex && inner < 34 && Math.random() < 0.4) {
      brainDeco.push({ x: p.x, y: p.y, r: 1.1 + Math.random() * 1.1, ph: Math.random() * 7, spd: 0.5 + Math.random() * 1.2, cortex: false })
      inner++
    }
  }
  brainDeco.forEach((pt, i) => {
    const near: { j: number; d: number }[] = []
    brainDeco.forEach((q, j) => {
      if (j === i) return
      const d = Math.hypot(pt.x - q.x, pt.y - q.y)
      if (d < 95) near.push({ j, d })
    })
    near.sort((a, b) => a.d - b.d)
    near.slice(0, 2).forEach((x) => {
      if (i < x.j) brainDecoLinks.push([i, x.j])
    })
  })
}

/** 大脑轮廓锚定节点云：质心为锚、缩放到覆盖节点包围盒（布局收敛期间每帧重锚） */
function rebuildBrainWorld() {
  brainDirty = false
  if (!nodes.length || !brainBB) {
    brainReady = false
    return
  }
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  let cx = 0
  let cy = 0
  for (const n of nodes) {
    if (n.x < minX) minX = n.x
    if (n.x > maxX) maxX = n.x
    if (n.y < minY) minY = n.y
    if (n.y > maxY) maxY = n.y
    cx += n.x
    cy += n.y
  }
  cx /= nodes.length
  cy /= nodes.length
  const bw = brainBB.maxX - brainBB.minX
  const bh = brainBB.maxY - brainBB.minY
  // 覆盖节点云（留 14% 余量）；同时保证大脑轮廓完整落在画布内——
  // 节点云很小时按画布尺寸收缩（否则下限会把轮廓撑出画面），大库封顶防溢出
  const fit = Math.min(((maxX - minX) * 1.14) / bw, ((maxY - minY) * 1.14) / bh)
  const canvasFit = (Math.min(cssW, cssH) * 0.94) / Math.max(bw, bh)
  const s = Math.max(0.55, Math.min(fit, canvasFit, 2.4))
  brainAnchor = { cx, cy, s }
  const lcx = (brainBB.minX + brainBB.maxX) / 2
  const lcy = (brainBB.minY + brainBB.maxY) / 2
  brainWorldPts = BRAIN_PTS.map((p) => ({ x: cx + (p.x - lcx) * s, y: cy + (p.y - lcy) * s }))
  const path = new Path2D()
  const P = brainWorldPts
  path.moveTo(P[0].x, P[0].y)
  for (let i = 1; i <= P.length; i++) {
    const cur = P[i % P.length]
    const nxt = P[(i + 1) % P.length]
    path.quadraticCurveTo(cur.x, cur.y, (cur.x + nxt.x) / 2, (cur.y + nxt.y) / 2)
  }
  path.closePath()
  brainPath = path
  brainReady = true
}

// ---------- 数据合并（去重 + 局部布局） ----------

/** 画面可见实体数：同时排除类型隐藏与层级筛选命中的节点 */
function updateShownCount() {
  let c = 0
  for (const n of nodes) if (nodeVisible(n)) c++
  shownCount.value = c
}

function syncStats(data: GraphData | undefined, isOverview = false) {
  updateShownCount()
  if (data) {
    totalCount.value = data.total_nodes
    // is_truncated 只采信总览口径；expand 的截断语义针对子图，不覆盖
    if (isOverview) truncated.value = data.is_truncated
  }
}

/** 层级筛选（走查增强 #2 升级 + 含目标语义）：以展开原点为根，对画布现有节点/边
 *  做无向 BFS，距离（跳数）> N-1 的节点隐藏（含关联边），其余恢复显示。
 *  N=1 时只留目标本身。尚未发生展开（无原点）时不动任何节点——总览基线不受影响。 */
function applyDepthFilter() {
  depthHidden.clear()
  if (originId && byId.has(originId)) {
    const depth = expandDepth.value - 1
    const adj = new Map<string, string[]>()
    for (const e of edges) {
      let a = adj.get(e.src)
      if (!a) adj.set(e.src, (a = []))
      a.push(e.tgt)
      let b = adj.get(e.tgt)
      if (!b) adj.set(e.tgt, (b = []))
      b.push(e.src)
    }
    const dist = new Map<string, number>([[originId, 0]])
    const queue = [originId]
    for (let qi = 0; qi < queue.length; qi++) {
      const cur = queue[qi]
      const d = dist.get(cur)!
      if (d >= depth) continue
      for (const nb of adj.get(cur) ?? []) {
        if (!dist.has(nb)) {
          dist.set(nb, d + 1)
          queue.push(nb)
        }
      }
    }
    for (const n of nodes) if (!dist.has(n.id)) depthHidden.add(n.id)
    // 被筛掉的选中项自动清除（与图例隐藏同款处理）
    if (sel) {
      if (sel.kind === 'node' && depthHidden.has(sel.id)) clearSelection()
      else if (sel.kind === 'edge') {
        const e = edges[sel.index]
        if (e && (depthHidden.has(e.src) || depthHidden.has(e.tgt))) clearSelection()
      }
    }
  }
  updateShownCount()
}

/** 把接口返回合并进画布：节点按 id 去重、边按 src+tgt 去重；seed 给定时新节点散布其附近 */
function mergeGraph(
  data: GraphData,
  seed: CanvasNode | null,
  isOverview = false,
): { addedNodes: number; addedEdges: number } {
  const t0 = performance.now()
  const affected = new Set<CanvasNode>()
  let addedNodes = 0
  let addedEdges = 0
  let capped = false
  let seq = 0
  for (const raw of data.nodes) {
    if (byId.has(raw.id)) continue
    if (nodes.length >= MAX_NODES) {
      capped = true
      break
    }
    let x: number
    let y: number
    if (seed) {
      // 展开布局：新节点随机散布在所点节点半径 80~150 内
      const a = Math.random() * Math.PI * 2
      const rad = 80 + Math.random() * 70
      x = seed.x + Math.cos(a) * rad
      y = seed.y + Math.sin(a) * rad
    } else {
      const a = (seq / Math.max(1, data.nodes.length)) * Math.PI * 2
      x = Math.cos(a) * (120 + Math.random() * 60)
      y = Math.sin(a) * (120 + Math.random() * 60)
    }
    const deg = typeof raw.degree === 'number' ? raw.degree : 0
    const node: CanvasNode = {
      id: raw.id,
      type: raw.entity_type || 'unknown',
      description: raw.description ?? '',
      filePath: raw.file_path ?? '',
      degree: deg,
      // 胞体半径同原型量级（11 + deg*2.3），按 sqrt 收敛防止 300 节点时爆表
      r: 10 + Math.min(18, 3.2 * Math.sqrt(deg)),
      x,
      y,
      vx: 0,
      vy: 0,
      born: t0 + seq * 55, // 出场 stagger 同原型 55ms
      tw: Math.random() * 7,
      ang: Math.random() * Math.PI * 2,
      active: true,
      fixed: false,
    }
    nodes.push(node)
    byId.set(node.id, node)
    affected.add(node)
    addedNodes++
    seq++
    brainDirty = true // 节点云变化 → 大脑轮廓需重锚（首帧空数据已重锚过一次，此处不置位会永远停在空锚）
  }
  for (const raw of data.edges) {
    const ea = byId.get(raw.src)
    const eb = byId.get(raw.tgt)
    if (!ea || !eb) continue // 端点因上限被截断时丢弃悬空边
    const key = [raw.src, raw.tgt].sort().join('\u0001')
    if (edgeKeys.has(key)) continue
    edgeKeys.add(key)
    edges.push({
      src: raw.src,
      tgt: raw.tgt,
      keywords: raw.keywords ?? '',
      description: raw.description ?? '',
      weight: raw.weight ?? null,
      filePath: raw.file_path ?? '',
      key,
    })
    affected.add(ea)
    affected.add(eb)
    addedEdges++
  }
  if (addedNodes || addedEdges) {
    // 已有节点位置不动：只对受影响区域做局部收敛
    for (const n of nodes) if (!affected.has(n)) n.active = false
    alpha = Math.max(alpha, 0.55)
    buildNebulas()
    buildLegend()
  }
  syncStats(data, isOverview)
  if (capped) toast(`画布节点已达 ${MAX_NODES} 上限，请缩小范围`, 'warn')
  return { addedNodes, addedEdges }
}

// ---------- 图例（按当前数据动态生成，勾选隐藏类型） ----------

function buildLegend() {
  const counts = new Map<string, number>()
  for (const n of nodes) counts.set(n.type, (counts.get(n.type) ?? 0) + 1)
  const types = [...counts.entries()].sort((a, b) => b[1] - a[1]).map((x) => x[0])
  legend.value = types.map((t) => ({
    type: t,
    label: typeLabel(t),
    color: typeColor(t),
    on: !hidden.has(t),
  }))
}

function toggleType(type: string, ev: Event) {
  const on = (ev.target as HTMLInputElement).checked
  const item = legend.value.find((x) => x.type === type)
  if (item) item.on = on
  if (on) hidden.delete(type)
  else hidden.add(type)
  // 被隐藏的选中项自动清除（移植原型）
  if (sel) {
    if (sel.kind === 'node' && hidden.has(byId.get(sel.id)?.type ?? '')) clearSelection()
    if (sel.kind === 'edge') {
      const e = edges[sel.index]
      if (e && (hidden.has(byId.get(e.src)?.type ?? '') || hidden.has(byId.get(e.tgt)?.type ?? ''))) clearSelection()
    }
  }
  updateShownCount() // 类型隐藏参与可见数统计（与层级筛选叠加）
}

// ---------- 选中与详情面板 ----------

function selectNode(id: string, opts: { focus?: boolean; pulse?: boolean } = {}) {
  const n = byId.get(id)
  if (!n) return
  sel = { kind: 'node', id }
  neighbors = new Set<string>()
  for (const e of edges) {
    if (e.src === id) neighbors.add(e.tgt)
    if (e.tgt === id) neighbors.add(e.src)
  }
  const rels = edges
    .map((e, i) => ({ e, i }))
    .filter((x) => x.e.src === id || x.e.tgt === id)
    .map((x) => {
      const otherId = x.e.src === id ? x.e.tgt : x.e.src
      const other = byId.get(otherId)
      const otherLabel = other?.id ?? otherId
      return {
        edgeIndex: x.i,
        keywords: x.e.keywords,
        dir: x.e.src === id ? `${n.id} → ${otherLabel}` : `${otherLabel} → ${n.id}`,
        otherId,
      }
    })
  panel.value = {
    kind: 'node',
    id: n.id,
    type: n.type,
    typeLabel: typeLabel(n.type),
    color: typeColor(n.type),
    tagBg: colorWithAlpha(n.type, 0.14),
    tagBorder: colorWithAlpha(n.type, 0.4),
    degree: n.degree,
    description: n.description,
    filePath: n.filePath,
    rels,
  }
  if (opts.pulse) pulse = { id, start: performance.now() }
  // 相机对准选中节点：溯源/搜索定位用 1.5 倍，普通点击保持当前缩放但至少 1（移植原型）
  focusCam(n, opts.focus ? 1.5 : Math.max(cam.k, 1))
}

function selectEdge(i: number) {
  const e = edges[i]
  if (!e) return
  sel = { kind: 'edge', index: i }
  neighbors = new Set([e.src, e.tgt])
  panel.value = {
    kind: 'edge',
    edgeIndex: i,
    keywords: e.keywords,
    weight: e.weight,
    srcId: e.src,
    tgtId: e.tgt,
    description: e.description,
    filePath: e.filePath,
  }
}

function clearSelection() {
  sel = null
  neighbors = new Set<string>()
  panel.value = null
}

// ---------- 展开邻居 / 搜索定位 ----------

/** 展开层级（走查增强 #2：热点实体可控连接长度，默认 3 层，工具栏可调 1/2/3）。
 *  **含目标计数**（2026-12-14 定稿）：N 层 = 目标实体 + N-1 跳邻居；
 *  1 层 = 只看目标本身。引擎接口按跳数取（最小 1），故请求跳数 = max(1, N-1)，
 *  N=1 时拿到结果后再剥掉邻居（stripToHops）。
 *  层级同时是画面筛选器：变更时以原点为根 BFS 重算可见范围。
 *  每次展开另有接口节点数上限（EXPAND_LIMIT）、每邻居后代配额（后端分流）
 *  与画布 300 上限多重收敛。 */
const expandDepth = ref<1 | 2 | 3>(3)
const EXPAND_LIMIT = 120

/** 请求跳数：N 层含目标 → N-1 跳，引擎最小 1 */
const expandHops = computed<1 | 2 | 3>(() => Math.max(1, expandDepth.value - 1) as 1 | 2 | 3)

/** 把接口返回裁到「含目标 N 层」口径（仅 N=1 实际生效——引擎按跳数返回，N≥2 时已满足） */
function stripToHops(data: GraphData, label: string): GraphData {
  if (expandDepth.value - 1 >= 1) return data
  return { ...data, nodes: data.nodes.filter((n) => n.id === label), edges: [] }
}

watch(expandDepth, (d) => {
  if (!originId) return // 尚未展开过：总览基线不受层级影响
  applyDepthFilter()
  toast(`已切换为 ${d} 层视图：距「${byId.get(originId)?.id ?? ''}」超出 ${d} 层的实体已隐藏`)
})

/** 详情面板「展开邻居」按钮入口（面板里只存 id，回到画布数据取节点） */
function expandFromPanel() {
  const p = panel.value
  if (!p || p.kind !== 'node') return
  const n = byId.get(p.id)
  if (n) void expandFromNode(n)
}

async function expandFromNode(n: CanvasNode) {
  if (nodes.length >= MAX_NODES) {
    toast(`画布节点已达 ${MAX_NODES} 上限，请缩小范围`, 'warn')
    return
  }
  let data: GraphData
  try {
    data = stripToHops(await graphApi.expand(kbId, n.id, expandHops.value, EXPAND_LIMIT), n.id)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
    return
  }
  const { addedNodes, addedEdges } = mergeGraph(data, n)
  // 记录展开原点并按当前层级重算可见范围：已画出来的第 N+1 层节点会被隐藏
  originId = n.id
  applyDepthFilter()
  if (!addedNodes && !addedEdges) toast('该实体的邻居已全部加载')
  else toast(`已展开邻居：画面 ${updateShownCountAndTotal()} 个实体 / 共 ${totalCount.value} 个`)
}

/** 展开提示里的「画面 N 个」用筛选后的可见数 */
function updateShownCountAndTotal(): number {
  updateShownCount()
  return shownCount.value
}

/** 搜索结果 / ?focus= 定位：expand 按当前层数取子图 → 居中 + 脉冲高亮。
 *  isolated=true（溯源跳转，2026-12-14 定稿）：**替换**画布——清掉总览残留，
 *  只展示目标实体 + 当前层数内的关联实体，不带任何总览节点。 */
async function locateEntity(label: string, isolated = false) {
  if (!isolated && nodes.length >= MAX_NODES) {
    toast(`画布节点已达 ${MAX_NODES} 上限，请缩小范围`, 'warn')
    return
  }
  const before = byId.has(label)
  let data: GraphData
  try {
    data = stripToHops(await graphApi.expand(kbId, label, expandHops.value, EXPAND_LIMIT), label)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
    return
  }
  if (isolated) {
    nodes.length = 0
    byId.clear()
    edges.length = 0
    edgeKeys.clear()
    hidden.clear()
    originId = null
    depthHidden.clear()
    sel = null
    neighbors = new Set<string>()
    panel.value = null
  }
  mergeGraph(data, null, isolated)
  if (isolated) {
    precomputeLayout()
    alpha = 0
    fitView(true)
    brainDirty = true
  }
  const node = byId.get(label)
  if (!node) {
    if (!before) toast('未找到实体', 'warn')
    else selectNode(label, { focus: true, pulse: true })
    return
  }
  // 定位成功即成为新的展开原点：以它为根按当前层数重筛画面
  originId = label
  applyDepthFilter()
  syncStats(data)
  selectNode(label, { focus: true, pulse: true })
  if (!before) toast(`已定位「${label}」：画面 ${shownCount.value} 个实体`)
}

/** ?focus= 溯源入口：先 search 把关键词解析成实际实体名（找不到提示），再隔离定位 */
async function focusFromRoute() {
  const q = focusLabel.value
  try {
    const res = await graphApi.search(kbId, q, 5)
    const labels = res.labels ?? []
    const target = labels.find((l) => l === q) ?? labels[0]
    if (!target) {
      toast('未找到实体', 'warn')
      return
    }
    await locateEntity(target, true)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
}

// ---------- 搜索面板（输入即搜） ----------

let searchTimer: number | null = null
let searchSeq = 0

function toggleSearch() {
  searchOpen.value = !searchOpen.value
  if (searchOpen.value) nextTick(() => searchInputEl.value?.focus())
}

function onSearchInput() {
  if (searchTimer !== null) clearTimeout(searchTimer)
  const q = searchQuery.value.trim()
  if (!q) {
    searchResults.value = []
    searchLoading.value = false
    return
  }
  searchTimer = window.setTimeout(() => void runSearch(q), 250)
}

async function runSearch(q: string) {
  const seq0 = ++searchSeq
  searchLoading.value = true
  try {
    const res = await graphApi.search(kbId, q)
    if (seq0 !== searchSeq) return // 只采纳最后一次输入的结果
    searchResults.value = res.labels ?? []
  } catch (err) {
    if (seq0 !== searchSeq) return
    toast(friendlyMessage(err), 'err')
    searchResults.value = []
  } finally {
    if (seq0 === searchSeq) searchLoading.value = false
  }
}

async function pickResult(label: string) {
  searchOpen.value = false
  await locateEntity(label)
}

// ---------- 主题 ----------

function setTheme(t: ThemeName) {
  if (t === theme.value) return
  theme.value = t
  fade = 1 // 0.3s 黑场渐变遮住配色切换
  buildLegend()
  const p = panel.value
  if (p && p.kind === 'node') {
    p.color = typeColor(p.type)
    p.tagBg = colorWithAlpha(p.type, 0.14)
    p.tagBorder = colorWithAlpha(p.type, 0.4)
  }
  toast(t === 'neuron' ? '已切换为神经元网络主题' : '已切换为宇宙星空主题')
}

// ---------- 画布尺寸与光晕精灵 ----------

function resizeCanvas() {
  const canvas = canvasEl.value
  if (!canvas) return
  const wrap = canvas.parentElement
  cssW = wrap?.clientWidth || 800
  cssH = wrap?.clientHeight || 500
  dpr = window.devicePixelRatio || 1
  canvas.width = Math.round(cssW * dpr)
  canvas.height = Math.round(cssH * dpr)
  canvas.style.width = `${cssW}px`
  canvas.style.height = `${cssH}px`
  if (ctx) {
    vignette = ctx.createRadialGradient(
      cssW / 2,
      cssH / 2,
      Math.min(cssW, cssH) * 0.35,
      cssW / 2,
      cssH / 2,
      Math.max(cssW, cssH) * 0.75,
    )
    vignette.addColorStop(0, 'rgba(0,0,0,0)')
    vignette.addColorStop(1, 'rgba(0,0,0,.35)')
  }
}

/** 每帧为 300 个节点各建一次径向渐变太贵：按主题+类型缓存光晕精灵 */
function haloSprite(type: string): HTMLCanvasElement {
  const key = `${theme.value}|${type}`
  let sp = haloSprites.get(key)
  if (sp) return sp
  sp = document.createElement('canvas')
  sp.width = 128
  sp.height = 128
  const c = sp.getContext('2d')
  if (c) {
    const g = c.createRadialGradient(64, 64, 26, 64, 64, 64)
    g.addColorStop(0, colorWithAlpha(type, 0.28))
    g.addColorStop(1, colorWithAlpha(type, 0))
    c.fillStyle = g
    c.fillRect(0, 0, 128, 128)
  }
  haloSprites.set(key, sp)
  return sp
}

// ---------- 交互事件（移植原型） ----------

function gpos(e: MouseEvent) {
  const canvas = canvasEl.value!
  const r = canvas.getBoundingClientRect()
  return { x: e.clientX - r.left, y: e.clientY - r.top }
}

function onCanvasMouseDown(e: MouseEvent) {
  const p = gpos(e)
  const n = pickNode(p)
  camTarget = null
  if (n) drag = { n, moved: false, sx: p.x, sy: p.y }
  else {
    pan = { sx: p.x, sy: p.y, tx: cam.tx, ty: cam.ty }
    canvasEl.value?.classList.add('grabbing')
  }
  down = { x: p.x, y: p.y }
}

function onCanvasMouseMove(e: MouseEvent) {
  const p = gpos(e)
  if (drag) {
    const w = s2w(p)
    drag.n.x = w.x
    drag.n.y = w.y
    drag.n.fixed = true
    if (Math.hypot(p.x - drag.sx, p.y - drag.sy) > 4) drag.moved = true
  } else if (pan) {
    cam.tx = pan.tx + (p.x - pan.sx)
    cam.ty = pan.ty + (p.y - pan.sy)
  } else {
    hoverNode = pickNode(p)
    hoverEdge = hoverNode ? null : pickEdge(p)
    canvasEl.value?.classList.toggle('pointer', !!(hoverNode || hoverEdge !== null))
  }
}

function onWindowMouseUp(e: MouseEvent) {
  if (!drag && !pan) {
    down = null
    return
  }
  const p = gpos(e)
  const moved = !!down && Math.hypot(p.x - down.x, p.y - down.y) > 4
  if (drag) {
    drag.n.fixed = false
    if (!drag.moved && !moved) selectNode(drag.n.id)
    drag = null
  } else if (pan) {
    canvasEl.value?.classList.remove('grabbing')
    if (!moved) {
      const n = pickNode(p)
      if (n) selectNode(n.id)
      else {
        const ei = pickEdge(p)
        if (ei !== null) selectEdge(ei)
        else clearSelection()
      }
    }
    pan = null
  }
  down = null
}

function onCanvasDblClick(e: MouseEvent) {
  e.preventDefault()
  resetView()
}

function onCanvasWheel(e: WheelEvent) {
  e.preventDefault()
  const p = gpos(e)
  const f = e.deltaY < 0 ? 1.12 : 1 / 1.12
  const k2 = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, cam.k * f))
  cam.tx = p.x - (p.x - cam.tx) * (k2 / cam.k)
  cam.ty = p.y - (p.y - cam.ty) * (k2 / cam.k)
  cam.k = k2
  camTarget = null
}

function onWindowResize() {
  resizeCanvas()
}

// ---------- 绘制 ----------

function drawSpace(c: CanvasRenderingContext2D, ts: number) {
  // 三层视差星场
  for (const s of stars) {
    const px = ((s.x * cssW - cam.tx * s.par) % cssW + cssW) % cssW
    const py = ((s.y * cssH - cam.ty * s.par) % cssH + cssH) % cssH
    const twk = 0.5 + 0.5 * Math.sin(ts * s.spd + s.ph)
    const a = 0.2 + 0.6 * twk
    const col = s.warm ? '255,214,160' : '214,228,255'
    if (s.cross) {
      c.strokeStyle = `rgba(${col},${a * 0.55})`
      c.lineWidth = 1
      const l = s.r * 4.5 * (0.8 + 0.4 * twk)
      c.beginPath()
      c.moveTo(px - l, py)
      c.lineTo(px + l, py)
      c.moveTo(px, py - l)
      c.lineTo(px, py + l)
      c.stroke()
    }
    c.fillStyle = `rgba(${col},${a})`
    c.beginPath()
    c.arc(px, py, s.r * (0.8 + 0.4 * twk), 0, 7)
    c.fill()
  }
  // 星云：锚定知识簇质心
  c.globalCompositeOperation = 'lighter'
  nebulas.forEach((nb, i) => {
    const px = nb.x * cam.k + cam.tx + Math.sin(ts * 0.00016 + i * 2.1) * 16
    const py = nb.y * cam.k + cam.ty + Math.cos(ts * 0.00013 + i * 1.7) * 12
    const rad = nb.r * cam.k
    const rg = c.createRadialGradient(px, py, rad * 0.1, px, py, rad)
    const a = nb.base ? 0.08 : 0.13
    rg.addColorStop(0, `rgba(${nb.c},${a})`)
    rg.addColorStop(0.55, `rgba(${nb.c},${a * 0.5})`)
    rg.addColorStop(1, `rgba(${nb.c},0)`)
    c.fillStyle = rg
    c.beginPath()
    c.arc(px, py, rad, 0, 7)
    c.fill()
  })
  c.globalCompositeOperation = 'source-over'
  // 偶发流星
  if (!meteor && ts > meteorNext && Math.random() < 0.4) {
    meteor = {
      x: Math.random() * cssW * 0.8,
      y: Math.random() * cssH * 0.3,
      vx: 5 + Math.random() * 4,
      vy: 2.4 + Math.random() * 2,
      life: 1,
    }
    meteorNext = ts + 4500 + Math.random() * 5000
  }
  if (meteor) {
    const m = meteor
    m.x += m.vx * 3
    m.y += m.vy * 3
    m.life -= 0.02
    if (m.life <= 0 || m.x > cssW + 80 || m.y > cssH + 80) meteor = null
    else {
      const grd = c.createLinearGradient(m.x, m.y, m.x - m.vx * 14, m.y - m.vy * 14)
      grd.addColorStop(0, `rgba(255,255,255,${0.8 * m.life})`)
      grd.addColorStop(1, 'rgba(255,255,255,0)')
      c.strokeStyle = grd
      c.lineWidth = 1.6
      c.beginPath()
      c.moveTo(m.x, m.y)
      c.lineTo(m.x - m.vx * 14, m.y - m.vy * 14)
      c.stroke()
    }
  }
}

/** 神经元主题背景（移植原型 drawBrain）：脑体填充 + 发光轮廓 + 皮层密/内核疏的突触装饰。
 *  世界坐标绘制（translate/scale 相机），lineWidth/blur 随缩放，观感与原型一致 */
function drawBrain(c: CanvasRenderingContext2D, ts: number) {
  if (!brainReady || !brainPath || !brainBB) return
  const bb = brainBB
  const lcx = (bb.minX + bb.maxX) / 2
  const lcy = (bb.minY + bb.maxY) / 2
  const { cx, cy, s } = brainAnchor
  const toW = (p: { x: number; y: number }) => ({ x: cx + (p.x - lcx) * s, y: cy + (p.y - lcy) * s })
  c.save()
  c.translate(cam.tx, cam.ty)
  c.scale(cam.k, cam.k)
  // 脑体填充 + 发光轮廓（智慧载体）
  const rg = c.createRadialGradient(cx, cy, 60 * s, cx, cy, 470 * s)
  rg.addColorStop(0, 'rgba(22,74,48,.55)')
  rg.addColorStop(1, 'rgba(8,26,17,.12)')
  c.fillStyle = rg
  c.fill(brainPath)
  c.strokeStyle = 'rgba(63,208,140,.6)'
  c.lineWidth = 2
  c.shadowColor = '#3fd08c'
  c.shadowBlur = 18
  c.stroke(brainPath)
  c.shadowBlur = 0
  // 突触网络：皮层密、内核疏
  c.lineWidth = 1
  for (const [ia, ib] of brainDecoLinks) {
    const p = toW(brainDeco[ia])
    const q = toW(brainDeco[ib])
    c.strokeStyle = `rgba(63,208,140,${brainDeco[ia].cortex ? 0.13 : 0.08})`
    c.beginPath()
    c.moveTo(p.x, p.y)
    c.lineTo(q.x, q.y)
    c.stroke()
  }
  // 装饰神经元：静息闪烁 + 随机放电（参数同原型：0.00045 相位步进、5% 放电窗口）
  brainDeco.forEach((pt, i) => {
    let a = 0.3 + 0.4 * Math.abs(Math.sin(ts * pt.spd + pt.ph))
    let r = pt.r * s
    if (((ts * 0.00045 + i * 0.131) % 1) < 0.05) {
      a = 1
      r += 0.9
      c.shadowColor = '#8dffbe'
      c.shadowBlur = 9
    }
    const p = toW(pt)
    c.fillStyle = `rgba(141,255,190,${a})`
    c.beginPath()
    c.arc(p.x, p.y, r, 0, 7)
    c.fill()
    c.shadowBlur = 0
  })
  c.restore()
}

function drawEdge(c: CanvasRenderingContext2D, e: CanvasEdge, i: number, ts: number) {
  const a = byId.get(e.src)
  const b = byId.get(e.tgt)
  if (!a || !b) return
  if (!nodeVisible(a) || !nodeVisible(b)) return
  const pal = PALETTES[theme.value]
  const pts = edgePath(e, i).map(w2s)
  if (pts.length < 2) return
  const selected = sel?.kind === 'edge' && sel.index === i
  const hi = sel?.kind === 'node' && (e.src === sel.id || e.tgt === sel.id)
  const dim = !!sel && !selected && !hi
  c.beginPath()
  pts.forEach((p, k) => (k ? c.lineTo(p.x, p.y) : c.moveTo(p.x, p.y)))
  c.globalAlpha = dim ? pal.dim : selected ? 1 : hi ? 0.95 : 0.8
  if (selected || hi) {
    c.strokeStyle = pal.edgeHi
    c.lineWidth = 2.2
    c.shadowColor = pal.edgeHi
    c.shadowBlur = 16
  } else {
    c.strokeStyle = pal.edge
    c.lineWidth = 1.3
  }
  c.stroke()
  c.shadowBlur = 0
  if (!dim) {
    // 轴突脉冲：沿路径游走的光点
    const l = polyLen(pts)
    if (l > 60) {
      const q = polyPoint(pts, (((ts * 0.0003 + (i * 0.37) % 1) % 1) * l))
      c.beginPath()
      c.arc(q.x, q.y, selected || hi ? 2.6 : 1.7, 0, 7)
      c.fillStyle = pal.pulse
      c.globalAlpha = selected || hi ? 0.95 : 0.5
      c.shadowColor = pal.pulse
      c.shadowBlur = selected || hi ? 12 : 5
      c.fill()
      c.shadowBlur = 0
    }
  }
  if (selected) {
    const mid = pts[7]
    const text = e.keywords || '关系'
    c.font = '11px "Noto Sans SC","PingFang SC",sans-serif'
    const tw = c.measureText(text).width
    c.fillStyle = 'rgba(4,10,7,.85)'
    rr(c, mid.x - tw / 2 - 7, mid.y - 10, tw + 14, 19, 9)
    c.fill()
    c.strokeStyle = pal.edgeHi
    c.lineWidth = 1
    c.stroke()
    c.fillStyle = pal.edgeHi
    c.textAlign = 'center'
    c.textBaseline = 'middle'
    c.fillText(text, mid.x, mid.y)
  }
  c.globalAlpha = 1
}

function drawNode(c: CanvasRenderingContext2D, n: CanvasNode, ts: number) {
  if (!nodeVisible(n)) return
  const el = ts - n.born
  if (el < 0) return
  const pal = PALETTES[theme.value]
  const ap = easeOutBack(Math.min(1, el / 480))
  const p = w2s(n)
  const col = typeColor(n.type)
  const selected = sel?.kind === 'node' && sel.id === n.id
  const hi = !!(sel && neighbors.has(n.id))
  const dim = !!sel && !selected && !hi
  const breathe = theme.value === 'cosmic' ? 1 + Math.sin(ts * 0.0022 + n.tw) * 0.06 : 1
  const r = Math.max(2, n.r * ap * cam.k * breathe)
  c.globalAlpha = dim ? pal.dim : 1
  // 光晕：选中用动态径向渐变（原型 halo 峰值 0.5），其余用缓存精灵（0.28 同原型常态值）
  if (selected) {
    const halo = c.createRadialGradient(p.x, p.y, r * 0.4, p.x, p.y, r * 2.8)
    halo.addColorStop(0, colorWithAlpha(n.type, 0.5))
    halo.addColorStop(1, colorWithAlpha(n.type, 0))
    c.fillStyle = halo
    c.beginPath()
    c.arc(p.x, p.y, r * 2.8, 0, 7)
    c.fill()
  } else {
    const sp = haloSprite(n.type)
    const hs = r * 2.8
    c.drawImage(sp, p.x - hs, p.y - hs, hs * 2, hs * 2)
  }
  if (theme.value === 'neuron') {
    // 突触触角：四向微摆
    c.strokeStyle = colorWithAlpha(n.type, 0.45)
    c.lineWidth = 1
    for (let k = 0; k < 4; k++) {
      const a2 = n.ang + (k * Math.PI) / 2 + Math.sin(ts * 0.001 + n.tw) * 0.06
      c.beginPath()
      c.moveTo(p.x + Math.cos(a2) * r * 1.05, p.y + Math.sin(a2) * r * 1.05)
      c.lineTo(p.x + Math.cos(a2) * r * 1.9, p.y + Math.sin(a2) * r * 1.9)
      c.stroke()
    }
  } else {
    // 星芒十字
    c.strokeStyle = colorWithAlpha(n.type, 0.55)
    c.lineWidth = 1
    const l = r * (selected ? 3.2 : 2.2) * (1 + Math.sin(ts * 0.003 + n.tw) * 0.1)
    c.beginPath()
    c.moveTo(p.x - l, p.y)
    c.lineTo(p.x + l, p.y)
    c.moveTo(p.x, p.y - l)
    c.lineTo(p.x, p.y + l)
    c.stroke()
  }
  c.beginPath()
  c.arc(p.x, p.y, r, 0, 7)
  c.fillStyle = col
  if (selected || hi) {
    c.shadowColor = col
    c.shadowBlur = selected ? 26 : 18
  } else if (nodes.length <= 150) {
    // 原型所有可见胞体都有 shadowBlur 12 的辉光；节点多时改由精灵光晕承担，保 60fps
    c.shadowColor = col
    c.shadowBlur = 12
  }
  c.fill()
  c.shadowBlur = 0
  c.beginPath()
  c.arc(p.x, p.y, r * 0.36, 0, 7)
  c.fillStyle = 'rgba(255,255,255,.9)'
  c.fill()
  if (selected) {
    c.setLineDash([5, 5])
    c.lineDashOffset = -ts * 0.02
    c.strokeStyle = colorWithAlpha(n.type, 0.9)
    c.lineWidth = 1.4
    c.beginPath()
    c.arc(p.x, p.y, r + 7, 0, 7)
    c.stroke()
    c.setLineDash([])
  }
  // 溯源脉冲：向外扩散的光圈
  if (pulse && pulse.id === n.id) {
    const age = ts - pulse.start
    if (age > 2600) pulse = null
    else {
      const ph = (age % 900) / 900
      c.beginPath()
      c.arc(p.x, p.y, r + 6 + ph * 26, 0, 7)
      c.strokeStyle = hexA(pal.pulse, (1 - ph) * 0.85)
      c.lineWidth = 2
      c.stroke()
    }
  }
  // 标签：碰撞剔除，选中/高亮/悬停优先
  c.font = `${selected ? '600 ' : ''}12px "Noto Sans SC","PingFang SC",sans-serif`
  c.textAlign = 'center'
  c.textBaseline = 'top'
  c.fillStyle = selected ? '#ffffff' : pal.text
  const lw = c.measureText(n.id).width
  const box = { x: p.x - lw / 2, y: p.y + r + 10, w: lw, h: 15 }
  const prio = selected || hi || hoverNode === n
  const collide = labelBoxes.some(
    (bx) => !(box.x > bx.x + bx.w || box.x + box.w < bx.x || box.y > bx.y + bx.h || box.y + box.h < bx.y),
  )
  if (!collide || prio) {
    c.fillText(n.id, p.x, p.y + r + 10)
    labelBoxes.push(box)
  }
  c.globalAlpha = 1
}

// ---------- 主循环 ----------

let rafId = 0
let alive = true

function loop(ts: number) {
  if (!alive) return
  rafId = requestAnimationFrame(loop)
  const c = ctx
  if (!c) return
  // 力导向：alpha 衰减到阈值后停止重算（无交互时零开销）
  if (alpha > 0) {
    stepForces(alpha)
    alpha += (0 - alpha) * 0.022
    if (alpha < 0.02) alpha = 0
  }
  // 相机缓动
  if (camTarget) {
    cam.tx += (camTarget.tx - cam.tx) * 0.12
    cam.ty += (camTarget.ty - cam.ty) * 0.12
    cam.k += (camTarget.k - cam.k) * 0.12
    if (
      Math.abs(camTarget.tx - cam.tx) < 0.5 &&
      Math.abs(camTarget.ty - cam.ty) < 0.5 &&
      Math.abs(camTarget.k - cam.k) < 0.003
    )
      camTarget = null
  }
  if (fade > 0) fade = Math.max(0, fade - 0.05)
  // 大脑轮廓锚定节点云：布局收敛期间跟随重锚，静止后仅在数据变化时重锚一次
  if (alpha > 0 || brainDirty) rebuildBrainWorld()
  const pal = PALETTES[theme.value]
  c.setTransform(dpr, 0, 0, dpr, 0, 0)
  c.fillStyle = pal.bg
  c.fillRect(0, 0, cssW, cssH)
  if (theme.value === 'cosmic') drawSpace(c, ts)
  else drawBrain(c, ts)
  if (vignette) {
    c.fillStyle = vignette
    c.fillRect(0, 0, cssW, cssH)
  }
  labelBoxes = []
  edges.forEach((e, i) => drawEdge(c, e, i, ts))
  for (const n of nodes) drawNode(c, n, ts)
  // 主题切换黑场渐变
  if (fade > 0) {
    c.fillStyle = `rgba(0,0,0,${fade * 0.4})`
    c.fillRect(0, 0, cssW, cssH)
  }
}

// ---------- 数据加载 ----------

async function ensureKb() {
  if (ui.selectedKb?.id === kbId) return
  try {
    const list = await kbApi.list()
    const kb = list.find((k) => k.id === kbId)
    if (kb) ui.setKb(kb)
  } catch {
    // 面包屑兜底失败不阻断图谱页
  }
}

async function loadOverview() {
  loading.value = true
  errorMsg.value = null
  try {
    const data = await graphApi.overview(kbId, OVERVIEW_LIMIT)
    loading.value = false
    if (!data.total_nodes) {
      emptyState.value = true
      syncStats(data, true)
      return
    }
    emptyState.value = false
    // 溯源跳转直达：跳过总览渲染（隔离定位会替换画布，无需先画 50 节点再清掉）
    if (focusLabel.value) {
      loading.value = false
      void focusFromRoute()
      return
    }
    nodes.length = 0
    byId.clear()
    edges.length = 0
    edgeKeys.clear()
    hidden.clear()
    originId = null
    depthHidden.clear()
    sel = null
    neighbors = new Set<string>()
    panel.value = null
    mergeGraph(data, null, true)
    precomputeLayout()
    alpha = 0 // 预计算已收敛，保持静止
    fitView(true)
  } catch (err) {
    loading.value = false
    errorMsg.value = friendlyMessage(err)
  }
}

onMounted(async () => {
  const canvas = canvasEl.value
  ctx = canvas?.getContext('2d') ?? null
  buildStars()
  buildBrainLocal() // 大脑轮廓与突触装饰在局部坐标采样一次
  resizeCanvas()
  bindEvents()
  rafId = requestAnimationFrame(loop)
  void ensureKb()
  await loadOverview()
})

function bindEvents() {
  const canvas = canvasEl.value
  if (!canvas) return
  canvas.addEventListener('mousedown', onCanvasMouseDown)
  canvas.addEventListener('mousemove', onCanvasMouseMove)
  canvas.addEventListener('dblclick', onCanvasDblClick)
  canvas.addEventListener('wheel', onCanvasWheel, { passive: false })
  window.addEventListener('mouseup', onWindowMouseUp)
  window.addEventListener('resize', onWindowResize)
}

onBeforeUnmount(() => {
  alive = false
  cancelAnimationFrame(rafId)
  const canvas = canvasEl.value
  if (canvas) {
    canvas.removeEventListener('mousedown', onCanvasMouseDown)
    canvas.removeEventListener('mousemove', onCanvasMouseMove)
    canvas.removeEventListener('dblclick', onCanvasDblClick)
    canvas.removeEventListener('wheel', onCanvasWheel)
  }
  window.removeEventListener('mouseup', onWindowMouseUp)
  window.removeEventListener('resize', onWindowResize)
})
</script>

<template>
  <div class="graph-wrap" :class="{ 'panel-open': panel !== null }">
    <canvas ref="canvasEl" class="graph-canvas"></canvas>

    <!-- 加载 / 错误 / 空态 -->
    <div v-if="loading" class="graph-state">
      <div class="graph-state-spinner"></div>
      <p>图谱加载中…</p>
    </div>
    <div v-else-if="errorMsg" class="graph-state">
      <p>{{ errorMsg }}</p>
      <button class="btn btn-plain btn-sm" @click="loadOverview">重试</button>
    </div>
    <div v-else-if="emptyState" class="graph-state">
      <p class="graph-state-main">上传文档后，这里会展示知识图谱</p>
      <button class="btn btn-plain btn-sm" @click="router.push({ name: 'documents', params: { kbId } })">
        去上传文档
      </button>
    </div>

    <!-- 截断提示 -->
    <div v-if="!loading && !errorMsg && !emptyState && truncated" class="graph-cap">
      已显示 {{ shownCount }} / 共 {{ totalCount }} 个实体，点击节点或搜索可查看更多
    </div>

    <!-- 工具栏 -->
    <div class="graph-toolbar">
      <button class="gt-btn" title="搜索实体" @click="toggleSearch">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="7" />
          <path d="M21 21l-4.3-4.3" />
        </svg>
        搜索
      </button>
      <div class="theme-switch">
        <button :class="{ active: theme === 'neuron' }" @click="setTheme('neuron')">神经元网络</button>
        <button :class="{ active: theme === 'cosmic' }" @click="setTheme('cosmic')">宇宙星空</button>
      </div>
      <!-- 展开层级（走查增强 #2）：既是 expand 请求层数，也是画面动态筛选器 -->
      <div class="depth-switch" role="group" aria-label="展开层级">
        <button
          v-for="d in ([1, 2, 3] as const)"
          :key="d"
          :class="{ active: expandDepth === d }"
          :title="`以最近展开原点为中心，显示 ${d} 层内的实体`"
          @click="expandDepth = d"
        >
          {{ d }} 层
        </button>
      </div>
      <button class="gt-btn" title="放大" @click="zoomStep(1.25)">＋</button>
      <button class="gt-btn" title="缩小" @click="zoomStep(0.8)">－</button>
      <button class="gt-btn" title="重置视图" @click="resetView">重置</button>
    </div>

    <!-- 图例：按当前数据动态生成 -->
    <div v-if="legend.length && !emptyState" class="graph-filter">
      <div class="gf-head">实体类型</div>
      <label v-for="t in legend" :key="t.type" class="gf-row">
        <input type="checkbox" :checked="t.on" @change="toggleType(t.type, $event)" />
        <span class="gf-dot" :style="{ background: t.color, boxShadow: `0 0 6px ${t.color}` }"></span>
        {{ t.label }}
      </label>
    </div>

    <!-- 搜索抽屉：输入即搜 → 点结果定位并展开邻居 -->
    <div class="graph-search" :class="{ open: searchOpen }">
      <div class="gs-head">
        搜索图谱
        <span class="gs-close" @click="toggleSearch">×</span>
      </div>
      <input
        ref="searchInputEl"
        v-model="searchQuery"
        class="gs-input"
        placeholder="输入实体名称模糊搜索，如：限流"
        @input="onSearchInput"
      />
      <div v-if="!searchQuery.trim()" class="gs-empty">输入关键词，搜索知识库中的实体</div>
      <div v-else-if="searchLoading" class="gs-empty">搜索中…</div>
      <div v-else-if="!searchResults.length" class="gs-empty">无匹配实体</div>
      <template v-else>
        <div v-for="lb in searchResults" :key="lb" class="gs-item" @click="pickResult(lb)">
          <span class="gs-dot"></span>
          <span class="gs-name">{{ lb }}</span>
        </div>
      </template>
    </div>

    <!-- 操作提示 -->
    <div v-if="!emptyState && !loading && !errorMsg" class="graph-hint">
      拖拽平移 · 滚轮缩放 · 点击节点 / 连线查看详情 · 双击空白复位 · 节点可拖动 · 层级按钮筛选画面
    </div>

    <!-- 返回问答胶囊（?from=chat 溯源联动） -->
    <div v-if="showBack" class="graph-back" title="返回问答页" @click="backToChat">
      <span>← 返回问答 · 查看「<b>{{ focusLabel }}</b>」的依据</span>
      <span class="gb-x" title="结束本次溯源联动" @click.stop="backDismissed = true">×</span>
    </div>

    <!-- 详情面板 -->
    <div class="graph-panel" :class="{ open: panel !== null }">
      <button class="gp-close" @click="clearSelection()">×</button>
      <template v-if="panel && panel.kind === 'node'">
        <div class="gp-title">{{ panel.id }}</div>
        <div class="gp-tags">
          <span class="tag" :style="{ background: panel.tagBg, color: panel.color, borderColor: panel.tagBorder }">
            {{ panel.typeLabel }}
          </span>
          <span class="tag">关联 {{ panel.degree }} 条</span>
        </div>
        <div class="gp-row">
          <span class="gp-k">描述</span>
          <!-- 走查增强 #3：长描述收起，超过 5 行截断 + 查看更多（弹窗看全文） -->
          <span class="gp-v gp-desc" :class="{ clamp: !descFull }">{{ panel.description || '暂无描述' }}</span>
        </div>
        <button
          v-if="panel.description && panel.description.length > 120"
          class="gp-more"
          @click="descFull = !descFull"
        >
          {{ descFull ? '收起' : '查看更多' }}
        </button>
        <div class="gp-row">
          <span class="gp-k">来源文档</span>
          <span class="gp-v gp-mono">{{ panel.filePath || '未知' }}</span>
        </div>
        <div class="gp-sub">关联关系（{{ panel.rels.length }}）</div>
        <div
          v-for="r in panel.rels"
          :key="r.edgeIndex"
          class="gp-rel"
          @click="selectEdge(r.edgeIndex)"
        >
          <span class="gp-rel-type">{{ r.keywords || '关系' }}</span>
          <span class="gp-rel-text">{{ r.dir }}</span>
        </div>
        <button class="gp-expand" @click="expandFromPanel">⊕ 展开邻居（按需加载）</button>
      </template>
      <template v-else-if="panel && panel.kind === 'edge'">
        <div class="gp-title">{{ panel.keywords || '关系' }}</div>
        <div class="gp-tags">
          <span class="tag">关系</span>
          <span v-if="panel.weight !== null" class="tag">权重 {{ panel.weight }}</span>
        </div>
        <div class="gp-row">
          <span class="gp-k">关系路径</span>
          <span class="gp-v">{{ panel.srcId }} → {{ panel.tgtId }}</span>
        </div>
        <div class="gp-row">
          <span class="gp-k">说明</span>
          <span class="gp-v gp-desc" :class="{ clamp: !descFull }">{{ panel.description || '暂无说明' }}</span>
        </div>
        <button
          v-if="panel.description && panel.description.length > 120"
          class="gp-more"
          @click="descFull = !descFull"
        >
          {{ descFull ? '收起' : '查看更多' }}
        </button>
        <div class="gp-row">
          <span class="gp-k">来源文档</span>
          <span class="gp-v gp-mono">{{ panel.filePath || '未知' }}</span>
        </div>
        <div class="gp-sub">两端实体</div>
        <div class="gp-rel" @click="selectNode(panel.srcId)">
          <span class="gp-rel-type">实体</span>
          <span class="gp-rel-text">{{ panel.srcId }}</span>
        </div>
        <div class="gp-rel" @click="selectNode(panel.tgtId)">
          <span class="gp-rel-type">实体</span>
          <span class="gp-rel-text">{{ panel.tgtId }}</span>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped src="./graph.css"></style>
