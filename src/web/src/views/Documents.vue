<script setup lang="ts">
/**
 * 文档管理页：上传（multipart，多选）/ 状态表格 / 2s 轮询 / 失败重试（先删后传）/ 删除。
 * 布局与视觉对照原型「文档管理」页；表格列按后端实际契约裁剪（无文件大小与进度百分比）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { documentsApi, type DocListItem, type DocStatusOut, type PipelineOut } from '../api/documents'
import { kbApi } from '../api/kb'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'
import AppDialog from '../components/AppDialog.vue'

const MAX_FILE_SIZE = 10 * 1024 * 1024 // 与后端内存上限一致
const POLL_INTERVAL = 2000

const route = useRoute()
const ui = useUiStore()
const kbId = String(route.params.kbId)

const kbName = ref('')
const docs = ref<DocListItem[]>([])
const loading = ref(true)
const error = ref<string | null>(null)
const uploading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

// failed 文档的错误详情（status 接口才有 error_msg，取过一次就缓存）
const errorDetails = ref<Record<string, string>>({})

// 删除确认
const deleteOpen = ref(false)
const deleting = ref(false)
const deleteTarget = ref<DocListItem | null>(null)

const hasActive = computed(() =>
  docs.value.some((d) => d.status === 'pending' || d.status === 'processing'),
)

function fileName(doc: DocListItem): string {
  return doc.file_path?.split('/').pop() || doc.id
}

function fmtTime(iso: string): string {
  const d = new Date(iso)
  // 分钟粒度：列宽内完整显示（秒数对文档列表无信息量）
  return isNaN(d.getTime())
    ? iso
    : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
}

// ---------- 知识库上下文（直接刷新 URL 进入时兜底） ----------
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
      ui.setKb(kb) // 顶栏面包屑与侧边栏导航依赖它
    } else {
      kbName.value = '未知知识库'
    }
  } catch {
    kbName.value = '知识库'
  }
}

// ---------- 列表加载与轮询 ----------
let pollTimer: number | null = null

function stopPoll() {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function schedulePoll() {
  stopPoll()
  if (hasActive.value) {
    pollTimer = window.setTimeout(async () => {
      await refreshDocs(true)
      schedulePoll()
    }, POLL_INTERVAL)
  }
}

async function refreshDocs(silent = false) {
  if (!silent) {
    loading.value = true
    error.value = null
  }
  try {
    docs.value = await documentsApi.list(kbId)
    // failed 的文档补一次 error_msg（仅未取过的）
    for (const d of docs.value) {
      if (d.status === 'failed' && !(d.id in errorDetails.value)) {
        documentsApi
          .status(kbId, d.id)
          .then((s) => (errorDetails.value[d.id] = s.error_msg || '解析失败，原因未知'))
          .catch(() => (errorDetails.value[d.id] = '解析失败，原因未知'))
      }
    }
  } catch (err) {
    if (!silent) error.value = friendlyMessage(err)
    // 轮询中的静默刷新失败：保留旧列表，不惊扰用户
  } finally {
    if (!silent) loading.value = false
  }
}

onMounted(async () => {
  await ensureKb()
  await refreshDocs()
  schedulePoll()
})
onBeforeUnmount(stopPoll)

// ---------- 上传 ----------
async function onFilesPicked(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = '' // 允许连续选择同一文件
  if (files.length === 0) return

  uploading.value = true
  try {
    let okCount = 0
    let dupCount = 0
    for (const file of files) {
      if (file.size > MAX_FILE_SIZE) {
        toast(`「${file.name}」超过 10MB 上限，已跳过`, 'warn')
        continue
      }
      try {
        const out = await documentsApi.upload(kbId, file)
        if (out.duplicate) {
          dupCount++
          toast(`「${file.name}」同名文件已存在，未重复入库`, 'warn')
        } else {
          okCount++
        }
      } catch (err) {
        toast(`「${file.name}」上传失败：${friendlyMessage(err)}`, 'err')
      }
    }
    if (okCount > 0) toast(`已上传 ${okCount} 个文档，解析中…`)
    await refreshDocs()
    schedulePoll()
    if (dupCount > 0) await refreshDocs(true)
  } finally {
    uploading.value = false
  }
}

function pickFiles() {
  fileInput.value?.click()
}

// ---------- 重试（先删后传） ----------
async function retryDoc(doc: DocListItem) {
  try {
    await documentsApi.remove(kbId, doc.id)
    delete errorDetails.value[doc.id]
    toast(`已清除失败记录「${fileName(doc)}」，请重新选择文件上传`)
    await refreshDocs(true)
    pickFiles()
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  }
}

// ---------- 删除 ----------
function askDelete(doc: DocListItem) {
  deleteTarget.value = doc
  deleteOpen.value = true
}

async function submitDelete() {
  const doc = deleteTarget.value
  if (!doc) return
  deleting.value = true
  try {
    await documentsApi.remove(kbId, doc.id)
    docs.value = docs.value.filter((d) => d.id !== doc.id)
    delete errorDetails.value[doc.id]
    deleteOpen.value = false
    toast(`「${fileName(doc)}」已删除`)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    deleting.value = false
  }
}

// ---------- 编辑（显示名 + 描述，业务层元数据，不动引擎） ----------
const editOpen = ref(false)
const editSaving = ref(false)
const editTarget = ref<DocListItem | null>(null)
const editName = ref('')
const editDesc = ref('')

function openEdit(doc: DocListItem) {
  editTarget.value = doc
  editName.value = doc.display_name ?? ''
  editDesc.value = doc.description ?? ''
  editOpen.value = true
}

async function submitEdit() {
  const doc = editTarget.value
  if (!doc) return
  const name = editName.value.trim()
  const desc = editDesc.value.trim()
  if (name.length > 200) {
    toast('显示名称不能超过 200 字符', 'err')
    return
  }
  if (desc.length > 500) {
    toast('描述不能超过 500 字符', 'err')
    return
  }
  editSaving.value = true
  try {
    const out = await documentsApi.patchMeta(kbId, doc.id, {
      display_name: name === '' ? null : name,
      description: desc === '' ? null : desc,
    })
    // 列表项是同一对象引用，直接改即可（响应式）
    doc.display_name = out.display_name
    doc.description = out.description
    editOpen.value = false
    toast('文档信息已更新')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    editSaving.value = false
  }
}

// ---------- 详情弹窗（状态事实 + processing 时轮询引擎动态） ----------
const detailOpen = ref(false)
const detailDoc = ref<DocListItem | null>(null)
const detailData = ref<DocStatusOut | null>(null)
const detailPipeline = ref<PipelineOut | null>(null)
const detailLoading = ref(false)
const nowMs = ref(Date.now())
let detailTimer: number | null = null

const detailActive = computed(() => {
  const s = detailDoc.value?.status
  return s === 'pending' || s === 'processing'
})

/** 日志面板：正序全量展示（引擎侧有 5000 条上限裁剪兜底），最新一条加粗 */
const liveLogLines = computed<string[]>(() => {
  const p = detailPipeline.value
  if (!p) return []
  const lines = [...(p.history_messages ?? [])]
  if (p.latest_message && !lines.includes(p.latest_message)) lines.push(p.latest_message)
  return lines.length > 0 ? lines : ['引擎处理中…']
})

