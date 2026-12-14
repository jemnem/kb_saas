/**
 * 回答溯源（MVP3 v4 收纳式）工具集：
 *
 * - 正文锚点：在 markdown 渲染后的 DOM 上做确定性字符串匹配（实体名 / 关系主体名，
 *   零模型依赖），给命中片段包 <span class="cit-anchor">。铁律：不改 markdown 源文本、
 *   不在 v-html 之前做文本替换（会破坏 md 结构）——只遍历渲染后的文本节点；
 *   全部命中词合成一个正则一次性扫描（按词长降序保证同位置取最长），跳过 code/pre 与
 *   已包裹片段（重复 apply 幂等）。未命中就无锚点。
 * - 锚点状态：.on 实线下划线标示「当前查看中」；hover 一行轻提示（名称 + 类型）。
 * - 计数与条目匹配键：文档按 file_path 去重；实体=entity_name，关系=src→tgt。
 */
import type { Citations } from '../api/chat'

/** 来源面板三组 tab */
export type SrcTab = 'doc' | 'ent' | 'rel'

/** 关系条目的匹配键（面板 reveal / 锚点 data-key 共用） */
export function relKey(r: { src: string; tgt: string }): string {
  return `${r.src}→${r.tgt}`
}

/** chip / 面板头部计数：文档按 file_path 去重（同一文档多片段算一篇） */
export function srcCounts(c: Citations): { doc: number; ent: number; rel: number } {
  return {
    doc: new Set(c.chunks.map((x) => x.file_path)).size,
    ent: c.entities.length,
    rel: c.relationships.length,
  }
}

/** 实体类型中文显示名（未知类型原样展示；与 Graph.vue 的 TYPE_LABELS 同源） */
const TYPE_LABELS: Record<string, string> = {
  person: '人物',
  organization: '组织',
  geo: '地点',
  event: '事件',
  category: '类别',
  technology: '技术',
  concept: '概念',
  component: '组件',
  data: '数据',
  mechanism: '机制',
  method: '方法',
  product: '产品',
  unknown: '未知',
}

export function typeLabel(t: string): string {
  return TYPE_LABELS[t] ?? t
}

// ---------- 正文锚点 ----------

interface AnchorTerm {
  t: string // 匹配词原文
  tab: 'ent' | 'rel' // 对应面板组
  key: string // 面板条目匹配键
}

/** 全部锚点词：实体名 + 关系主体名（与原型一致）；同名去重，实体优先 */
function anchorTerms(c: Citations): AnchorTerm[] {
  const seen = new Set<string>()
  const terms: AnchorTerm[] = []
  for (const e of c.entities) {
    if (e.entity_name && !seen.has(e.entity_name)) {
      seen.add(e.entity_name)
      terms.push({ t: e.entity_name, tab: 'ent', key: e.entity_name })
    }
  }
  for (const r of c.relationships) {
    // 与原型一致：关系信息不完整（无 keywords）时不给主体名标锚点
    if (r.src && r.keywords && r.keywords.length >= 2 && !seen.has(r.src)) {
      seen.add(r.src)
      terms.push({ t: r.src, tab: 'rel', key: relKey(r) })
    }
  }
  // 词长降序：合成的 alternation 正则从左到右优先尝试，长词在前即同位置取最长
  return terms.sort((a, b) => b.t.length - a.t.length)
}

/** 锚点挂载目标：渲染后的 AI 气泡内容容器 */
export function applyAnchors(
  root: HTMLElement | null | undefined,
  cits: Citations | null | undefined,
  activeKey?: string | null,
): void {
  if (!root || !cits) return
  const terms = anchorTerms(cits)
  if (!terms.length) return
  const re = new RegExp(
    terms.map((x) => x.t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'),
    'g',
  )
  const byWord = new Map(terms.map((x) => [x.t, x]))
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => {
      const p = n.parentElement
      // code/pre 内不做锚点；已包裹片段跳过 → 重复 apply 幂等不重复包裹
      return p && p.closest('code,pre,.cit-anchor,.src-chip,.truncated-note')
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT
    },
  })
  const nodes: Text[] = []
  let n: Node | null
  while ((n = walker.nextNode())) nodes.push(n as Text)

  for (const node of nodes) {
    const text = node.textContent ?? ''
    re.lastIndex = 0
    let m: RegExpExecArray | null
    let last = 0
    let matched = false
    const frag = document.createDocumentFragment()
    while ((m = re.exec(text))) {
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)))
      const term = byWord.get(m[0]) ?? terms[0]
      const span = document.createElement('span')
      span.className = 'cit-anchor'
      span.dataset.key = term.key
      span.dataset.tab = term.tab
      span.textContent = m[0]
      frag.appendChild(span)
      last = m.index + m[0].length
      matched = true
      if (m[0].length === 0) re.lastIndex++ // 理论不可达（空词已过滤），防死循环兜底
    }
    if (matched) {
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)))
      node.parentNode?.replaceChild(frag, node)
    }
  }

  if (activeKey) activateAnchor(findAnchor(root, activeKey))
}

