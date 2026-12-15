<script setup lang="ts">
/** 开发者控制台（MVP6 Stage 3）：API Keys 管理 + MCP 接入（D8）+ API 文档。
 *
 * 明文红线：plainKey / mcpFillKey 都是本组件局部 ref——成功弹窗关闭即销毁
 * plainKey（此后永不回显、不可再复制）；mcpFillKey 保留在片段填入态直到
 * 来源 Key 被吊销（吊销即回占位符）。两者均不进 Pinia / localStorage / URL。
 */
import { computed, onMounted, ref } from 'vue'
import { apiKeysApi, type ApiKeyItem, type ApiKeyScope } from '../api/apikeys'
import { apiBaseUrl } from '../api/client'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'
import AppDialog from '../components/AppDialog.vue'

const MCP_URL = `${apiBaseUrl}/mcp`
// 占位符：D8 —— 未填入态与吊销回退态都显示它，旧令牌绝不回显
const KEY_PLACEHOLDER = '<你的 API Key——生成后自动填入，不再回显>'

const keys = ref<ApiKeyItem[]>([])
const loading = ref(true)
const error = ref<string | null>(null)

// 生成弹窗
const createOpen = ref(false)
const creating = ref(false)
const formName = ref('')
const scope = ref<ApiKeyScope>('read_only')
const nameError = ref('')

// 生成成功弹窗（明文唯一展示机会）
const doneOpen = ref(false)
const doneMeta = ref<{ id: string; name: string; scope: ApiKeyScope } | null>(null)
const plainKey = ref<string | null>(null)

// D8：生成成功那一刻自动填入 MCP 片段的明文（局部内存；来源 Key 吊销即回占位）
const mcpFillKey = ref<string | null>(null)
const mcpKeyId = ref<string | null>(null)

// 吊销确认
const revokeOpen = ref(false)
const revoking = ref(false)
const revokeTarget = ref<ApiKeyItem | null>(null)

async function load() {
  loading.value = true
  error.value = null
  try {
    keys.value = await apiKeysApi.list()
  } catch (err) {
    error.value = friendlyMessage(err)
  } finally {
    loading.value = false
  }
}

onMounted(load)

function openCreate() {
  formName.value = '我的 Agent'
  nameError.value = ''
  scope.value = 'read_only'
  createOpen.value = true
}

async function submitCreate() {
  const name = formName.value.trim()
  if (!name) {
    nameError.value = '名称不能为空'
    return
  }
  creating.value = true
  try {
    const created = await apiKeysApi.create(name, scope.value)
    keys.value.unshift(created)
    createOpen.value = false
    // D8：明文进成功弹窗 + 自动填入 MCP 片段（各一次）
    plainKey.value = created.key
    doneMeta.value = { id: created.id, name: created.name, scope: created.scope }
    mcpFillKey.value = created.key
    mcpKeyId.value = created.id
    doneOpen.value = true
    toast('Key 已生成，明文已自动填入 MCP 片段')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    creating.value = false
  }
}

function closeKeyDone() {
  doneOpen.value = false
  plainKey.value = null // D8：弹窗关闭即销毁明文变量，之后永不回显
  doneMeta.value = null
  toast('Key 已入列表；明文已销毁，此后不再展示')
}

async function copyPlainKey() {
  if (!plainKey.value) {
    toast('明文已销毁，无法再复制', 'warn')
    return
  }
  await copyText(plainKey.value, '明文 Key 已复制')
}

function askRevoke(k: ApiKeyItem) {
  if (k.revoked_at) return
  revokeTarget.value = k
  revokeOpen.value = true
}

async function submitRevoke() {
  const k = revokeTarget.value
  if (!k) return
  revoking.value = true
  try {
    await apiKeysApi.revoke(k.id)
    keys.value = keys.value.map((x) =>
      x.id === k.id ? { ...x, revoked_at: new Date().toISOString() } : x,
    )
    // 吊销后片段回占位态，不回显旧令牌（D8）
    if (mcpKeyId.value === k.id) {
      mcpFillKey.value = null
      mcpKeyId.value = null
    }
    revokeOpen.value = false
    toast('Key 已吊销，使用该 Key 的 Agent 调用将收到 401')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    revoking.value = false
  }
}