// 自动滚动：贴底（距底部 <30px）时跟随最新日志；用户上滚即暂停，滚回底部恢复
const logBox = ref<HTMLElement | null>(null)
const autoScroll = ref(true)

function onLogScroll() {
  const el = logBox.value
  if (!el) return
  autoScroll.value = el.scrollTop + el.clientHeight >= el.scrollHeight - 30
}

watch(liveLogLines, async () => {
  if (!autoScroll.value) return
  await nextTick()
  const el = logBox.value
  if (el) el.scrollTop = el.scrollHeight
})

async function openDetail(doc: DocListItem) {
  detailDoc.value = doc
  detailOpen.value = true
  await refreshDetail()
  scheduleDetailPoll()
}

function closeDetail() {
  detailOpen.value = false
  detailDoc.value = null
  detailData.value = null
  detailPipeline.value = null
  stopDetailPoll()
}

function stopDetailPoll() {
  if (detailTimer !== null) {
    clearTimeout(detailTimer)
    detailTimer = null
  }
}

async function refreshDetail() {
  const doc = detailDoc.value
  if (!doc) return
  detailLoading.value = true
  try {
    const [st, pipe] = await Promise.all([
      documentsApi.status(kbId, doc.id).catch(() => null),
      documentsApi.pipeline(kbId).catch(() => null),
    ])
    detailData.value = st
    detailPipeline.value = pipe
    nowMs.value = Date.now()
    // 状态推进了就同步回主列表，避免弹窗关闭后表格滞后一个轮询周期
    if (st && st.status !== doc.status) {
      doc.status = st.status
      doc.updated_at = st.updated_at
      const i = docs.value.findIndex((d) => d.id === doc.id)
      if (i >= 0) docs.value[i] = { ...docs.value[i], status: st.status, updated_at: st.updated_at }
      if (st.status === 'processed') toast(`「${fileName(doc)}」解析完成，已可提问`)
    }
  } finally {
    detailLoading.value = false
  }
}

