<script setup lang="ts">
/**
 * 收藏夹页面（MVP2R v2 定稿：路由级 master-detail + 分享入口占位）。
 * - 左列表（hover 行内 ✎ 重命名 / ✕ 删除，active 高亮）+ 右详情
 * - 详情 = 对话流重排：轮次分界线（时间来自 source_msg_refs）+ 我右 / AI 左气泡；
 *   快照 Markdown 由服务端固定格式（## 用户 / ## 助手）生成，反解可靠，
 *   格式不符时自动降级为纯文档渲染（双保险）
 * - 分享：本期仅 UI 占位（公开链接/有效期/权限属 Backlog，需匿名访问 + ACL 设计）
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { excerptApi, type ExcerptDetail, type ExcerptItem } from '../api/excerpt'
import { kbApi, type KB } from '../api/kb'
import { renderMd } from '../utils/markdown'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

const route = useRoute()
const router = useRouter()
const kbId = String(route.params.kbId)

const kbName = ref('')
const items = ref<ExcerptItem[]>([])
const loading = ref(false)
const selectedId = ref<string | null>(null)
const detail = ref<ExcerptDetail | null>(null)
const detailLoading = ref(false)

onMounted(async () => {
  try {
    const kbs: KB[] = await kbApi.list()
    kbName.value = kbs.find(k => k.id === kbId)?.name ?? ''
  } catch { /* 面包屑名称缺失不影响主功能 */ }
  await reload()
})

async function reload(keepSelection = true) {
  loading.value = true
  try {
    const resp = await excerptApi.list(kbId)
    items.value = resp.items
    if (!keepSelection || !items.value.some(x => x.id === selectedId.value)) {
      selectedId.value = items.value[0]?.id ?? null
      detail.value = null
    }
    if (selectedId.value) void loadDetail(selectedId.value)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    loading.value = false
  }
}

async function loadDetail(id: string) {
  detailLoading.value = true
  try {
    detail.value = await excerptApi.detail(kbId, id)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    detailLoading.value = false
  }
}

function select(x: ExcerptItem) {
  if (x.id === selectedId.value) return
  selectedId.value = x.id
  detail.value = null
  void loadDetail(x.id)
}

// ---------- 行内重命名 ----------
const renamingId = ref<string | null>(null)
const renameText = ref('')

function startRename(item: ExcerptItem) {
  renamingId.value = item.id
  renameText.value = item.title
  requestAnimationFrame(() => {
    ;(document.querySelector('.v-rename') as HTMLInputElement | null)?.focus()
    ;(document.querySelector('.v-rename') as HTMLInputElement | null)?.select()
  })
}

function cancelRename() {
  renamingId.value = null
}

async function commitRename() {
  const id = renamingId.value
  if (!id) return
  const title = renameText.value.trim()
  if (!title) {
    toast('名称不能为空', 'warn')
    return
  }
  try {
    const updated = await excerptApi.rename(kbId, id, title)
    const i = items.value.findIndex(x => x.id === id)
    if (i >= 0) items.value[i] = { ...items.value[i], ...updated }
    if (detail.value?.id === id) detail.value = { ...detail.value, title: updated.title }
    toast('已重命名')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
  renamingId.value = null
}

function onRenameKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter') {
    e.preventDefault()
    void commitRename()
  } else if (e.key === 'Escape') {
    cancelRename()
  }
}

// ---------- 删除确认 ----------
const deleting = ref<ExcerptItem | null>(null)
const deletingBusy = ref(false)

function askDelete(item: ExcerptItem) {
  deleting.value = item
}

async function confirmDelete() {
  const item = deleting.value
  if (!item || deletingBusy.value) return
  deletingBusy.value = true
  try {
    await excerptApi.remove(kbId, item.id)
    toast('收藏已删除')
    deleting.value = null
    if (selectedId.value === item.id) {
      selectedId.value = null
      detail.value = null
    }
    await reload(false)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    deletingBusy.value = false
  }
}

// ---------- 分享（本期 UI 占位，后端能力规划中 → Backlog） ----------
const shareOpen = ref(false)

// ---------- 详情对话流渲染 ----------
interface TurnMsg { role: 'user' | 'assistant'; text: string; time: string | null }
interface Turn { n: number; user: TurnMsg | null; ai: TurnMsg | null; time: string | null }

/** 快照 Markdown（## 用户 / ## 助手 固定格式，服务端生成）反解为对话流；
 *  时间戳来自 source_msg_refs（按创建顺序 = seq）；格式不符返回 null → 降级纯文档渲染。
 *  ⚠ 分割必须锚定字面标题：AI 回答内容里自带的 "## xxx" 标题若被当作分节符，
 *  整段会误判降级（真实对话高频出现，曾导致分界线"消失"） */