// ---------- MCP 片段（D8 两分支：占位态 ↔ 自动填入态） ----------

const mcpSnippetParts = computed(() => {
  const filled = mcpFillKey.value !== null
  const token = 'Bearer ' + (filled ? (mcpFillKey.value as string) : KEY_PLACEHOLDER)
  const text = JSON.stringify(
    {
      mcpServers: {
        'kb-saas': {
          type: 'http',
          url: MCP_URL,
          headers: { Authorization: token },
        },
      },
    },
    null,
    2,
  )
  const idx = text.indexOf(token)
  return { before: text.slice(0, idx), token, after: text.slice(idx + token.length), filled }
})

// ---------- 复制工具 ----------

function buildSnippetText(token: string): string {
  // 片段构造单一来源（mcpSnippetParts 亦由此派生），字段变更只改这一处
  return JSON.stringify(
    {
      mcpServers: {
        'kb-saas': { type: 'http', url: MCP_URL, headers: { Authorization: token } },
      },
    },
    null,
    2,
  )
}

async function copyText(text: string, msg: string) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      toast(msg)
      return
    } catch {
      // 权限拒绝/非安全上下文 → 走 fallback
    }
  }
  fallbackCopy(text)
  toast(msg)
}

function fallbackCopy(text: string) {
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  document.execCommand('copy')
  document.body.removeChild(ta)
}

async function copyMcpUrl() {
  await copyText(MCP_URL, 'Server URL 已复制')
}

async function copyMcpSnippet() {
  const filled = mcpFillKey.value !== null
  const token = 'Bearer ' + (filled ? (mcpFillKey.value as string) : KEY_PLACEHOLDER)
  await copyText(
    buildSnippetText(token),
    filled ? '配置片段已复制（含已填入的 Key）' : '配置片段已复制（含占位符，请替换）',
  )
}

function copyDocPath(path: string) {
  copyText(apiBaseUrl + path, `已复制 ${path} 完整地址`)
}

// ---------- 展示辅助 ----------

function fmtTime(iso: string): string {
  const d = new Date(iso)
  return isNaN(d.getTime()) ? iso : d.toLocaleString('zh-CN', { hour12: false })
}

function scopeText(scope: string): string {
  return scope === 'read_write' ? '读写' : '只读'
}
</script>