function scheduleDetailPoll() {
  stopDetailPoll()
  if (detailOpen.value && detailActive.value) {
    detailTimer = window.setTimeout(async () => {
      await refreshDetail()
      scheduleDetailPoll()
    }, POLL_INTERVAL)
  }
}

function fmtDuration(fromIso: string, toMs: number): string {
  const start = new Date(fromIso).getTime()
  if (isNaN(start)) return '-'
  const s = Math.max(0, Math.floor((toMs - start) / 1000))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (h > 0) return `${h} 小时 ${m} 分`
  if (m > 0) return `${m} 分 ${sec} 秒`
  return `${sec} 秒`
}

// ---------- 状态展示 ----------
const STATUS_META: Record<string, { tag: string; text: string }> = {
  pending: { tag: 'tag-info', text: '排队中' },
  processing: { tag: 'tag-warn', text: '解析中' },
  processed: { tag: 'tag-success', text: '已就绪' },
  failed: { tag: 'tag-danger', text: '解析失败' },
}

function statusMeta(status: string) {
  return STATUS_META[status] ?? { tag: 'tag-info', text: status }
}

function progressText(doc: DocListItem): string {
  if (doc.status === 'processed') return 'done'
  if (doc.status === 'pending') return '等待解析引擎空闲…'
  if (doc.status === 'processing') return '解析中 · 切片入图'
  return errorDetails.value[doc.id] ?? '解析失败'
}
</script>

