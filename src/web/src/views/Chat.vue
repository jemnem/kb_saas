<script setup lang="ts">
/**
 * 问答页：SSE 流式逐字渲染 + 多轮会话 + 片段收藏 + 回答配置（MVP2）。
 *
 * - markdown 渲染：markdown-it（html 关闭）+ DOMPurify 双层防护（utils/markdown 共享），用户消息保持纯文本
 * - 会话持久化：列表/消息来自后端 conversation_message 表，刷新可恢复；新会话本地态，
 *   首条消息发出后由 meta 事件回填 session_id
 * - 片段收藏（MVP2）：弹窗式收藏（默认全选）→ 摘录文档（个人资产）；内容由服务端
 *   按消息引用回读生成，前端只提交 {session_id, msg_created_at, seq}
 * - 回答配置（MVP2）：chat-head 常驻「⚙ 回答设置」抽屉 + 组合摘要 chip，仅作用单次请求
 * - 回答溯源（MVP3 v4 收纳式）：AI 气泡正文轻锚点（渲染后 DOM 确定性匹配）+ 末尾单枚
 *   「依据来源」chip → 右侧 SrcPanel（文档/实体/关系）；「在图谱中查看」跳图谱，
 *   图谱「返回问答」胶囊带 restore query 回来还原面板（sessionStorage 快照）
 * - 交互细节：IME 组合回车不误发、流式期间可预输入、等待提示、复制、错误重试
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { chatApi, sessionsApi, type ChatHistoryMessage, type Citations } from '../api/chat'
import { kbApi } from '../api/kb'
import { excerptApi, type ExcerptMessageRef } from '../api/excerpt'
import {
  configChip,
  configPayload,
  DEFAULT_QUERY_CONFIG,
  type QueryConfig,
} from '../api/queryConfig'
import { renderMd } from '../utils/markdown'
import {
  applyAnchors,
  activateAnchor,
  bindAnchorInteractions,
  findAnchor,
  relKey,
  srcCounts,
  typeLabel,
  type AnchorInfo,
  type SrcTab,
} from '../utils/citations'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'
import CollectDialog, { type CollectTurn } from '../components/CollectDialog.vue'
import ConfigDrawer from '../components/ConfigDrawer.vue'
import AppDialog from '../components/AppDialog.vue'
import SrcPanel from '../components/SrcPanel.vue'

interface ChatMsg {
  role: 'user' | 'assistant'
  content: string
  streaming?: boolean // 流式进行中（渲染光标）
  waiting?: boolean   // 已发出、还没收到首个 token（typing dots）
  pending?: string    // 平滑渲染缓冲：已收到、还没上屏的字符
  citations?: Citations | null // 溯源材料快照（MVP3 v4）：直答/缓存命中无此数据
}

interface ChatSession {
  key: number // 本地会话标识
  id: string | null // 后端 session_id（conversation_session.id），meta 事件回填
  title: string
  custom_title: boolean // 用户手动改过名（MVP3：此后不被自动标题覆盖）
  messages: ChatMsg[]
  errored: string | null // 流中错误文案（居中错误卡展示）
  loaded: boolean // 历史消息是否已从后端拉取
}

// ---------- 引用来源标签化：把尾部 "### References" 列表从正文剥出来 ----------
const _REFS_HEADING = /^#{1,6}\s*References\s*$/im
const _REF_ITEM = /^\s*[*\-+]\s*\[\d+\]\s*(.+)$/

/** 解析回复尾部 References 列表的来源文件名（引擎固定在末尾输出该块） */
function refsOf(content: string): string[] {
  const m = content.match(_REFS_HEADING)
  if (!m || m.index === undefined) return []
  const refs: string[] = []
  for (const line of content.slice(m.index).split('\n')) {
    const it = line.match(_REF_ITEM)
    if (it) refs.push(it[1].trim())
  }
  return refs
}

/** 解析出引用后正文不再重复渲染 References 原始块；没有引用则原样返回 */
function bodyOf(content: string): string {
  if (refsOf(content).length === 0) return content
  const m = content.match(_REFS_HEADING)!
  return content.slice(0, m.index)
}

const TITLE_MAX = 20