<template>
  <div class="page-head">
    <div>
      <h2>开发者</h2>
      <div class="desc">面向 AI Agent 的接入凭据与文档：API Keys、MCP 接入、API 参考</div>
    </div>
    <button class="btn btn-primary" @click="openCreate">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14" /></svg>
      生成 API Key
    </button>
  </div>

  <!-- ① API Keys 管理 -->
  <div class="table-wrap">
    <table v-if="keys.length > 0">
      <thead>
        <tr>
          <th style="width: 26%">名称</th>
          <th style="width: 10%">权限</th>
          <th style="width: 17%">创建时间</th>
          <th style="width: 17%">最近使用</th>
          <th style="width: 10%">状态</th>
          <th style="width: 12%; text-align: right">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="k in keys" :key="k.id">
          <td>
            <div class="doc-name">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="8" cy="16" r="4.2" /><path d="M11.2 12.8L20 4M15.5 8.5l3 3M18.5 5.5l2.2 2.2" /></svg>
              <span class="dn-val" :title="k.name">{{ k.name }}</span>
            </div>
            <div class="prefix-line">{{ k.prefix }}…</div>
          </td>
          <td>
            <span class="tag" :class="k.scope === 'read_write' ? 'tag-success' : 'tag-info'">{{ scopeText(k.scope) }}</span>
          </td>
          <td class="mono">{{ fmtTime(k.created_at) }}</td>
          <td class="mono">{{ k.last_used_at ? fmtTime(k.last_used_at) : '从未' }}</td>
          <td>
            <span class="tag" :class="k.revoked_at ? 'tag-danger' : 'tag-success'">{{ k.revoked_at ? '已吊销' : '活跃' }}</span>
          </td>
          <td>
            <div class="row-actions">
              <span v-if="k.revoked_at" class="muted-dash">—</span>
              <button v-else class="link-btn danger" @click="askRevoke(k)">吊销</button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>

    <!-- 空态 -->
    <div v-else class="kb-empty">
      <svg width="52" height="52" viewBox="0 0 24 24" fill="none" stroke="#b8c4ba" stroke-width="1.4"><circle cx="8" cy="16" r="4.2" /><path d="M11.2 12.8L20 4M15.5 8.5l3 3M18.5 5.5l2.2 2.2" /></svg>
      <div class="big">还没有任何 API Key</div>
      <div>生成一把 Key，让 Agent 凭它调用你的知识库</div>
      <br />
      <button class="btn btn-primary" @click="openCreate">生成 API Key</button>
    </div>

    <!-- 加载/错误态 -->
    <div v-if="loading" class="table-loading">加载中…</div>
    <div v-else-if="error" class="table-error">
      <div class="t">列表加载失败</div>
      <div class="err-detail">{{ error }}</div>
      <br />
      <button class="btn btn-plain" @click="load">重试</button>
    </div>
  </div>
  <div v-if="keys.length > 0" class="upload-hint">
    提示：明文 Key 仅在生成成功那一刻展示一次，之后无法再查看；如怀疑泄漏，请立即吊销并重新生成。
  </div>

  <!-- ② MCP 接入 -->
  <div class="dev-card">
    <div class="dev-card-head">
      <div>
        <div class="dev-card-title">MCP 接入</div>
        <div class="dev-card-desc">让 Claude Desktop / Cursor 等桌面 Agent 原生挂载你的知识库</div>
      </div>
      <span class="tag tag-success">MCP 已上线</span>
    </div>
    <div class="dev-card-body">
      <div class="dev-row-label">
        <span>Server URL</span>
        <span>传输：Streamable HTTP · stateless 模式</span>
      </div>
      <div class="dev-copy-line">
        <code class="dev-code">{{ MCP_URL }}</code>
        <button class="btn btn-sm btn-plain" @click="copyMcpUrl">一键复制</button>
      </div>
      <div class="dev-row-label">
        <span>配置片段（Claude Desktop / Cursor 格式）</span>
        <button class="btn btn-sm btn-plain" @click="copyMcpSnippet">一键复制配置</button>
      </div>
      <pre class="dev-snippet">{{ mcpSnippetParts.before }}<span :class="mcpSnippetParts.filled ? 'filled' : 'ph'">{{ mcpSnippetParts.token }}</span>{{ mcpSnippetParts.after }}</pre>
      <div v-if="!mcpSnippetParts.filled" class="dev-guide">先在上方生成 API Key——生成成功后会自动填入片段，明文不再回显</div>
      <div class="dev-status-line">MCP Server 已上线（Streamable HTTP · stateless）：把配置片段粘进 Claude Desktop / Cursor 即可挂载。</div>
    </div>
  </div>

  <!-- ③ API 文档链接 -->
  <div class="dev-card">
    <div class="dev-card-head">
      <div>
        <div class="dev-card-title">API 文档</div>
        <div class="dev-card-desc">REST 接口契约——用户在浏览器查看，Agent 直接读取</div>
      </div>
    </div>
    <div class="dev-card-body">
      <div class="dev-doc-row">
        <div class="dev-doc-icon">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0e6b43" stroke-width="1.8"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /></svg>
        </div>
        <div class="dev-doc-main">
          <div class="dev-doc-name"><code class="dev-code-inline">/docs</code> · Swagger UI</div>
          <div class="dev-doc-sub">浏览器内浏览全部接口</div>
        </div>
        <button class="btn btn-sm btn-plain" @click="copyDocPath('/docs')">复制</button>
      </div>
      <div class="dev-doc-row">
        <div class="dev-doc-icon">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0e6b43" stroke-width="1.8"><path d="M8 6l-5 6 5 6M16 6l5 6-5 6M13 4l-2 16" /></svg>
        </div>
        <div class="dev-doc-main">
          <div class="dev-doc-name"><code class="dev-code-inline">/openapi.json</code> · OpenAPI 规范</div>
          <div class="dev-doc-sub">机器可读规范——Agent 可直接读取的接口契约</div>
        </div>
        <button class="btn btn-sm btn-plain" @click="copyDocPath('/openapi.json')">复制</button>
      </div>
      <div class="dev-status-line">
        鉴权方式：请求头携带 <code class="dev-code-inline">Authorization: Bearer &lt;API Key&gt;</code>，权限跟随 Key 的 scope（只读 / 读写）。
      </div>
    </div>
  </div>

  <!-- 生成 API Key 对话框 -->
  <AppDialog :open="createOpen" title="生成 API Key" @close="createOpen = false">
    <div class="field" :class="{ invalid: nameError }">
      <label>Key 名称</label>
      <input v-model="formName" class="input" maxlength="50" placeholder="例如：我的 Agent" @keyup.enter="submitCreate" />
      <div class="err-msg">{{ nameError }}</div>
    </div>
    <div class="field">
      <label>权限 scope</label>
      <div class="scope-radios">
        <label><input v-model="scope" type="radio" value="read_only" /> 只读</label>
        <label><input v-model="scope" type="radio" value="read_write" /> 读写</label>
      </div>
      <div class="upload-hint">只读：查询 / 列库 / 列文档类操作可用，上传与删除类被拒绝（403）；读写：全量可用。</div>
    </div>
    <template #foot>
      <button class="btn btn-plain" :disabled="creating" @click="createOpen = false">取消</button>
      <button class="btn btn-primary" :disabled="creating" @click="submitCreate">
        {{ creating ? '生成中…' : '生成' }}
      </button>
    </template>
  </AppDialog>

  <!-- 生成成功（明文唯一展示机会，D8：关闭即销毁，之后永不回显） -->
  <AppDialog :open="doneOpen" title="API Key 生成成功" @close="closeKeyDone">
    <div class="key-warnbar">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 9v5M12 17.5h.01" /><path d="M10.3 3.8L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.8a2 2 0 0 0-3.4 0z" /></svg>
      明文仅此一次显示，关闭后无法再查看
    </div>
    <div class="key-plain">{{ plainKey }}</div>
    <div class="key-plain-foot">
      <span class="upload-hint">
        名称：{{ doneMeta?.name }} · 权限：{{ doneMeta ? scopeText(doneMeta.scope) : '' }}
      </span>
      <button class="btn btn-sm btn-plain" @click="copyPlainKey">一键复制</button>
    </div>
    <div class="upload-hint">同时已自动填入下方 MCP 接入的配置片段（D8）。</div>
    <template #foot>
      <button class="btn btn-primary" @click="closeKeyDone">我已保存，关闭</button>
    </template>
  </AppDialog>

  <!-- 吊销确认 -->
  <AppDialog :open="revokeOpen" title="吊销确认" @close="revokeOpen = false">
    <p>
      确定吊销 Key「<b>{{ revokeTarget?.name }}</b>」吗？<br />
      <span class="danger-note">吊销后所有使用该 Key 的 Agent 立即收到 401，不可恢复。</span>
    </p>
    <template #foot>
      <button class="btn btn-plain" :disabled="revoking" @click="revokeOpen = false">取消</button>
      <button class="btn btn-danger" :disabled="revoking" @click="submitRevoke">
        {{ revoking ? '吊销中…' : '吊销' }}
      </button>
    </template>
  </AppDialog>
</template>

<style scoped src="./developer.css"></style>