/** 维护「当前查看中」锚点：先清掉全部 .on 再点亮目标（传 null 只清不点） */
export function activateAnchor(el: HTMLElement | null | undefined): void {
  document.querySelectorAll('.cit-anchor.on').forEach((a) => a.classList.remove('on'))
  el?.classList.add('on')
}

/** 按匹配键在范围内找锚点（restore 还原用；同 key 多处命中取第一个） */
export function findAnchor(root: HTMLElement, key: string): HTMLElement | null {
  return root.querySelector<HTMLElement>(`.cit-anchor[data-key="${CSS.escape(key)}"]`)
}

// ---------- 锚点交互（hover 轻提示 + 点击导航，事件委托） ----------

let tipEl: HTMLElement | null = null

function ensureTip(): HTMLElement {
  if (!tipEl) {
    tipEl = document.createElement('div')
    tipEl.className = 'cite-tip'
    document.body.appendChild(tipEl)
  }
  return tipEl
}

export function hideAnchorTip(): void {
  tipEl?.classList.remove('open')
}

function showAnchorTip(el: HTMLElement, title: string, sub: string): void {
  const tip = ensureTip()
  tip.innerHTML = '' // 纯文本组装，不拼 HTML（来源内容不可信）
  const b = document.createElement('b')
  b.textContent = title
  const tt = document.createElement('div')
  tt.className = 'tt'
  tt.textContent = sub
  tip.appendChild(b)
  tip.appendChild(tt)
  tip.classList.add('open')
  const r = el.getBoundingClientRect()
  const w = tip.offsetWidth
  tip.style.left = `${Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8)}px`
  tip.style.top = `${r.bottom + 8}px`
}

/** 委托回调从锚点元素反查的轻提示与导航信息 */
export interface AnchorInfo {
  tab: 'ent' | 'rel'
  key: string
  title: string
  sub: string
}

/**
 * 在消息滚动容器上挂锚点交互委托（挂一次，随消息列表重建自动生效）：
 * hover 150ms 显示轻提示、移开 120ms 隐藏；点击回调通知调用方（打开面板 + 定位）。
 * 返回解绑函数。
 */
export function bindAnchorInteractions(
  container: HTMLElement,
  lookup: (a: HTMLElement) => AnchorInfo | null,
  onClick: (a: HTMLElement, info: AnchorInfo) => void,
): () => void {
  let hoverT = 0
  let leaveT = 0
  const anchorOf = (e: MouseEvent): HTMLElement | null =>
    (e.target as HTMLElement | null)?.closest?.('.cit-anchor') ?? null
  const onOver = (e: MouseEvent) => {
    const a = anchorOf(e)
    if (!a) return
    const info = lookup(a)
    if (!info) return
    clearTimeout(leaveT)
    hoverT = window.setTimeout(() => showAnchorTip(a, info.title, info.sub), 150)
  }
  const onOut = (e: MouseEvent) => {
    if (!anchorOf(e)) return
    clearTimeout(hoverT)
    leaveT = window.setTimeout(hideAnchorTip, 120)
  }
  const onClk = (e: MouseEvent) => {
    const a = anchorOf(e)
    if (!a) return
    clearTimeout(hoverT)
    hideAnchorTip()
    const info = lookup(a)
    if (info) onClick(a, info)
  }
  container.addEventListener('mouseover', onOver)
  container.addEventListener('mouseout', onOut)
  container.addEventListener('click', onClk)
  return () => {
    container.removeEventListener('mouseover', onOver)
    container.removeEventListener('mouseout', onOut)
    container.removeEventListener('click', onClk)
    clearTimeout(hoverT)
    clearTimeout(leaveT)
    hideAnchorTip()
  }
}
