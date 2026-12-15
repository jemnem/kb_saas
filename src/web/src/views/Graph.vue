<script setup lang="ts">
/**
 * 知识图谱页（MVP3 Stage 3）：Canvas 力导向图 + 星空视觉 + 搜索/详情面板。
 *
 * - 数据源：三个只读接口（api/graph.ts）——总览取关联度前 50，其余靠
 *   「展开邻居 / 搜索定位」按需加载；按 id 去重合并，边按 src+tgt 去重
 * - 渲染：移植原型 mvp3-prototype.html 的命中拾取 / 相机 / 标签碰撞逻辑；
 *   画布内部状态（节点位置、相机、力导向 alpha）全用普通对象，只有 UI 需要
 *   的少量状态（选中面板、层级开关、可见数统计）做成响应式
 * - 布局：总览预计算收敛一次后静止；展开时新节点散布在所点节点附近
 *   （半径 80~150），只对受影响区域做局部力导向收敛，alpha 衰减到阈值即停
 * - 视觉：宇宙星空主题（深蓝底 + 三层视差星场 / 星云 / 流星）；节点为暖橙系
 *   脉冲星（双环呼吸 + 十字芒，选中波纹扩散；样式选自 mvp3-node-styles.html
 *   「己 · 脉冲星」，度数越高越亮，核渐变/光晕按度数分档缓存精灵），选中/悬停放大突出
 * - ?focus= 溯源：search 定位实体 → expand 一层邻居 → 居中 + 脉冲高亮；
 *   from=chat 时显示「返回问答」胶囊
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { graphApi, type GraphData } from '../api/graph'
import { documentsApi, type DocListItem } from '../api/documents'
import { kbApi, type KB } from '../api/kb'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

// ---------- 画布内部数据结构（普通对象，刻意不做成响应式） ----------

interface CanvasNode {
  id: string // 实体名（LightRAG 图存储以实体名为主键）
  description: string
  filePath: string
  degree: number
  bw: number // 影响面（branch_weight：二跳内可达实体数，与总览排序同口径）
  boundary: boolean // doc 模式：来自其他文档的边界实体（暗态渲染）
  r: number // 星形外接半径（基础档）
  x: number
  y: number
  vx: number
  vy: number
  born: number // 出场动画起点（stagger）
  tw: number // 闪烁相位
  sc: number // 当前视觉缩放（选中/悬停 1.6 倍弹出的缓动值）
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
  degree: number
  boundary: boolean
  description: string
  filePath: string
  rels: { edgeIndex: number; keywords: string; weight: number | null; otherId: string; otherLabel: string }[]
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

// ---------- 常量 ----------

const MAX_NODES = 300 // 画布节点上限（超过提示缩小范围）
const OVERVIEW_LIMIT = 10 // 总览实体数（展现规则定稿：默认按复合权重 Top 10）
const PICK_MIN_PX = 12 // 节点点击热区下限（屏幕像素）：渲染半径再小也保底 24×24px 可点目标
const PANEL_W = 320 // 详情面板宽度（与 graph.css .graph-panel 的 width 保持一致）
const ZOOM_MIN = 0.35
const ZOOM_MAX = 2.6

/** 星空画布配色（移植原型 GPAL.cosmic） */
const PAL = {
  bg: '#070a18',
  edge: 'rgba(159,208,255,.30)',
  edgeHi: '#ffe9b8',
  pulse: '#ffffff',
  text: '#c9d5ee',
  dim: 0.14,
} as const

// ---------- 路由与上下文 ----------

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
// kbId 用 ref：切库只换路由参数（同组件实例不重建），watch 里全量复位后重载
const kbId = ref(String(route.params.kbId))

const focusLabel = ref(route.query.focus ? String(route.query.focus) : '')
const fromChat = route.query.from === 'chat'
const backDismissed = ref(false)
const showBack = computed(() => fromChat && focusLabel.value !== '' && !backDismissed.value)

function backToChat() {
  // 携带 restore 标记：Chat 页凭它读取 sessionStorage 面板快照，重开来源面板并定位条目
  router.push({ name: 'chat', params: { kbId: kbId.value }, query: { restore: '1' } })
}

// ---------- 响应式 UI 状态 ----------

const loading = ref(true)
const errorMsg = ref<string | null>(null)
const emptyState = ref(false)
const panel = ref<PanelData | null>(null)
const descFull = ref(false) // 走查增强 #3：详情描述默认收起，切换选中项时复位
watch(panel, () => (descFull.value = false))
// 关联实体展示档位：Top 10（默认）/ 自定义条数，跨实体保持；列表按关联度排序后截断
const relTopMode = ref<'top' | 'custom'>('top')
const relCustomN = ref(5)