function truncateTitle(text: string): string {
  return text.length > TITLE_MAX ? `${text.slice(0, TITLE_MAX)}…` : text
}

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const kbId = String(route.params.kbId)

const kbName = ref('')
const sessions = ref<ChatSession[]>([])
const activeKey = ref<number | null>(null)
const streaming = ref(false)
const input = ref('')
let seq = 0

const activeSession = computed(
  () => sessions.value.find((s) => s.key === activeKey.value) ?? null,
)

// ---------- 侧栏：会话列表（收藏夹已页面化 → 路由 /kb/:kbId/excerpts，MVP2R v2） ----------

// ---------- 回答配置（MVP2 方案 B：抽屉 + 组合摘要 chip，仅作用单次请求） ----------
const cfgDrawerOpen = ref(false)
const queryCfg = ref<QueryConfig>({ ...DEFAULT_QUERY_CONFIG })
const cfgChip = computed(() => configChip(queryCfg.value))

// ---------- 知识库上下文（直接刷新 URL 进入时兜底，与 Documents.vue 同款） ----------
async function ensureKb() {
  if (ui.selectedKb?.id === kbId) {
    kbName.value = ui.selectedKb.name
    return
  }
  try {
    const list = await kbApi.list()
    const kb = list.find((k) => k.id === kbId)
    if (kb) {
      kbName.value = kb.name
      ui.setKb(kb)
    } else {
      kbName.value = '未知知识库'
    }
  } catch {
    kbName.value = '知识库'
  }
}

// ---------- 会话管理 ----------
/** 会话列表加载完成信号：进页立刻提问时，send 必须等列表拉回再决定
 *  "续会话还是建新会话"——否则本地新建的会话会被列表整体替换吞掉
 *  （detached 对象上挂 citations/token，chip 与锚点静默丢失）。 */
let sessionsReady: Promise<void> = Promise.resolve()

/** 进页拉取持久化的会话列表（失败静默降级为空，不阻断提问） */
async function loadSessions() {
  sessionsReady = (async () => {
    try {
      const items = await sessionsApi.list(kbId)
      sessions.value = items.map((it) => ({
        key: ++seq,
        id: it.session_id,
        title: truncateTitle(it.title),
        custom_title: it.custom_title,
        messages: [],
        errored: null,
        loaded: false,
      }))
    } catch {
      sessions.value = []
    }
  })()
  return sessionsReady
}

function newSession() {
  // 当前会话还是空的就不重复建，避免会话列表堆积空项
  if (activeSession.value && activeSession.value.messages.length === 0) return
  const s: ChatSession = {
    key: ++seq,
    id: null,
    title: '新会话',
    custom_title: false,
    messages: [],
    errored: null,
    loaded: true,
  }
  sessions.value.push(s)
  activeKey.value = s.key
}

// ---------- 会话改名 / 删除（MVP3 功能一） ----------
const renamingKey = ref<number | null>(null)
const renameText = ref('')
const delOpen = ref(false)
const delTarget = ref<ChatSession | null>(null)

function startRename(s: ChatSession) {
  renamingKey.value = s.key
  renameText.value = s.title
  requestAnimationFrame(() => {
    const el = document.querySelector<HTMLInputElement>('.sess-rename')
    el?.focus()
    el?.select()
  })
}

function cancelRename() {
  renamingKey.value = null
}

async function commitRename() {
  const s = sessions.value.find((x) => x.key === renamingKey.value)
  renamingKey.value = null
  if (!s) return
  const title = renameText.value.trim()
  if (!title || title === s.title) return
  // 新会话（尚无服务端记录）仅本地改名，不调接口
  if (!s.id) {
    s.title = truncateTitle(title)
    s.custom_title = true
    return
  }
  try {
    const updated = await sessionsApi.rename(kbId, s.id, title)
    s.title = truncateTitle(updated.title)
    s.custom_title = updated.custom_title
    toast('已重命名')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
}

function onRenameKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter') {
    e.preventDefault()
    ;(e.target as HTMLInputElement).blur() // 走 commitRename
  } else if (e.key === 'Escape') {
    cancelRename()
  }
}

function askDelete(s: ChatSession) {
  delTarget.value = s
  delOpen.value = true
}