function parseTurns(d: ExcerptDetail): Turn[] | null {
  const parts = d.content.split(/^##\s*(用户|助手)\s*$/m)
  if (parts.length < 3 || parts.length % 2 !== 1) return null
  const msgs: Array<{ role: string; text: string }> = []
  for (let i = 1; i < parts.length; i += 2) {
    msgs.push({ role: parts[i], text: (parts[i + 1] || '').trim() })
  }
  // 引用时间戳按创建顺序（msg_created_at 升序）对位
  const refs = [...(d.source_msg_refs || [])].sort((a, b) => a.seq - b.seq)
  const turns: Turn[] = []
  let n = 0
  for (let i = 0; i < msgs.length; i++) {
    if (msgs[i].role !== '用户') return null // 顺序异常 → 降级
    const user: TurnMsg = {
      role: 'user', text: msgs[i].text,
      time: refs[i]?.msg_created_at ?? null,
    }
    const aiMsg = msgs[i + 1]
    let ai: TurnMsg | null = null
    if (aiMsg && aiMsg.role === '助手') {
      ai = { role: 'assistant', text: aiMsg.text, time: refs[i + 1]?.msg_created_at ?? null }
      i++
    }
    turns.push({ n: ++n, user, ai, time: user.time })
  }
  return turns
}

function fmtTime(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  const p = (v: number) => String(v).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const turns = computed<Turn[] | null>(() =>
  detail.value ? parseTurns(detail.value) : null,
)
const turnsCount = computed(() =>
  turns.value ? turns.value.length : (detail.value?.source_msg_refs.length ?? 0),
)

function goBackChat() {
  router.push({ name: 'chat', params: { kbId } })
}
</script>

<template>
  <div class="vault-page">
    <div class="crumb-bar">
      <button type="button" class="back" @click="goBackChat">‹ 返回问答</button>
      <span class="sep">/</span>
      <span>{{ kbName || '知识库' }}</span>
      <span class="sep">/</span>
      <span class="cur">收藏夹</span>
    </div>

    <div class="vault-grid">
      <!-- 左列表 -->
      <aside class="vault-list">
        <div class="vl-head">
          <div class="vl-t">收藏夹</div>
          <div class="vl-n">共 {{ items.length }} 条 · 仅本人可见</div>
        </div>
        <div class="vl-items">
          <div v-if="loading" class="vl-empty">加载中…</div>
          <div v-else-if="items.length === 0" class="vl-empty">
            还没有收藏<br />在问答页点右上角「收藏」勾选轮次后保存
          </div>
          <template v-else>
            <template v-for="x in items" :key="x.id">
              <div v-if="x.id === renamingId" class="v-item renaming" @click.stop>
                <input
                  v-model="renameText"
                  class="v-rename"
                  maxlength="120"
                  @keydown="onRenameKeydown"
                  @blur="commitRename"
                />
              </div>
              <div
                v-else
                class="v-item"
                :class="{ active: x.id === selectedId }"
                role="button"
                tabindex="0"
                @click="select(x)"
                @keydown.enter.prevent="select(x)"
              >
                <div class="vt">{{ x.title }}</div>
                <div class="vm">
                  <span>{{ x.content_chars }} 字</span>
                  <span>{{ fmtTime(x.updated_at) }}</span>
                </div>
                <span class="v-acts">
                  <span class="si-btn" title="重命名" role="button" aria-label="重命名收藏" @click.stop="startRename(x)">✎</span>
                  <span class="si-btn danger" title="删除" role="button" aria-label="删除收藏" @click.stop="askDelete(x)">✕</span>
                </span>
              </div>
            </template>
          </template>
        </div>
      </aside>

      <!-- 右详情 -->
      <section class="vault-detail">
        <template v-if="detail">
          <div class="vd-head">
            <div class="ht">
              <div class="t">{{ detail.title }}</div>
              <div class="meta">
                <span v-if="detail.source_session_title">🗂 来自会话「{{ detail.source_session_title }}」</span>
                <span v-else-if="detail.source_session_id">🗂 来源会话已删除</span>
                <span>🧩 {{ turnsCount }} 轮</span>
                <span>🕒 收藏于 {{ fmtTime(detail.created_at) }}</span>
              </div>
            </div>
            <div class="vd-actions">
              <button type="button" class="btn btn-sm btn-plain vault-share-btn" @click.stop="shareOpen = !shareOpen">🔗 分享</button>
              <div v-if="shareOpen" class="share-pop" @click.stop>
                <div class="sp-t">分享收藏<button type="button" class="sp-x" aria-label="关闭分享面板" @click="shareOpen = false">×</button></div>
                <div class="sp-opt"><span class="sw"></span>生成只读分享链接</div>
                <div class="sp-opt"><span class="sw"></span>允许查看来源会话</div>
                <div class="sp-opt"><span class="sw"></span>有效期 7 天</div>
                <div class="sp-disabled">🚧 分享能力规划中：需要公开访问链接、有效期与访问权限控制（涉及匿名访问与 ACL 后端设计）。本期仅保留入口，不做实现。</div>
              </div>
            </div>
          </div>
          <div class="vd-body">
            <div v-if="detailLoading && !detail.content" class="vl-empty">加载中…</div>
            <!-- 纪要式单列（UX v3 定稿）：轮间轻分界线 + 全宽排版，无气泡 -->
            <div v-else-if="turns" class="turns">
              <div v-for="(t, i) in turns" :key="t.n" class="turn" :class="{ sep: i > 0 }">
                <div class="turn-head">第 {{ t.n }} 轮<template v-if="t.time"> · {{ fmtTime(t.time) }}</template></div>
                <div v-if="t.user" class="q-block">
                  <span class="q-role">我</span>
                  <p class="q-text">{{ t.user.text }}</p>
                </div>
                <div v-if="t.ai" class="a-body">
                  <div v-html="renderMd(t.ai.text)"></div>
                </div>
              </div>
            </div>
            <!-- 降级：快照格式非预期 → 纯文档渲染 -->
            <div v-else class="md-body doc-fallback" v-html="renderMd(detail.content)"></div>
          </div>
          <div class="vd-foot">
            <span class="hint">内容为收藏时的快照（只读）；删除原会话不影响本收藏。仅名称可在列表中修改。</span>
          </div>
        </template>
        <div v-else class="vd-empty">在左侧选择收藏查看详情</div>
      </section>
    </div>

    <!-- 删除确认 -->
    <Teleport to="body">
      <div class="dialog-mask" :class="{ open: !!deleting }" @click.self="deleting = null">
        <div class="dialog">
          <div class="dialog-head">删除确认</div>
          <div class="dialog-body">确定删除收藏「{{ deleting?.title }}」吗？此操作不可恢复。</div>
          <div class="dialog-foot">
            <button class="btn btn-plain" @click="deleting = null">取消</button>
            <button class="btn btn-danger" :disabled="deletingBusy" @click="confirmDelete">删除</button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.vault-page {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 14px 18px 18px;
  overflow: auto;
}
.crumb-bar {
  padding: 4px 4px 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--muted);
}
.crumb-bar .back {
  border: none;
  background: none;
  color: var(--brand-deep);
  font-weight: 600;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}
.crumb-bar .back:hover {
  background: var(--brand-soft);
}
.crumb-bar .sep {
  opacity: 0.5;
}
.vault-grid {
  flex: 1;
  display: grid;
  grid-template-columns: 280px 1fr;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: 14px;
  overflow: hidden;
  background: var(--surface);
  box-shadow: var(--shadow);
}
@media (max-width: 860px) {
  .vault-grid {
    grid-template-columns: 1fr;
  }
  .vault-list {
    border-right: none;
    border-bottom: 1px solid var(--border);
  }
}

/* 左列表 */
.vault-list {
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  background: var(--paper);
  min-height: 0;
}
.vl-head {
  padding: 14px 16px 10px;
  border-bottom: 1px solid var(--border);
}
.vl-head .vl-t {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 15px;
  color: var(--ink);
}
.vl-head .vl-n {
  font-size: 11.5px;
  color: var(--muted);
  margin-top: 3px;
}
.vl-items {
  flex: 1;
  overflow: auto;
  padding: 8px;
}
.v-item {
  padding: 10px 12px;
  border-radius: 10px;
  cursor: pointer;
  position: relative;
  border: 1px solid transparent;
  margin-bottom: 4px;
  transition: all 0.15s;
}
.v-item:hover {
  background: var(--brand-soft);
}
.v-item.active {
  background: var(--surface);
  border-color: var(--brand-line);
  box-shadow: 0 2px 8px rgba(14, 107, 67, 0.1);
}
.v-item.renaming {
  padding: 6px;
}
.v-item .vt {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding-right: 44px;
}
.v-item .vm {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
  display: flex;
  gap: 8px;
}
.v-rename {
  width: 100%;
  font-size: 13px;
}
.v-acts {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  display: inline-flex;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.15s;
}
.v-item:hover .v-acts,
.v-item:focus-within .v-acts {
  opacity: 1;
}
@media (hover: none) {
  .v-acts {
    opacity: 1;
  }
}
.si-btn {
  width: 24px;
  height: 24px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s;
}
.si-btn:hover {
  color: var(--brand-deep);
  border-color: var(--brand);
  background: var(--brand-soft);
}
.si-btn.danger:hover {
  color: var(--danger);
  border-color: var(--danger);
  background: var(--danger-soft);
}
.vl-empty {
  font-size: 12px;
  color: var(--muted);
  text-align: center;
  padding: 40px 16px;
  line-height: 1.8;
}

/* 右详情 */
.vault-detail {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
.vd-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12.5px;
  color: var(--muted);
}
.vd-head {
  padding: 16px 20px 12px;
  border-bottom: 1px solid var(--border);
  background: linear-gradient(180deg, rgba(14, 107, 67, 0.06), transparent);
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.vd-head .ht {
  flex: 1;
  min-width: 0;
}
.vd-head .t {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 17px;
  color: var(--ink);
}
.vd-head .meta {
  font-size: 11.5px;
  color: var(--muted);
  margin-top: 6px;
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
}
.vd-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  position: relative;
}
.vault-share-btn {
  border: 1px solid var(--brand-line);
  background: var(--brand-soft);
  color: var(--brand-deep);
  font-weight: 600;
}
.vault-share-btn:hover {
  background: var(--brand);
  color: #fff;
}
.share-pop {
  position: absolute;
  top: 40px;
  right: 0;
  width: 264px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  box-shadow: 0 14px 40px rgba(12, 27, 19, 0.25);
  padding: 14px;
  z-index: 50;
}
.share-pop .sp-t {
  font-weight: 700;
  font-size: 13px;
  color: var(--ink);
  margin-bottom: 6px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.share-pop .sp-x {
  border: none;
  background: none;
  color: var(--muted);
  cursor: pointer;
  font-size: 15px;
}
.share-pop .sp-opt {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--muted);
  margin-top: 8px;
  opacity: 0.55;
}
.share-pop .sp-opt .sw {
  width: 30px;
  height: 16px;
  border-radius: 999px;
  background: var(--border);
  position: relative;
  flex-shrink: 0;
}
.share-pop .sp-opt .sw::after {
  content: '';
  position: absolute;
  left: 2px;
  top: 2px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #fff;
}
.share-pop .sp-disabled {
  margin-top: 10px;
  background: var(--warn-soft);
  border: 1px solid rgba(169, 119, 28, 0.3);
  color: var(--warn);
  font-size: 11.5px;
  border-radius: 8px;
  padding: 8px 10px;
  line-height: 1.7;
}
.vd-body {
  flex: 1;
  overflow: auto;
  padding: 6px 22px 14px;
  min-height: 0;
}
.doc-fallback {
  padding: 10px 0;
}
/* 轮次结构（UX v3：纪要式单列 + 轻分界线，无气泡） */
.turns {
  padding: 6px 0 4px;
}
.turn {
  padding: 0 0 18px;
}
/* 轮间轻分界线：1px 细线 + 小字轮次标注，不抢内容的视觉重心 */
.turn.sep {
  border-top: 1px solid var(--border);
  padding-top: 18px;
}
.turn-head {
  font-size: 11.5px;
  color: var(--muted);
  margin-bottom: 10px;
  letter-spacing: 0.5px;
}
/* 用户问题：浅绿引用块（左竖条 + 浅底，全宽） */
.q-block {
  background: var(--brand-soft);
  border-left: 3px solid var(--brand);
  border-radius: 0 10px 10px 0;
  padding: 10px 14px;
  margin-bottom: 12px;
  display: flex;
  gap: 10px;
  align-items: flex-start;
}
.q-role {
  flex-shrink: 0;
  font-size: 10.5px;
  font-weight: 700;
  color: #fff;
  background: var(--brand);
  border: none;
  border-radius: 6px;
  padding: 2px 7px;
  margin-top: 2px;
}
.q-text {
  font-size: 13.5px;
  line-height: 1.8;
  color: var(--ink);
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
/* AI 回答：全宽文档排版（复用全局 md-body 视觉，无底色无边框） */
.a-body {
  font-size: 13.5px;
  line-height: 1.9;
  color: var(--ink);
}
.a-body :deep(p) {
  margin: 0 0 8px;
}
.a-body :deep(p:last-child) {
  margin-bottom: 0;
}
.a-body :deep(strong) {
  color: var(--brand-deep);
}
.a-body :deep(blockquote) {
  border-left: 3px solid var(--brand-line);
  padding: 1px 0 1px 10px;
  color: var(--muted);
  font-size: 12.5px;
  margin: 8px 0;
}
.a-body :deep(ul),
.a-body :deep(ol) {
  padding-left: 1.4em;
  margin: 6px 0;
}
.a-body :deep(code) {
  font-family: var(--font-mono);
  font-size: 12px;
  background: rgba(29, 42, 34, 0.08);
  padding: 1px 5px;
  border-radius: 4px;
  word-break: break-all;
}
.vd-foot {
  padding: 12px 20px;
  border-top: 1px solid var(--border);
  background: rgba(255, 253, 247, 0.85);
}
.vd-foot .hint {
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.6;
}
</style>