/** 关联实体按关联度排序：对端影响面（branch_weight，与总览同口径）→ 边权重 → 对端度数 → 名称稳定兜底 */
const panelRels = computed(() => {
  const p = panel.value
  if (!p || p.kind !== 'node') return []
  const list = [...p.rels]
  list.sort((a, b) => {
    const oa = byId.get(a.otherId)
    const ob = byId.get(b.otherId)
    const bw = (ob?.bw ?? 0) - (oa?.bw ?? 0)
    if (bw) return bw
    const w = (b.weight ?? 0) - (a.weight ?? 0)
    if (w) return w
    const dg = (ob?.degree ?? 0) - (oa?.degree ?? 0)
    if (dg) return dg
    return a.otherLabel.localeCompare(b.otherLabel)
  })
  const n = relTopMode.value === 'top' ? 10 : Math.max(1, Math.min(99, Math.floor(relCustomN.value) || 1))
  return list.slice(0, n)
})
const panelRelsTotal = computed(() => (panel.value && panel.value.kind === 'node' ? panel.value.rels.length : 0))
// 可见数统计：不落展示条，只喂展开/定位 toast（「画面 N 个实体 / 共 M 个」）
const shownCount = ref(0)
const totalCount = ref(0)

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

let drag: { n: CanvasNode; moved: boolean; sx: number; sy: number } | null = null
let pan: { sx: number; sy: number; tx: number; ty: number } | null = null
let down: { x: number; y: number } | null = null
let hoverNode: CanvasNode | null = null
let hoverEdge: number | null = null
let labelBoxes: { x: number; y: number; w: number; h: number }[] = []

// 星空背景装饰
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

let vignette: CanvasGradient | null = null
const haloSprites = new Map<number, HTMLCanvasElement>() // 按度数档缓存光晕精灵
const coreSprites = new Map<number, HTMLCanvasElement>() // 按度数档缓存脉冲星核渐变精灵

// ---------- 配色（单一色系：暖橙主色，按度数分档调明度） ----------

const NODE_HUE = 34 // 暖橙主色相
const NODE_SAT = 92
const NODE_LIGHTNESS = [64, 68, 73, 78, 84] // 度数越高越亮（枢纽更醒目）

/** 度数分档（0~4）：光晕精灵与明度共用一套档位，缓存键即档号 */
function degreeBucket(deg: number): number {
  if (deg <= 1) return 0
  if (deg <= 3) return 1
  if (deg <= 7) return 2
  if (deg <= 15) return 3
  return 4
}