async function doDeleteSession() {
  const s = delTarget.value
  delOpen.value = false
  if (!s) return
  // 新会话（尚无服务端记录）仅本地移除
  if (!s.id) {
    sessions.value = sessions.value.filter((x) => x !== s)
    if (activeKey.value === s.key) activeKey.value = null
    return
  }
  if (streaming.value && activeKey.value === s.key) abortCtrl.value?.abort() // 先中止再删
  try {
    await sessionsApi.remove(kbId, s.id)
    sessions.value = sessions.value.filter((x) => x !== s)
    if (activeKey.value === s.key) activeKey.value = null // 删除的是当前会话 → 清空对话区
    toast('会话已删除')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
}

async function switchSession(s: ChatSession) {
  if (streaming.value && activeKey.value !== s.key) return // 流式中不切换，避免状态交错
  activeKey.value = s.key
  // 持久化会话首次点开时懒加载历史消息
  if (!s.loaded && s.id) {
    try {
      const msgs = await sessionsApi.messages(kbId, s.id)
      s.messages = msgs.map((m) => ({ role: m.role, content: m.content, citations: m.citations }))
    } catch {
      s.errored = '会话历史加载失败，请稍后重试'
    }
    s.loaded = true
    scrollBottom(true)
  }
  // 消息区 DOM 随会话切换整体重建，正文锚点需要重新挂（applyAnchors 幂等）
  await nextTick()
  mountAllAnchors()
}

// ---------- 消息区自动滚动：贴底跟随最新内容，上滚暂停 ----------
const msgsBox = ref<HTMLElement | null>(null)
const autoScroll = ref(true)

function onMsgsScroll() {
  const el = msgsBox.value
  if (!el) return
  autoScroll.value = el.scrollTop + el.clientHeight >= el.scrollHeight - 30
}

async function scrollBottom(force = false) {
  if (!force && !autoScroll.value) return
  await nextTick()
  const el = msgsBox.value
  if (el) el.scrollTop = el.scrollHeight
}

// ---------- 发送 / 停止 / 重试 ----------
const abortCtrl = ref<AbortController | null>(null)

function removeReply(sess: ChatSession, reply: ChatMsg) {
  const i = sess.messages.indexOf(reply)
  if (i >= 0) sess.messages.splice(i, 1)
}

/** 立即全量上屏缓冲（请求层失败时报错前调用，避免丢已产出内容） */
function flushReply(reply: ChatMsg) {
  if (reply.pending) {
    reply.content += reply.pending
    reply.pending = undefined
    reply.waiting = false
  }
}

async function dispatch(sess: ChatSession, q: string, opts: { resend?: boolean } = {}) {
  if (!opts.resend) sess.messages.push({ role: 'user', content: q })
  sess.errored = null

  const reply: ChatMsg = { role: 'assistant', content: '', streaming: true, waiting: true }
  // push 后取回数组内的 reactive 代理：直接改原始对象不触发响应式（UI 会静默
  // 不更新，直到其他响应式状态变化才一次性渲染——流式效果的致命坑）
  const live = sess.messages[sess.messages.push(reply) - 1]
  streaming.value = true
  autoScroll.value = true
  scrollBottom(true)

  abortCtrl.value = new AbortController()

  // 平滑器与网络流并发：token 入队的同时按节奏上屏，流进行中就可见逐段输出
  let streamDone = false
  const drainDone = (async () => {
    for (;;) {
      const buf = live.pending
      if (buf) {
        const n = Math.max(2, Math.ceil(buf.length / 25))
        live.content += buf.slice(0, n)
        live.pending = buf.slice(n) || undefined
        live.waiting = false
        scrollBottom()
      } else if (streamDone) {
        return
      }
      await new Promise((r) => setTimeout(r, 30))
    }
  })()

  try {
    await chatApi.stream(
      kbId,
      q,
      sess.id,
      {
        onMeta: (id) => (sess.id = id),
        onCitations: (c) => {
          live.citations = c // 时序：meta → citations → token×N → done
        },
        onToken: (t) => {
          live.pending = (live.pending ?? '') + t // 只入队，由平滑器上屏
        },
        onDone: () => {
          streamDone = true
        },
        onError: (msg) => {
          sess.errored = msg
        },
      },
      abortCtrl.value.signal,
      configPayload(queryCfg.value),
    )
    streamDone = true
    await drainDone // 排空剩余缓冲后收尾
  } catch (err) {
    streamDone = true
    if ((err as Error).name === 'AbortError') {
      await drainDone // 用户停止：已收到部分平滑排完（后端也已落库）
    } else {
      flushReply(live)
      sess.errored = friendlyMessage(err)
      await drainDone
    }
  }
  live.streaming = false
  live.waiting = false
  if (!live.content && !sess.errored) {
    sess.errored = '回答流中断，请重试'
  } else if (sess.errored && !live.content) {
    removeReply(sess, live) // 错误且无内容：空泡不留
  }
  streaming.value = false
  abortCtrl.value = null
  scrollBottom()
  // 流式结束（content 不再变化、v-html 停止重渲染）后再挂正文锚点，
  // 避免流式期间每帧重渲染把锚点吞掉；有材料才挂（直答/缓存命中无锚点）
  if (live.citations) {
    await nextTick()
    mountAnchors(sess.messages.indexOf(live))
  }
}

async function send() {
  const q = input.value.trim()
  if (!q || streaming.value) return
  await sessionsReady // 竞态防护：见 sessionsReady 注释

  let sess = activeSession.value
  if (!sess) {
    newSession()
    sess = activeSession.value!
  }
  // 自动标题仅在用户没有手动改过名时生效（MVP3：custom_title 保护）
  if (sess.title === '新会话' && !sess.custom_title) sess.title = truncateTitle(q)
  input.value = ''

  // 刚活跃的会话提到列表最前（最近使用语义）
  sessions.value = [sess, ...sessions.value.filter((s) => s !== sess)]
  void dispatch(sess, q)
}

/** 错误卡「重试」：复述上一条用户消息，不重复压入用户气泡 */
function retry() {
  const sess = activeSession.value
  if (!sess || streaming.value) return
  const lastUser = [...sess.messages].reverse().find((m) => m.role === 'user')
  if (!lastUser) return
  void dispatch(sess, lastUser.content, { resend: true })
}

function stop() {
  abortCtrl.value?.abort()
}

/** Shift+Enter 换行；Enter 发送；IME 组合中的回车不触发发送 */
function onEnter(e: KeyboardEvent) {
  if (e.isComposing || e.shiftKey) return
  e.preventDefault()
  send()
}

async function copyMsg(m: ChatMsg) {
  try {
    await navigator.clipboard.writeText(m.content)
    toast('已复制到剪贴板')
  } catch {
    toast('复制失败，请手动选择文本复制', 'warn')
  }
}

// ---------- 回答溯源（MVP3 功能三 / v4 收纳式：轻锚点 + 单一来源 chip + 右侧面板） ----------
const SRC_PANEL_STORE = 'mvp3.srcPanel'

/** 面板↔图谱往返还原快照（sessionStorage）：sid 会话、mid 消息索引、tab/key 面板条目 */
interface StoredPanel {
  sid: string | null
  mid: number
  tab: SrcTab
  key: string
}

const srcPanelOpen = ref(false)
const srcCits = ref<Citations | null>(null)
const srcPanelEl = ref<InstanceType<typeof SrcPanel> | null>(null)
let srcPanelCtx: StoredPanel | null = null
let restoringPanel = false // 还原流程中不触发「切会话关面板」
let unbindAnchors: (() => void) | null = null

/** 来源 chip 计数：n 文档 · n 实体 · n 关系 */
function srcN(m: ChatMsg) {
  return m.citations ? srcCounts(m.citations) : { doc: 0, ent: 0, rel: 0 }
}

/** 给指定下标的 AI 气泡挂正文锚点（只在渲染后的 DOM 上做确定性匹配；重复挂幂等） */
function mountAnchors(mi: number) {
  const root = msgsBox.value?.querySelector<HTMLElement>(`.msg[data-mi="${mi}"] .md-body`)
  const m = activeSession.value?.messages[mi]
  if (root && m?.citations) applyAnchors(root, m.citations)
}

/** 会话历史就绪后对全部带材料的 AI 消息挂锚点（消息区 DOM 随会话切换重建） */
function mountAllAnchors() {
  const s = activeSession.value
  if (!s) return
  s.messages.forEach((m, i) => {
    if (m.role === 'assistant' && m.citations) mountAnchors(i)
  })
}

/** 打开来源面板；focus 给定时定位面板条目（锚点的 .on 激活由调用方负责） */
function openSrcPanelFor(mi: number, focus: { tab: SrcTab; key: string } | null = null) {
  const s = activeSession.value
  const m = s?.messages[mi]
  if (!s || !m?.citations) return
  srcCits.value = m.citations
  srcPanelCtx = { sid: s.id, mid: mi, tab: focus?.tab ?? 'ent', key: focus?.key ?? '' }
  srcPanelOpen.value = true
  void srcPanelEl.value?.reveal(focus?.tab ?? 'ent', focus?.key ?? '')
}

function closeSrcPanel() {
  srcPanelOpen.value = false
  srcCits.value = null
  srcPanelCtx = null
  activateAnchor(null)
}

/** 委托回调：从锚点元素反查所属消息与面板条目信息（轻提示 + 导航共用） */
function anchorInfo(a: HTMLElement): AnchorInfo | null {
  const mi = Number(a.closest('.msg')?.getAttribute('data-mi') ?? NaN)
  const m = activeSession.value?.messages[mi]
  if (!m || m.role !== 'assistant' || !m.citations) return null
  const tab: 'ent' | 'rel' = a.dataset.tab === 'rel' ? 'rel' : 'ent'
  const key = a.dataset.key ?? ''
  if (tab === 'ent') {
    const ent = m.citations.entities.find((x) => x.entity_name === key)
    if (!ent) return null
    return { tab, key, title: ent.entity_name, sub: `${typeLabel(ent.entity_type)} · 点击查看依据` }
  }
  const rel = m.citations.relationships.find((x) => relKey(x) === key)
  if (!rel) return null
  return { tab, key, title: `${rel.src} → ${rel.tgt}`, sub: `关系 · ${rel.keywords || '未知'}` }
}

function onAnchorClick(a: HTMLElement, info: AnchorInfo) {
  const mi = Number(a.closest('.msg')?.getAttribute('data-mi') ?? NaN)
  if (Number.isNaN(mi)) return
  activateAnchor(a) // 点中的锚点转「当前查看中」实线下划线（activateAnchor 会先清旧 .on）
  openSrcPanelFor(mi, { tab: info.tab, key: info.key })
}

/** 来源 chip 点击：无焦点打开面板（清掉可能残留的「当前查看中」锚点） */
function openSrcPanelByChip(mi: number) {
  activateAnchor(null)
  openSrcPanelFor(mi)
}

/** 面板「在图谱中查看」：先存面板状态快照（往返还原用），再带 focus 跳图谱 */
function onPanelJump(p: { tab: 'ent' | 'rel'; name: string; key: string }) {
  if (!srcPanelCtx) return
  sessionStorage.setItem(
    SRC_PANEL_STORE,
    JSON.stringify({ ...srcPanelCtx, tab: p.tab, key: p.key } satisfies StoredPanel),
  )
  router.push({ name: 'graph', params: { kbId }, query: { focus: p.name, from: 'chat' } })
}

/**
 * 从图谱「返回问答」胶囊还原面板：读 sessionStorage 快照 → 切回原会话（连带
 * 加载历史与挂锚点）→ 重开面板并定位条目、锚点恢复高亮；随后清掉 query 与快照。
 */
async function tryRestorePanel() {
  if (route.query.restore !== '1') return
  router.replace({ name: 'chat', params: { kbId } }) // 先清 restore 参数（刷新/分享不再误触发）
  const raw = sessionStorage.getItem(SRC_PANEL_STORE)
  sessionStorage.removeItem(SRC_PANEL_STORE) // 快照一次性消费
  if (!raw) return
  let saved: StoredPanel
  try {
    saved = JSON.parse(raw) as StoredPanel
  } catch {
    return
  }
  const s = sessions.value.find((x) => x.id === saved.sid)
  if (!s) return // 原会话已删除等场景：静默放弃
  restoringPanel = true
  try {
    await switchSession(s)
    const m = s.messages[saved.mid]
    if (!m || m.role !== 'assistant' || !m.citations) return
    srcCits.value = m.citations
    srcPanelCtx = { sid: saved.sid, mid: saved.mid, tab: saved.tab, key: saved.key }
    srcPanelOpen.value = true
    await nextTick() // 等面板与锚点 DOM 就绪
    activateAnchor(findAnchor(msgsBox.value ?? document.documentElement, saved.key))
    void srcPanelEl.value?.reveal(saved.tab, saved.key)
  } finally {
    restoringPanel = false
  }
}

// 切换会话即离开当前浏览上下文：关闭面板（还原流程除外）
watch(activeKey, () => {
  if (!restoringPanel && srcPanelOpen.value) closeSrcPanel()
})

// ---------- 片段收藏（MVP2）：弹窗式收藏，内容由服务端按引用回读 ----------
const collectOpen = ref(false)
const collectTurns = ref<CollectTurn[]>([])
const collectSessionId = ref('')

/**
 * 打开收藏弹窗。轮次数据以服务端回读为准（GET sessions/{id}/messages）：
 * 前端本地消息没有 created_at，而摘录引用必须按服务端时间定位；
 * 重拉一次天然覆盖流式新消息与历史消息。生成中的轮次不进弹窗。
 */
async function openCollect() {
  const s = activeSession.value
  if (!s || s.messages.length === 0) {
    toast('当前会话没有内容可收藏', 'warn')
    return
  }
  if (streaming.value) {
    toast('生成进行中，请稍后再收藏', 'warn')
    return
  }
  if (!s.id) {
    toast('该会话还没有服务端记录，请先完成一次提问', 'warn')
    return
  }
  try {
    const msgs: ChatHistoryMessage[] = await sessionsApi.messages(kbId, s.id)
    const turns: CollectTurn[] = []
    for (let i = 0; i < msgs.length; i++) {
      if (msgs[i].role !== 'user') continue
      const ai =
        msgs[i + 1] && msgs[i + 1].role === 'assistant' ? msgs[i + 1] : null
      turns.push({ turn: turns.length, user: msgs[i], ai })
      if (ai) i++
    }
    collectTurns.value = turns
    collectSessionId.value = s.id
    collectOpen.value = true
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
}

/** 勾选轮次 → 消息引用（seq 为选中消息的全局顺序，仅排序展示用） */
function buildRefs(selectedTurns: number[]): ExcerptMessageRef[] {
  const refs: ExcerptMessageRef[] = []
  let seqN = 0
  for (const t of selectedTurns) {
    const turn = collectTurns.value[t]
    if (!turn) continue
    for (const m of [turn.user, turn.ai]) {
      if (!m) continue
      refs.push({
        session_id: collectSessionId.value,
        msg_created_at: m.created_at,
        seq: seqN++,
      })
    }
  }
  return refs
}

/** 完成收藏：直接落库（默认标题，无预览步骤）→ toast + 切到收藏夹 */
async function doCollect(selectedTurns: number[]) {
  try {
    await excerptApi.create(kbId, { messages: buildRefs(selectedTurns) })
    toast('已存入收藏夹，可在列表中重命名或删除')
    collectOpen.value = false
    // 收藏夹已页面化（MVP2R v2）：保存后跳转收藏页（左列表 + 右详情 + 分享入口）
    router.push({ name: 'vault', params: { kbId } })
  } catch (err) {
    // 上限/越界等后端拦截（400/422）在此展示错误提示
    toast(friendlyMessage(err), 'err')
  }
}

// ---------- 输入区：多行 textarea 自动增高（上限 160px） ----------
const inputEl = ref<HTMLTextAreaElement | null>(null)

function autoSize() {
  const el = inputEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 160)}px`
}

watch(input, () => autoSize())

/** 上滚暂停后的一键回底 */
function jumpBottom() {
  autoScroll.value = true
  scrollBottom(true)
}

onMounted(async () => {
  await ensureKb()
  await loadSessions()
  if (msgsBox.value) unbindAnchors = bindAnchorInteractions(msgsBox.value, anchorInfo, onAnchorClick)
  await tryRestorePanel() // 图谱「返回问答」胶囊的溯源还原（无 restore query 时直接跳过）
  scrollBottom(true)
  await nextTick()
  inputEl.value?.focus() // 进页自动聚焦输入框
})
onBeforeUnmount(() => {
  abortCtrl.value?.abort()
  unbindAnchors?.()
})
</script>

<template>
  <div class="chat-layout">
    <!-- 会话历史 / 收藏夹 -->
    <aside class="session-col">
      <div class="col-head">会话历史</div>
      <div class="session-filter" role="tablist">
        <button
          type="button"
          class="on"
          role="tab"
          aria-selected="true"
        >
          会话
        </button>
        <button
          type="button"
          role="tab"
          aria-label="打开收藏夹页面"
          @click="router.push({ name: 'vault', params: { kbId } })"
        >
          收藏夹 ↗
        </button>
      </div>
      <div class="session-list">
          <div
            v-for="s in sessions"
            :key="s.key"
            class="session-item"
            role="button"
            tabindex="0"
            :class="{ active: s.key === activeKey }"
            :aria-label="`切换到会话：${s.title}`"
            @click="switchSession(s)"
            @keydown.enter.prevent="switchSession(s)"
          >
            <template v-if="s.key === renamingKey">
              <input
                v-model="renameText"
                class="sess-rename"
                maxlength="50"
                aria-label="会话重命名"
                @keydown="onRenameKeydown"
                @blur="commitRename"
                @click.stop
              />
            </template>
            <template v-else>
              <span class="sess-title">{{ s.title }}</span>
              <!-- 行内操作（MVP3）：仅对已有服务端记录的会话显示 -->
              <span v-if="s.id" class="sess-acts">
                <button class="sess-act" title="重命名会话" aria-label="重命名会话" @click.stop="startRename(s)">
                  <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z" /></svg>
                </button>
                <button class="sess-act danger" title="删除会话" aria-label="删除会话" @click.stop="askDelete(s)">
                  <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 6 6 18M6 6l12 12" /></svg>
                </button>
              </span>
            </template>
          </div>
          <div v-if="sessions.length === 0" class="session-empty">还没有会话记录</div>
        </div>
        <div class="col-foot">
          <button class="btn btn-plain" style="width: 100%; justify-content: center" aria-label="新建会话" @click="newSession">
            <svg aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14" /></svg>
            新会话
          </button>
        </div>
    </aside>

    <!-- 聊天主区（panel-open：来源面板打开时消息区/输入区右侧避让） -->
    <div class="chat-main" :class="{ 'panel-open': srcPanelOpen }">
      <div class="chat-head">
        <span class="t">{{ kbName || '…' }}</span>
        <!-- MVP2：当前组合摘要 chip 常驻顶栏（绿色），无需打开抽屉即可确认 -->
        <span class="cfg-chip" :title="cfgChip">{{ cfgChip }}</span>
        <span class="head-spacer"></span>
        <!-- MVP2：chat-head 常驻按钮（方案 B 视觉动线必经处，永不消失） -->
        <button class="btn btn-sm btn-plain" aria-label="打开回答设置抽屉" @click="cfgDrawerOpen = true">
          <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></svg>
          回答设置
        </button>
        <button class="btn btn-sm btn-plain" aria-label="收藏当前会话轮次" @click="openCollect">收藏</button>
        <button class="btn btn-sm btn-plain" aria-label="返回知识库列表" @click="router.push('/')">切换知识库</button>
      </div>

      <div class="chat-msgs-wrap">
        <div ref="msgsBox" class="chat-msgs" @scroll="onMsgsScroll">
          <template v-if="activeSession">
            <!-- 空会话 -->
            <div v-if="activeSession.messages.length === 0" class="chat-empty">
              <div class="big">有什么想了解的？</div>
              <div>我会根据知识库的内容回答你的问题，先输入一个问题试试吧。</div>
            </div>

            <div v-for="(m, i) in activeSession.messages" :key="i" class="msg" :class="m.role === 'user' ? 'user' : 'ai'" :data-mi="i">
              <div class="who">{{ m.role === 'user' ? '我' : 'AI' }}</div>
              <div class="msg-body">
                <div v-if="m.role === 'user'" class="bubble">{{ m.content }}</div>
                <div v-else-if="m.waiting" class="bubble">
                  <span class="typing-dots"><i></i><i></i><i></i></span>
                  <span class="wait-hint">正在检索知识库并生成回答…</span>
                </div>
                <div v-else class="bubble md-body" :class="{ streaming: m.streaming }" v-html="renderMd(bodyOf(m.content))"></div>
                <!-- MVP3 v4 收纳式：来源收纳为回答末尾单枚 chip（全部来源唯一入口；
                     直答/缓存命中无 citations，chip 与锚点都不出现） -->
                <button
                  v-if="m.role === 'assistant' && !m.streaming && m.citations"
                  type="button"
                  class="src-chip"
                  title="查看本次回答的全部依据（文档 / 实体 / 关系）"
                  @click="openSrcPanelByChip(i)"
                >
                  📎 依据来源 <b>{{ srcN(m).doc }}</b> 文档<span class="sc-sep">·</span><b>{{ srcN(m).ent }}</b> 实体<span class="sc-sep">·</span><b>{{ srcN(m).rel }}</b> 关系
                </button>
                <div v-if="m.role === 'assistant' && !m.streaming && m.content" class="msg-actions">
                  <button class="icon-action" title="复制回答" aria-label="复制回答" @click="copyMsg(m)">
                    <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></svg>
                  </button>
                </div>
              </div>
            </div>

            <!-- 流中错误（居中错误卡 + 重试） -->
            <div v-if="activeSession.errored" class="msg-quota">
              {{ activeSession.errored }}
              <div class="quota-actions">
                <button class="btn btn-sm btn-plain" :disabled="streaming" aria-label="重试上一条提问" @click="retry">重试</button>
              </div>
            </div>
          </template>

          <!-- 无会话 -->
          <div v-else class="chat-empty">
            <div class="big">智能问答</div>
            <div>点击左侧「新会话」开始提问；历史会话会自动保留，随时可以点开继续聊。</div>
          </div>
        </div>

        <!-- 上滚暂停后的一键回底 -->
        <button v-if="!autoScroll" class="to-bottom" aria-label="滚动到底部" @click="jumpBottom">
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 4v16m0 0l-6-6m6 6l6-6" /></svg>
        </button>
      </div>

      <div class="chat-input-zone">
        <div class="quota-line">
          <span v-if="input.length > 0" :class="{ 'count-near': input.length > 1800 }">{{ input.length }} / 2000</span>
          <span v-else></span>
          <span>答案由 AI 生成，请以文档引用为准</span>
        </div>
        <div class="input-row">
          <textarea
            ref="inputEl"
            v-model="input"
            class="input"
            rows="1"
            :maxlength="2000"
            aria-label="问题输入框，Enter 发送，Shift+Enter 换行"
            placeholder="向知识库提问…Enter 发送 · Shift+Enter 换行"
            @keydown.enter="onEnter"
          ></textarea>
          <button v-if="streaming" class="btn btn-plain" aria-label="停止生成" @click="stop">停止</button>
          <button v-else class="btn btn-primary" :disabled="!input.trim()" aria-label="发送消息" @click="send">发送</button>
        </div>
      </div>

      <!-- MVP3 v4：右侧来源面板（340px 滑入；关闭方式 ×/Esc/切会话，由 open 驱动） -->
      <SrcPanel ref="srcPanelEl" :open="srcPanelOpen" :citations="srcCits" @close="closeSrcPanel" @jump="onPanelJump" />
    </div>

    <!-- MVP2：收藏弹窗（默认全选 + 全选/反选/单选/完成） -->
    <CollectDialog
      v-model:open="collectOpen"
      :turns="collectTurns"
      @confirm="doCollect"
      @close="collectOpen = false"
    />

    <!-- MVP2：回答设置抽屉（方案 B）+ 组合摘要即时生效 -->
    <ConfigDrawer v-model:open="cfgDrawerOpen" v-model:cfg="queryCfg" />

    <!-- MVP3：删除会话确认 -->
    <AppDialog :open="delOpen" title="删除会话" @close="delOpen = false">
      <p>
        确定删除会话「<b>{{ delTarget?.title }}</b>」吗？<br />
        <span class="del-note">全部对话记录将一并清除，不可恢复。已保存的摘录不受影响。</span>
      </p>
      <template #foot>
        <button class="btn btn-plain" @click="delOpen = false">取消</button>
        <button class="btn btn-danger" @click="doDeleteSession">确认删除</button>
      </template>
    </AppDialog>
  </div>
</template>

<style scoped src="./chat.css"></style>
