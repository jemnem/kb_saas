<script setup lang="ts">
/**
 * 问答页：SSE 流式逐字渲染 + 多轮会话。
 *
 * - markdown 渲染：markdown-it（html 关闭）+ DOMPurify 双层防护，用户消息保持纯文本
 * - 会话持久化：列表/消息来自后端 conversation_message 表，刷新可恢复；新会话本地态，
 *   首条消息发出后由 meta 事件回填 session_id
 * - 交互细节：IME 组合回车不误发、流式期间可预输入、等待提示、复制、错误重试
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'
import { chatApi, sessionsApi } from '../api/chat'
import { kbApi } from '../api/kb'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

interface ChatMsg {
  role: 'user' | 'assistant'
  content: string
  streaming?: boolean // 流式进行中（渲染光标）
  waiting?: boolean   // 已发出、还没收到首个 token（typing dots）
  pending?: string    // 平滑渲染缓冲：已收到、还没上屏的字符
}

interface ChatSession {
  key: number // 本地会话标识
  id: string | null // 后端 session_id，meta 事件回填
  title: string
  messages: ChatMsg[]
  errored: string | null // 流中错误文案（居中错误卡展示）
  loaded: boolean // 历史消息是否已从后端拉取
}

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

/**
 * markdown 换行规范化（模型输出的常见形态兜底）：
 * 1. 段落升级——句末标点（。！？；）后的单换行升级为空行分段，让段落有
 *    间距不挤在一起；下一行是 markdown 块结构（标题/列表/引用/代码/表格）
 *    时不升级，避免破坏原有结构。
 * 2. 标题拆行——模型偶发把有序列表压进标题行（"### 收费规则 1. 距离条件…"），
 *    渲染时列表会被吞进 h3。在编号前补换行；正常输出不受影响。
 */
function normalizeMd(content: string): string {
  return content
    .replace(/([。！？；])\n(?!\s*(?:[#>*+`~|\-]|\d+[.)]))/g, '$1\n\n')
    .replace(/^(#{1,6}\s+[^\n]*?)\s+(\d+\.\s)/gm, '$1\n$2')
}

/** AI 回复渲染 markdown；html 关闭 + DOMPurify 兜底，用户消息不走此函数 */
function renderMd(content: string): string {
  return DOMPurify.sanitize(md.render(normalizeMd(content)))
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
/** 进页拉取持久化的会话列表（失败静默降级为空，不阻断提问） */
async function loadSessions() {
  try {
    const items = await sessionsApi.list(kbId)
    sessions.value = items.map((it) => ({
      key: ++seq,
      id: it.session_id,
      title: truncateTitle(it.title),
      messages: [],
      errored: null,
      loaded: false,
    }))
  } catch {
    sessions.value = []
  }
}

function newSession() {
  // 当前会话还是空的就不重复建，避免会话列表堆积空项
  if (activeSession.value && activeSession.value.messages.length === 0) return
  const s: ChatSession = {
    key: ++seq,
    id: null,
    title: '新会话',
    messages: [],
    errored: null,
    loaded: true,
  }
  sessions.value.push(s)
  activeKey.value = s.key
}

async function switchSession(s: ChatSession) {
  if (streaming.value && activeKey.value !== s.key) return // 流式中不切换，避免状态交错
  activeKey.value = s.key
  // 持久化会话首次点开时懒加载历史消息
  if (!s.loaded && s.id) {
    try {
      const msgs = await sessionsApi.messages(kbId, s.id)
      s.messages = msgs.map((m) => ({ role: m.role, content: m.content }))
    } catch {
      s.errored = '会话历史加载失败，请稍后重试'
    }
    s.loaded = true
    scrollBottom(true)
  }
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
}

function send() {
  const q = input.value.trim()
  if (!q || streaming.value) return

  let sess = activeSession.value
  if (!sess) {
    newSession()
    sess = activeSession.value!
  }
  if (sess.title === '新会话') sess.title = truncateTitle(q)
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
  scrollBottom(true)
  await nextTick()
  inputEl.value?.focus() // 进页自动聚焦输入框
})
onBeforeUnmount(() => abortCtrl.value?.abort())
</script>

<template>
  <div class="chat-layout">
    <!-- 会话历史 -->
    <aside class="session-col">
      <div class="col-head">会话历史</div>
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
          {{ s.title }}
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

    <!-- 聊天主区 -->
    <div class="chat-main">
      <div class="chat-head">
        <span class="t">{{ kbName || '…' }}</span>
        <!-- <span class="tag tag-info tag-mono">RAG · 流式</span> -->
        <span class="head-spacer"></span>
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

            <div v-for="(m, i) in activeSession.messages" :key="i" class="msg" :class="m.role === 'user' ? 'user' : 'ai'">
              <div class="who">{{ m.role === 'user' ? '我' : 'AI' }}</div>
              <div class="msg-body">
                <div v-if="m.role === 'user'" class="bubble">{{ m.content }}</div>
                <div v-else-if="m.waiting" class="bubble">
                  <span class="typing-dots"><i></i><i></i><i></i></span>
                  <span class="wait-hint">正在检索知识库并生成回答…</span>
                </div>
                <div v-else class="bubble md-body" :class="{ streaming: m.streaming }" v-html="renderMd(bodyOf(m.content))"></div>
                <!-- 引用来源：标签 + 来源卡，弱化为内容的补充信息 -->
                <div v-if="m.role === 'assistant' && refsOf(m.content).length" class="citations">
                  <span class="cites-label">
                    <svg aria-hidden="true" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" /><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" /></svg>
                    引用来源
                  </span>
                  <span v-for="(r, ri) in refsOf(m.content)" :key="ri" class="cite" :title="r">
                    <span class="cite-no">{{ ri + 1 }}</span>
                    <svg class="doc-ic" aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /></svg>
                    <span class="cite-name">{{ r }}</span>
                  </span>
                </div>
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
    </div>
  </div>
</template>

<style scoped src="./chat.css"></style>