/** 带透明度的同档颜色（光晕 / 双环 / 波纹用） */
function nodeColorA(deg: number, a: number): string {
  return `hsla(${NODE_HUE},${NODE_SAT}%,${NODE_LIGHTNESS[degreeBucket(deg)]}%,${a})`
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

/** 节点是否可见：层级筛选命中即隐藏 */
function nodeVisible(n: CanvasNode): boolean {
  return !depthHidden.has(n.id)
}

function pickNode(p: { x: number; y: number }): CanvasNode | null {
  for (let i = nodes.length - 1; i >= 0; i--) {
    const n = nodes[i]
    if (!nodeVisible(n)) continue
    const s = w2s(n)
    // 热区独立于渲染尺寸：max(12, 渲染半径) 屏幕像素，缩小后仍可点中
    if (Math.hypot(p.x - s.x, p.y - s.y) < Math.max(PICK_MIN_PX, n.r * cam.k)) return n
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
  // 详情面板打开时右侧被面板遮挡，改对准可见区域中心，避免聚焦节点藏在面板底下
  const cx = panel.value ? (cssW - PANEL_W) / 2 : cssW / 2
  camTarget = { tx: cx - n.x * k, ty: cssH / 2 - n.y * k, k }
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

/** 星云锚定知识簇质心：以度数最高的枢纽为簇心，把节点按最近枢纽归簇（K=1 聚类） */
function buildNebulas() {
  if (!nodes.length) return
  const hubs = [...nodes].sort((a, b) => b.degree - a.degree).slice(0, 3)
  const colors = ['63,208,140', '96,130,255', '255,206,120']
  const members: CanvasNode[][] = hubs.map(() => [])
  for (const nd of nodes) {
    let bi = 0
    let bd = Infinity
    for (let i = 0; i < hubs.length; i++) {
      const d = Math.hypot(nd.x - hubs[i].x, nd.y - hubs[i].y)
      if (d < bd) {
        bd = d
        bi = i
      }
    }
    members[bi].push(nd)
  }
  nebulas = []
  members.forEach((ms, gi) => {
    if (!ms.length) return
    let cx = 0
    let cy = 0
    for (const m of ms) {
      cx += m.x
      cy += m.y
    }
    cx /= ms.length
    cy /= ms.length
    let rad = 130
    for (const m of ms) {
      const d = Math.hypot(m.x - cx, m.y - cy)
      rad = Math.max(rad, d * 1.35 + 110)
    }
    nebulas.push({ x: cx, y: cy, r: rad, c: colors[gi % colors.length] })
  })
  nebulas.push({ x: 0, y: 0, r: 470, c: '120,140,200', base: true })
}

// ---------- 数据合并（去重 + 局部布局） ----------

/** 画面可见实体数：同时排除类型隐藏与层级筛选命中的节点 */
function updateShownCount() {
  let c = 0
  for (const n of nodes) if (nodeVisible(n)) c++
  shownCount.value = c
}

function syncStats(data?: GraphData) {
  updateShownCount()
  if (data) totalCount.value = data.total_nodes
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
    // 被筛掉的选中项自动清除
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
function mergeGraph(data: GraphData, seed: CanvasNode | null): { addedNodes: number; addedEdges: number } {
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
      description: raw.description ?? '',
      filePath: raw.file_path ?? '',
      degree: deg,
      bw: raw.branch_weight ?? 0,
      boundary: raw.boundary === true,
      // 星形外接半径：整体缩档 ×0.7（10→4.2、18→7.7、3.2→1.33，即旧圆形 ~0.42），sqrt 收敛防爆；
      // 点击热区与渲染解耦（pickNode 保底 12px），缩小不损失可用性
      r: 4.2 + Math.min(7.7, 1.33 * Math.sqrt(deg)),
      x,
      y,
      vx: 0,
      vy: 0,
      born: t0 + seq * 55, // 出场 stagger 同原型 55ms
      tw: Math.random() * 7,
      sc: 1,
      active: true,
      fixed: false,
    }
    nodes.push(node)
    byId.set(node.id, node)
    affected.add(node)
    addedNodes++
    seq++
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
  }
  syncStats(data)
  if (capped) toast(`画布节点已达 ${MAX_NODES} 上限，请缩小范围`, 'warn')
  return { addedNodes, addedEdges }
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
        weight: x.e.weight,
        otherId,
        otherLabel,
      }
    })
  panel.value = {
    kind: 'node',
    id: n.id,
    degree: n.degree,
    boundary: n.boundary,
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

/** 关联实体名点击：跳到对端实体详情，画布相机对准 + 脉冲高亮对端（探索闭环）；对端未加载时引导先展开 */
function jumpRelated(r: { otherId: string; otherLabel: string }) {
  if (byId.get(r.otherId)) selectNode(r.otherId, { pulse: true })
  else toast(`「${r.otherLabel}」未加载到画布，可展开邻居或搜索定位后再跳转`, 'warn')
}

function clearSelection() {
  sel = null
  neighbors = new Set<string>()
  panel.value = null
}

// ---------- 展开邻居 / 搜索定位 ----------

/** 展开层级（走查增强 #2：热点实体可控连接长度，默认 2 层，工具栏可调 1/2/3）。
 *  **含目标计数**（2026-12-14 定稿）：N 层 = 目标实体 + N-1 跳邻居；
 *  1 层 = 只看目标本身（聚焦工具）。引擎接口按跳数取（最小 1），故请求跳数 =
 *  max(1, N-1)，N=1 时拿到结果后再剥掉邻居（stripToHops）。
 *  默认 2 层（2026-12-15 定稿）：逐层点开为主路径——点谁展开谁的直接邻居
 *  （点 A → B1-B5，点 B1 → C11-C15），每步增量小、每层内容完整；depth≥2 的
 *  多层展开是配额采样（每邻居最多 8 个后代），一次开多层易把采样误读成全貌，
 *  3 层留给用户按需切换。
 *  层级同时是画面筛选器：变更时以原点为根 BFS 重算可见范围。
 *  每次展开另有接口节点数上限（EXPAND_LIMIT）、每邻居后代配额（后端分流）
 *  与画布 300 上限多重收敛。 */
const expandDepth = ref<1 | 2 | 3>(2)
const EXPAND_LIMIT = 120
/** 展开分批档位：首展 40 防一次性铺满画面，继续展开递增取增量。后端 limit 是
 *  全局 TopN 非游标——固定 limit 重复展开只会拿到同一批子集，递增才有新邻居 */
const EXPAND_BATCH = [40, 100, 200] as const
const expandOriginId = ref<string | null>(null) // 分批上下文：最近一次面板展开的对象
let expandBatch = 0 // 命中 EXPAND_BATCH 的档位
const canExpandMore = ref(false) // 最近一次展开仍有未加载存量 → 详情面板出「继续展开」

/** 请求跳数：N 层含目标 → N-1 跳，引擎最小 1 */
const expandHops = computed<1 | 2 | 3>(() => Math.max(1, expandDepth.value - 1) as 1 | 2 | 3)

/** 把接口返回裁到「含目标 N 层」口径（仅 N=1 实际生效——引擎按跳数返回，N≥2 时已满足） */
function stripToHops(data: GraphData, label: string): GraphData {
  if (expandDepth.value - 1 >= 1) return data
  // 裁剪是展示口径不是加载截断：清掉截断标记，避免误出「继续展开」入口
  return { ...data, nodes: data.nodes.filter((n) => n.id === label), edges: [], is_truncated: false }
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
  // 换了展开对象重置批次；同一节点继续展开按 40→100→200 递增取增量
  if (expandOriginId.value !== n.id) {
    expandOriginId.value = n.id
    expandBatch = 0
  }
  const limit = EXPAND_BATCH[Math.min(expandBatch, EXPAND_BATCH.length - 1)]
  const kbAtReq = kbId.value
  let data: GraphData
  try {
    data = stripToHops(await graphApi.expand(kbId.value, n.id, expandHops.value, limit), n.id)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
    return
  }
  if (kbAtReq !== kbId.value) return // 请求期间已切库：旧库展开结果不入画
  const { addedNodes, addedEdges } = mergeGraph(data, n)
  // 记录展开原点并按当前层级重算可见范围：已画出来的第 N+1 层节点会被隐藏
  originId = n.id
  applyDepthFilter()
  // 分批判定：只有「本批返回数顶满档位」才代表递增 limit 有增量——is_truncated 的
  // 后端语义是引擎深度边界/配额分流截断，同 depth 递增 limit 拿不到那些节点
  // （实测 32 实体库 limit 40/100/200 返回同一 21 节点子集且恒 truncated），
  // 拿它判批会让「继续展开」永远在且点击永远零增量；画布顶满则不再给入口
  const hasMore = data.nodes.length >= limit && nodes.length < MAX_NODES
  if (hasMore) expandBatch = Math.min(expandBatch + 1, EXPAND_BATCH.length - 1)
  canExpandMore.value = hasMore
  if (addedNodes || addedEdges) {
    toast(
      hasMore
        ? `已展开 ${addedNodes} 个新邻居，仍有存量可「继续展开」`
        : `已展开邻居：画面 ${updateShownCountAndTotal()} 个实体 / 共 ${totalCount.value} 个`,
    )
  } else if (expandDepth.value === 1) {
    // 1 层视图被 stripToHops 裁到只剩目标：不加节点是展示口径，明确说清不是没反应
    toast('1 层视图只显示目标本身，切到 2/3 层可展开邻居', 'warn')
  } else if (hasMore) {
    // 本批返回的邻居已全部在画面上：递增 limit 再请求才有增量（全局 TopN 非游标）
    toast('该实体的邻居还有存量，点「继续展开」加载下一批', 'warn')
  } else {
    toast('该实体的邻居已全部加载')
  }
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
  const kbAtReq = kbId.value
  let data: GraphData
  try {
    data = stripToHops(await graphApi.expand(kbId.value, label, expandHops.value, EXPAND_LIMIT), label)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
    return
  }
  if (kbAtReq !== kbId.value) return // 请求期间已切库：旧库定位结果不入画
  if (isolated) resetCanvasData() // 溯源隔离视图：清掉总览残留，只画目标 + 当前层级关联实体
  mergeGraph(data, null)
  if (isolated) {
    precomputeLayout()
    alpha = 0
    fitView(true)
  }
  const node = byId.get(label)
  if (!node) {
    if (!before) toast('未找到实体', 'warn')
    else selectNode(label, { focus: true, pulse: true })
    return
  }
  // 定位成功即成为新的展开原点：以它为根按当前层数重筛画面。
  // 定位是独立展开入口（EXPAND_LIMIT 一次到位），分批上下文作废，面板再展开从头计批
  originId = label
  applyDepthFilter()
  syncStats(data)
  expandOriginId.value = null
  canExpandMore.value = false
  selectNode(label, { focus: true, pulse: true })
  if (!before) toast(`已定位「${label}」：画面 ${shownCount.value} 个实体`)
}

/** ?focus= 溯源入口：先 search 把关键词解析成实际实体名（找不到提示），再隔离定位 */
async function focusFromRoute() {
  const q = focusLabel.value
  try {
    const res = await graphApi.search(kbId.value, q, 5)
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
    const res = await graphApi.search(kbId.value, q)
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

/** 每帧为 300 个节点各建一次径向渐变太贵：按度数档缓存光晕精灵 */
function haloSprite(bucket: number): HTMLCanvasElement {
  let sp = haloSprites.get(bucket)
  if (sp) return sp
  sp = document.createElement('canvas')
  sp.width = 128
  sp.height = 128
  const c = sp.getContext('2d')
  if (c) {
    const l = NODE_LIGHTNESS[bucket]
    const g = c.createRadialGradient(64, 64, 26, 64, 64, 64)
    g.addColorStop(0, `hsla(${NODE_HUE},${NODE_SAT}%,${l}%,0.28)`)
    g.addColorStop(1, `hsla(${NODE_HUE},${NODE_SAT}%,${l}%,0)`)
    c.fillStyle = g
    c.fillRect(0, 0, 128, 128)
  }
  haloSprites.set(bucket, sp)
  return sp
}

/** 脉冲星核（mvp3-node-styles.html 己样式）：亮心→主色→暗边的径向渐变圆。
 * 每帧为 300 个节点各建一次径向渐变太贵：同 halo 一样按度数档缓存精灵，
 * drawImage 缩放绘制（硬边圆，与原型 fill(arc) 一致）。 */
function coreSprite(bucket: number): HTMLCanvasElement {
  let sp = coreSprites.get(bucket)
  if (sp) return sp
  sp = document.createElement('canvas')
  sp.width = 64
  sp.height = 64
  const c = sp.getContext('2d')
  if (c) {
    const l = NODE_LIGHTNESS[bucket]
    const g = c.createRadialGradient(32, 32, 0, 32, 32, 32)
    g.addColorStop(0, `hsl(${NODE_HUE},${NODE_SAT - 20}%,96%)`)
    g.addColorStop(0.5, `hsl(${NODE_HUE},${NODE_SAT}%,${l}%)`)
    g.addColorStop(1, `hsl(${NODE_HUE},${NODE_SAT}%,${Math.max(30, l - 14)}%)`)
    c.fillStyle = g
    c.beginPath()
    c.arc(32, 32, 32, 0, 7)
    c.fill()
  }
  coreSprites.set(bucket, sp)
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

function drawEdge(c: CanvasRenderingContext2D, e: CanvasEdge, i: number, ts: number) {
  const a = byId.get(e.src)
  const b = byId.get(e.tgt)
  if (!a || !b) return
  if (!nodeVisible(a) || !nodeVisible(b)) return
  const pts = edgePath(e, i).map(w2s)
  if (pts.length < 2) return
  const selected = sel?.kind === 'edge' && sel.index === i
  const hi = sel?.kind === 'node' && (e.src === sel.id || e.tgt === sel.id)
  const dim = !!sel && !selected && !hi
  c.beginPath()
  pts.forEach((p, k) => (k ? c.lineTo(p.x, p.y) : c.moveTo(p.x, p.y)))
  c.globalAlpha = dim ? PAL.dim : selected ? 1 : hi ? 0.95 : 0.8
  if (selected || hi) {
    c.strokeStyle = PAL.edgeHi
    c.lineWidth = 2.2
    c.shadowColor = PAL.edgeHi
    c.shadowBlur = 16
  } else {
    c.strokeStyle = PAL.edge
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
      c.fillStyle = PAL.pulse
      c.globalAlpha = selected || hi ? 0.95 : 0.5
      c.shadowColor = PAL.pulse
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
    c.strokeStyle = PAL.edgeHi
    c.lineWidth = 1
    c.stroke()
    c.fillStyle = PAL.edgeHi
    c.textAlign = 'center'
    c.textBaseline = 'middle'
    c.fillText(text, mid.x, mid.y)
  }
  c.globalAlpha = 1
}

// ---------- 脉冲星节点（样式选自 mvp3-node-styles.html「己 · 脉冲星」；
// 核渐变/光晕按度数档缓存精灵，300 节点 60fps 红线） ----------

function drawNode(c: CanvasRenderingContext2D, n: CanvasNode, ts: number) {
  if (!nodeVisible(n)) return
  const el = ts - n.born
  if (el < 0) return
  const ap = easeOutBack(Math.min(1, el / 480))
  const p = w2s(n)
  const selected = sel?.kind === 'node' && sel.id === n.id
  const hovered = hoverNode === n
  const hi = !!(sel && neighbors.has(n.id))
  const dim = !!sel && !selected && !hi
  // 选中/悬停放大 ~1.6 倍：缓动逼近目标值，「点谁谁突出」
  n.sc += ((selected || hovered ? 1.6 : 1) - n.sc) * 0.22
  const breathe = 1 + Math.sin(ts * 0.0022 + n.tw) * 0.06
  // doc 模式边界实体：暗态 alpha ~0.35、半径 ×0.8（选中时提亮给出反馈）
  const boundaryAlpha = n.boundary ? (selected ? 0.8 : 0.35) : 1
  const r = Math.max(1.2, n.r * ap * cam.k * breathe) * n.sc * (n.boundary ? 0.8 : 1)
  c.globalAlpha = boundaryAlpha * (dim ? PAL.dim : 1)
  // 光晕：选中用动态径向渐变（原型 halo 峰值 0.5），其余用缓存精灵（0.28 同原型常态值）
  if (selected) {
    const halo = c.createRadialGradient(p.x, p.y, r * 0.4, p.x, p.y, r * 2.8)
    halo.addColorStop(0, nodeColorA(n.degree, 0.5))
    halo.addColorStop(1, nodeColorA(n.degree, 0))
    c.fillStyle = halo
    c.beginPath()
    c.arc(p.x, p.y, r * 2.8, 0, 7)
    c.fill()
  } else {
    const sp = haloSprite(degreeBucket(n.degree))
    const hs = r * 2.8
    c.drawImage(sp, p.x - hs, p.y - hs, hs * 2, hs * 2)
  }
  // 星芒十字（底光）
  c.strokeStyle = nodeColorA(n.degree, 0.55)
  c.lineWidth = 1
  const l = r * (selected ? 3.2 : 2.2) * (1 + Math.sin(ts * 0.003 + n.tw) * 0.1)
  c.beginPath()
  c.moveTo(p.x - l, p.y)
  c.lineTo(p.x + l, p.y)
  c.moveTo(p.x, p.y - l)
  c.lineTo(p.x, p.y + l)
  c.stroke()
  // 脉冲星双环呼吸（mvp3-node-styles.html 己样式）：内外环反相缩放，节律感
  const ringBreathe = 1 + Math.sin(ts * 0.0025 + n.tw) * 0.12
  c.lineWidth = 1.2
  c.strokeStyle = nodeColorA(n.degree, selected ? 0.85 : 0.5)
  c.beginPath()
  c.arc(p.x, p.y, r * 1.5 * ringBreathe, 0, 7)
  c.stroke()
  c.strokeStyle = nodeColorA(n.degree, selected ? 0.5 : 0.25)
  c.beginPath()
  c.arc(p.x, p.y, r * 2.1 * (2 - ringBreathe), 0, 7)
  c.stroke()
  if (selected) {
    // 选中：脉冲波纹向外扩散（两道错相波）
    for (let k = 0; k < 2; k++) {
      const ph = (ts * 0.0012 + k * 0.5 + n.tw * 0.3) % 1
      c.strokeStyle = nodeColorA(n.degree, (1 - ph) * 0.5)
      c.beginPath()
      c.arc(p.x, p.y, r * (1.8 + ph * 4), 0, 7)
      c.stroke()
    }
  }
  // 脉冲星核：亮心→主色→暗边径向渐变（精灵按度数档缓存，缩放绘制）
  const cs = coreSprite(degreeBucket(n.degree))
  c.drawImage(cs, p.x - r, p.y - r, r * 2, r * 2)
  // 溯源脉冲：向外扩散的光圈
  if (pulse && pulse.id === n.id) {
    const age = ts - pulse.start
    if (age > 2600) pulse = null
    else {
      const ph = (age % 900) / 900
      c.beginPath()
      c.arc(p.x, p.y, r + 6 + ph * 26, 0, 7)
      c.strokeStyle = hexA(PAL.pulse, (1 - ph) * 0.85)
      c.lineWidth = 2
      c.stroke()
    }
  }
  // 标签：碰撞剔除，选中/高亮/悬停优先
  c.font = `${selected ? '600 ' : ''}12px "Noto Sans SC","PingFang SC",sans-serif`
  c.textAlign = 'center'
  c.textBaseline = 'top'
  c.fillStyle = selected ? '#ffffff' : PAL.text
  const lw = c.measureText(n.id).width
  const box = { x: p.x - lw / 2, y: p.y + r + 10, w: lw, h: 15 }
  const prio = selected || hi || hovered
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
  c.setTransform(dpr, 0, 0, dpr, 0, 0)
  c.fillStyle = PAL.bg
  c.fillRect(0, 0, cssW, cssH)
  drawSpace(c, ts)
  if (vignette) {
    c.fillStyle = vignette
    c.fillRect(0, 0, cssW, cssH)
  }
  labelBoxes = []
  edges.forEach((e, i) => drawEdge(c, e, i, ts))
  for (const n of nodes) drawNode(c, n, ts)
}

// ---------- 数据加载 ----------

async function ensureKb(list?: KB[]) {
  if (ui.selectedKb?.id === kbId.value) return
  try {
    const kb = (list ?? (await kbApi.list())).find((k) => k.id === kbId.value)
    if (kb) ui.setKb(kb)
  } catch {
    // 面包屑兜底失败不阻断图谱页
  }
}

/** 文档入口（按文档视图定稿）：下拉选项与当前选中的文档路径 */
const docFilter = ref('')
const docOptions = ref<DocListItem[]>([])

async function loadDocOptions() {
  const kbAtReq = kbId.value
  try {
    const list = await documentsApi.list(kbId.value)
    if (kbAtReq !== kbId.value) return // 请求期间已切库：旧库文档下拉作废
    docOptions.value = list.filter((d) => d.file_path) // 无路径的文档无法匹配实体 file_path，不进下拉
  } catch {
    docOptions.value = [] // 静默降级：下拉只有「全部实体」
  }
}

/** 清场：重绘总览 / 文档视图前的画布复位（含层级筛选原点与选中态） */
function resetCanvasData() {
  nodes.length = 0
  byId.clear()
  edges.length = 0
  edgeKeys.clear()
  originId = null
  depthHidden.clear()
  sel = null
  neighbors = new Set<string>()
  panel.value = null
  pulse = null
  hoverNode = null
  hoverEdge = null
  // 分批展开上下文一并作废，避免残留「继续展开」指向已清空的节点
  expandOriginId.value = null
  expandBatch = 0
  canExpandMore.value = false
}

/** 绘制一批总览数据：清场 → 合并 → 预收敛 → 静止居中 */
function renderOverviewData(data: GraphData) {
  emptyState.value = false
  resetCanvasData()
  mergeGraph(data, null)
  precomputeLayout()
  alpha = 0 // 预计算已收敛，保持静止
  fitView(true)
}

async function loadOverview(initial = false) {
  const kbAtReq = kbId.value
  loading.value = true
  errorMsg.value = null
  try {
    const data = await graphApi.overview(kbId.value, OVERVIEW_LIMIT)
    if (kbAtReq !== kbId.value) return // 请求期间已切库：旧库总览作废
    loading.value = false
    if (!data.nodes.length) {
      emptyState.value = true
      syncStats(data)
      return
    }
    // 溯源跳转直达：跳过总览渲染（隔离定位会替换画布，无需先画总览再清掉）。
    // 仅首次进入生效——用户手动切回「全部实体」时不重放 ?focus= 逻辑
    if (initial && focusLabel.value) {
      loading.value = false
      void focusFromRoute()
      return
    }
    renderOverviewData(data)
  } catch (err) {
    if (kbAtReq !== kbId.value) return // 旧库请求失败也不再污染新库错误态
    loading.value = false
    errorMsg.value = friendlyMessage(err)
  }
}

/** 按文档入口重载总览：doc 精确匹配 + 跨文档边界邻居（后端定稿口径），不走 ?focus= */
async function loadDocOverview() {
  const kbAtReq = kbId.value
  loading.value = true
  errorMsg.value = null
  try {
    const data = await graphApi.overview(kbId.value, OVERVIEW_LIMIT, docFilter.value)
    if (kbAtReq !== kbId.value) return // 请求期间已切库：旧库文档视图作废
    loading.value = false
    if (!data.nodes.length) {
      emptyState.value = true
      syncStats(data)
      toast('该文档暂无实体', 'warn')
      return
    }
    renderOverviewData(data)
  } catch (err) {
    if (kbAtReq !== kbId.value) return // 旧库请求失败也不再污染新库错误态
    loading.value = false
    errorMsg.value = friendlyMessage(err)
  }
}

function onDocChange(ev: Event) {
  docFilter.value = (ev.target as HTMLSelectElement).value
  void (docFilter.value ? loadDocOverview() : loadOverview())
}

// ---------- 知识库切换（走查定稿：顶部下拉 + 默认自动选择 + 全量复位重载） ----------

const kbOptions = ref<KB[]>([])

/** 拉知识库下拉选项；kbId 无效（知识库已删除 / 手输链接）时自动落到第一个知识库 */
async function ensureValidKb(): Promise<KB[]> {
  try {
    const list = await kbApi.list()
    kbOptions.value = list
    if (list.length && !list.some((k) => k.id === kbId.value)) {
      // replace 不留无效地址；先改本地 kbId 再 replace——watch 的同值判断会跳过，避免双重加载。
      // 原 ?focus= 溯源指向无效库，一并作废
      kbId.value = list[0].id
      focusLabel.value = ''
      void router.replace({ name: 'graph', params: { kbId: kbId.value } })
    }
    return list
  } catch {
    return [] // 列表拉取失败不阻断：overview 自会给出错误态
  }
}

/** 切库重载：同组件路由参数变化不会重建实例，全量复位画布/面板/搜索/doc 状态后重拉总览 */
async function reloadForKb() {
  resetCanvasData()
  alpha = 0
  camTarget = null
  cam = { tx: cssW / 2, ty: cssH / 2, k: 1 }
  searchOpen.value = false
  searchQuery.value = ''
  searchResults.value = []
  docFilter.value = ''
  errorMsg.value = null
  emptyState.value = false
  shownCount.value = 0
  totalCount.value = 0
  focusLabel.value = '' // 溯源胶囊属于旧库，切库即失效
  void ensureKb() // 顶栏面包屑跟随新库
  void loadDocOptions()
  await loadOverview()
}

function onKbChange(ev: Event) {
  const id = (ev.target as HTMLSelectElement).value
  if (!id || id === kbId.value) return
  // 溯源 query（focus/from）只对旧库有意义，切库不携带
  void router.push({ name: 'graph', params: { kbId: id } })
}

watch(
  () => route.params.kbId,
  (id) => {
    const next = String(id ?? '')
    if (!next || next === kbId.value) return
    kbId.value = next
    void reloadForKb()
  },
)

onMounted(async () => {
  const canvas = canvasEl.value
  ctx = canvas?.getContext('2d') ?? null
  buildStars()
  resizeCanvas()
  bindEvents()
  rafId = requestAnimationFrame(loop)
  // 先校验 kbId（无效时自动落到第一个知识库），再发起任何按库取数的请求
  const kbList = await ensureValidKb()
  void ensureKb(kbList.length ? kbList : undefined)
  void loadDocOptions() // 文档下拉与总览并行加载，失败静默降级
  await loadOverview(true)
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
      <button class="btn btn-plain btn-sm" @click="loadOverview()">重试</button>
    </div>
    <div v-else-if="emptyState" class="graph-state">
      <p class="graph-state-main">上传文档后，这里会展示知识图谱</p>
      <button class="btn btn-plain btn-sm" @click="router.push({ name: 'documents', params: { kbId } })">
        去上传文档
      </button>
    </div>

    <!-- 工具栏 -->
    <div class="graph-toolbar">
      <!-- 知识库切换：切库走路由参数，watch 里全量复位后重载 -->
      <select class="gt-select" :value="kbId" title="切换知识库" @change="onKbChange">
        <option v-for="k in kbOptions" :key="k.id" :value="k.id">{{ k.name }}</option>
      </select>
      <!-- 按文档入口（定稿）：首项「全部实体」= 权重总览；选项为文档路径 -->
      <select class="gt-select" :value="docFilter" title="按文档过滤图谱" @change="onDocChange">
        <option value="">全部实体</option>
        <option v-for="d in docOptions" :key="d.id" :value="d.file_path ?? ''">
          {{ d.display_name || d.file_path }}
        </option>
      </select>
      <button class="gt-btn" title="搜索实体" @click="toggleSearch">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="7" />
          <path d="M21 21l-4.3-4.3" />
        </svg>
        搜索
      </button>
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
        <div v-if="panel.boundary" class="gp-boundary-note">来自其他文档的关联实体</div>
        <div class="gp-title">{{ panel.id }}</div>
        <div class="gp-tags">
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
        <div class="gp-sub-row">
          <span class="gp-sub">关联实体（{{ panelRelsTotal }}）</span>
          <div class="gp-topn" title="按关联度排序取前 N 条展示">
            <button :class="{ active: relTopMode === 'top' }" @click="relTopMode = 'top'">Top 10</button>
            <button :class="{ active: relTopMode === 'custom' }" @click="relTopMode = 'custom'">自定义</button>
            <input
              v-if="relTopMode === 'custom'"
              v-model.number="relCustomN"
              class="gp-topn-n"
              type="number"
              min="1"
              max="99"
            />
          </div>
        </div>
        <div
          v-for="r in panelRels"
          :key="r.edgeIndex"
          class="gp-rel"
        >
          <span class="gp-rel-node" title="查看该实体详情" @click="jumpRelated(r)">{{ r.otherLabel }}</span>
          <span class="gp-rel-type">{{ r.keywords || '关联' }}</span>
          <button class="gp-rel-edge" title="查看这条连线的关系详情" @click="selectEdge(r.edgeIndex)">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M17 4l3 3-3 3M20 7H8" />
              <path d="M7 20l-3-3 3-3M4 17h12" />
            </svg>
            连线
          </button>
          <span class="gp-rel-go" aria-hidden="true">›</span>
        </div>
        <div v-if="panelRelsTotal > panelRels.length" class="gp-rel-more">
          已按关联度取前 {{ panelRels.length }} 条，共 {{ panelRelsTotal }} 条
        </div>
        <button class="gp-expand" @click="expandFromPanel">⊕ 展开邻居（按需加载）</button>
        <!-- 分批展开：上一批被截断且画布未顶满时给出继续入口，重复点击幂等（按 id 去重） -->
        <button
          v-if="canExpandMore && panel.id === expandOriginId"
          class="gp-expand"
          @click="expandFromPanel"
        >
          ⊕ 继续展开更多邻居（下一批）
        </button>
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
        <div class="gp-rel">
          <span class="gp-rel-type">实体</span>
          <span class="gp-rel-node" title="查看该实体详情" @click="selectNode(panel.srcId)">{{ panel.srcId }}</span>
        </div>
        <div class="gp-rel">
          <span class="gp-rel-type">实体</span>
          <span class="gp-rel-node" title="查看该实体详情" @click="selectNode(panel.tgtId)">{{ panel.tgtId }}</span>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped src="./graph.css"></style>