<template>
  <div class="page-head">
    <div>
      <h2>文档管理 · <span class="kb-title">{{ kbName || '…' }}</span></h2>
      <div class="desc">上传后由 LightRAG 引擎解析入图；同名文件无论状态如何都会判重</div>
    </div>
    <button class="btn btn-primary" :disabled="uploading" @click="pickFiles">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 16V4m0 0L7 9m5-5l5 5" /><path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" /></svg>
      {{ uploading ? '上传中…' : '上传文档' }}
    </button>
    <input ref="fileInput" type="file" multiple hidden @change="onFilesPicked" />
  </div>

  <div class="table-wrap">
    <!-- 骨架屏 -->
    <table v-if="loading">
      <thead>
        <tr><th style="width: 28%">显示名称</th><th style="width: 18%">描述</th><th style="width: 10%">状态</th><th style="width: 18%">解析进度</th><th style="width: 16%">上传时间</th><th style="width: 10%; text-align: right">操作</th></tr>
      </thead>
      <tbody>
        <tr v-for="i in 3" :key="i">
          <td><div class="sk sk-doc"></div></td>
          <td><div class="sk sk-line2"></div></td>
          <td><div class="sk sk-tag"></div></td>
          <td><div class="sk sk-line2"></div></td>
          <td><div class="sk sk-time"></div></td>
          <td><div class="sk sk-time" style="margin-left: auto"></div></td>
        </tr>
      </tbody>
    </table>

    <!-- 错误态 -->
    <div v-else-if="error" class="table-error show">
      <svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="#b23a2c" stroke-width="1.5"><circle cx="12" cy="12" r="9" /><path d="M12 8v5M12 16.5h.01" /></svg>
      <div class="t">文档列表加载失败</div>
      <div class="err-detail">{{ error }}</div>
      <br />
      <button class="btn btn-plain" @click="refreshDocs()">重试</button>
    </div>

    <!-- 空态 -->
    <div v-else-if="docs.length === 0" class="table-error show">
      <svg width="52" height="52" viewBox="0 0 24 24" fill="none" stroke="#b8c4ba" stroke-width="1.4"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /></svg>
      <div class="t">还没有文档</div>
      <div class="err-detail">上传第一份文档，LightRAG 会自动解析入图并支持问答</div>
      <br />
      <button class="btn btn-primary" @click="pickFiles">上传文档</button>
    </div>

    <!-- 列表 -->
    <table v-else>
      <thead>
        <tr><th style="width: 28%">显示名称</th><th style="width: 18%">描述</th><th style="width: 10%">状态</th><th style="width: 18%">解析进度</th><th style="width: 16%">上传时间</th><th style="width: 10%; text-align: right">操作</th></tr>
      </thead>
      <tbody>
        <tr v-for="doc in docs" :key="doc.id" class="doc-row" @click="openDetail(doc)">
          <td>
            <span class="doc-name">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /></svg>
              <span v-if="doc.display_name" class="dn-val">{{ doc.display_name }}</span>
              <span v-else class="dn-empty">—</span>
            </span>
            <!-- 文件名称为引擎锁定的只读信息，作显示名称的副行 -->
            <div class="doc-file-line">{{ fileName(doc) }}</div>
          </td>
          <td class="cell-desc">
            <span v-if="doc.description">{{ doc.description }}</span>
            <span v-else class="dn-empty">—</span>
          </td>
          <td><span class="tag" :class="statusMeta(doc.status).tag">{{ statusMeta(doc.status).text }}</span></td>
          <td>
            <template v-if="doc.status === 'processed'">
              <span class="prog-done">完成 ✓</span>
            </template>
            <template v-else-if="doc.status === 'processing'">
              <div class="progress-bar indeterminate"><i></i></div>
              <div class="prog-sub">解析中 · 切片入图</div>
            </template>
            <template v-else-if="doc.status === 'pending'">
              <span class="prog-wait">等待解析引擎空闲…</span>
            </template>
            <template v-else>
              <span class="prog-fail">{{ progressText(doc) }}</span>
            </template>
          </td>
          <td class="mono muted">{{ fmtTime(doc.created_at) }}</td>
          <td>
            <div class="row-actions">
              <template v-if="doc.status === 'failed'">
                <button class="link-btn" @click.stop="retryDoc(doc)">重试</button>
                <button class="link-btn danger" @click.stop="askDelete(doc)">删除</button>
              </template>
              <template v-else-if="doc.status === 'processed'">
                <button class="link-btn" @click.stop="openEdit(doc)">编辑</button>
                <button class="link-btn danger" @click.stop="askDelete(doc)">删除</button>
              </template>
              <template v-else>
                <button class="link-btn danger" @click.stop="askDelete(doc)">删除</button>
              </template>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <div class="upload-hint">提示：上传同名文件会被判重；单文件不超过 10MB；failed 状态的文档可通过「重试」先删后传。</div>

  <!-- 删除确认 -->
  <AppDialog :open="deleteOpen" title="删除文档" @close="deleteOpen = false">
    <p>
      确定删除「<b>{{ deleteTarget ? fileName(deleteTarget) : '' }}</b>」吗？<br />
      <span class="danger-note">该操作会同步清理 chunk / 向量 / 图谱引用，且不可恢复。</span>
    </p>
    <template #foot>
      <button class="btn btn-plain" :disabled="deleting" @click="deleteOpen = false">取消</button>
      <button class="btn btn-danger" :disabled="deleting" @click="submitDelete">
        {{ deleting ? '删除中…' : '确认删除' }}
      </button>
    </template>
  </AppDialog>

  <!-- 文档详情 -->
  <AppDialog :open="detailOpen" title="文档详情" @close="closeDetail">
    <div v-if="detailDoc">
      <div class="detail-name">
        <span class="doc-name">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /></svg>
          {{ detailDoc.display_name || fileName(detailDoc) }}
        </span>
        <span class="tag" :class="statusMeta(detailDoc.status).tag">{{ statusMeta(detailDoc.status).text }}</span>
      </div>
      <div class="detail-desc-line">
        <span v-if="detailDoc.display_name" class="doc-orig">文件名称：{{ fileName(detailDoc) }}</span>
        <span v-if="detailDoc.description" class="doc-desc">描述：{{ detailDoc.description }}</span>
      </div>
      <dl class="detail-grid">
        <dt>字符数</dt><dd>{{ detailData?.content_length != null ? detailData.content_length.toLocaleString() : '—' }}</dd>
        <dt>分块数</dt><dd>{{ detailData?.chunks_count ?? '—' }}</dd>
        <dt>创建时间</dt><dd class="mono">{{ fmtTime(detailDoc.created_at) }}</dd>
        <dt>最近更新</dt>
        <dd class="mono">
          {{ fmtTime(detailDoc.updated_at) }}
          <span v-if="detailActive" class="time-note">· 最后状态变更</span>
        </dd>
        <dt>已耗时</dt>
        <dd>
          {{
            fmtDuration(
              detailDoc.created_at,
              detailDoc.status === 'processed' || detailDoc.status === 'failed'
                ? new Date(detailDoc.updated_at).getTime()
                : nowMs,
            )
          }}{{ detailActive ? '（进行中）' : '' }}
        </dd>
      </dl>

      <!-- 处理中：引擎动态日志（正序全量，贴底自动滚动，上滚暂停） -->
      <div v-if="detailActive" class="detail-live">
        <div class="live-head"><i class="dot"></i>处理日志</div>
        <ul ref="logBox" class="live-log" @scroll="onLogScroll">
          <li v-for="(msg, i) in liveLogLines" :key="i" :class="{ newest: i === liveLogLines.length - 1 }">{{ msg }}</li>
        </ul>
        <div v-if="!autoScroll" class="live-paused">已暂停自动滚动 · 回到底部恢复</div>
        <div v-if="detailPipeline && detailPipeline.batchs > 0" class="live-sub">
          批次 {{ detailPipeline.cur_batch }}/{{ detailPipeline.batchs }} · 本批文档数 {{ detailPipeline.docs }}
        </div>
      </div>

      <!-- 失败：错误详情 -->
      <div v-else-if="detailDoc.status === 'failed'" class="detail-error">
        {{ detailData?.error_msg || '解析失败，原因未知' }}
      </div>
    </div>
    <template #foot>
      <button class="btn btn-plain" @click="closeDetail">关 闭</button>
    </template>
  </AppDialog>

  <!-- 编辑显示名/描述 -->
  <AppDialog :open="editOpen" title="编辑文档信息" @close="editOpen = false">
    <div v-if="editTarget" class="meta-form">
      <label class="mf-label">文件名称（不可修改）</label>
      <input class="mf-input" :value="fileName(editTarget)" disabled />
      <label class="mf-label" for="mf-name">显示名称</label>
      <input
        id="mf-name"
        v-model="editName"
        class="mf-input"
        maxlength="200"
        placeholder="留空 = 恢复显示原文件名"
      />
      <label class="mf-label" for="mf-desc">描述</label>
      <textarea
        id="mf-desc"
        v-model="editDesc"
        class="mf-input mf-textarea"
        rows="3"
        maxlength="500"
        placeholder="给这份文档加一句备注，方便日后识别（可选）"
      ></textarea>
      <div class="mf-hint">
        仅显示名称与描述可编辑；文件名称由引擎锁定（doc_id 基于文件名哈希，改名需删除重传），不影响检索与解析。
      </div>
    </div>
    <template #foot>
      <button class="btn btn-plain" :disabled="editSaving" @click="editOpen = false">取消</button>
      <button class="btn btn-primary" :disabled="editSaving" @click="submitEdit">
        {{ editSaving ? '保存中…' : '保存' }}
      </button>
    </template>
  </AppDialog>
</template>

<style scoped src="./documents.css"></style>
