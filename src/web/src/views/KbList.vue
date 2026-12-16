<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { kbApi, type KB, type KBLanguage } from '../api/kb'
import { useUiStore } from '../stores/ui'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'
import AppDialog from '../components/AppDialog.vue'

const router = useRouter()
const ui = useUiStore()

const kbs = ref<KB[]>([])
const loading = ref(true)
const error = ref<string | null>(null)

// 新建对话框（language 无默认值：建库时强制显式选择，建后不可改——MVP7 D1/D2）
const createOpen = ref(false)
const creating = ref(false)
const form = reactive<{ name: string; language: '' | KBLanguage }>({ name: '', language: '' })
const nameError = ref('')

// 删除确认对话框
const deleteOpen = ref(false)
const deleting = ref(false)
const deleteTarget = ref<KB | null>(null)

async function load() {
  loading.value = true
  error.value = null
  try {
    kbs.value = await kbApi.list()
  } catch (err) {
    error.value = friendlyMessage(err)
  } finally {
    loading.value = false
  }
}

onMounted(load)

function openCreate() {
  form.name = ''
  form.language = ''
  nameError.value = ''
  createOpen.value = true
}

async function submitCreate() {
  const name = form.name.trim()
  if (!form.language) return
  if (!name) {
    nameError.value = '请输入知识库名称'
    return
  }
  if (name.length > 100) {
    nameError.value = '名称不能超过 100 个字符'
    return
  }
  creating.value = true
  try {
    const kb = await kbApi.create(name, form.language)
    kbs.value.push(kb)
    createOpen.value = false
    toast(`知识库「${kb.name}」创建成功`)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    creating.value = false
  }
}

function askDelete(kb: KB) {
  deleteTarget.value = kb
  deleteOpen.value = true
}

async function submitDelete() {
  const kb = deleteTarget.value
  if (!kb) return
  deleting.value = true
  try {
    await kbApi.remove(kb.id)
    kbs.value = kbs.value.filter((k) => k.id !== kb.id)
    if (ui.selectedKb?.id === kb.id) ui.selectedKb = null
    deleteOpen.value = false
    toast(`知识库「${kb.name}」已删除`)
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    deleting.value = false
  }
}

function enter(kb: KB) {
  ui.setKb(kb)
  router.push(`/kb/${kb.id}/documents`)
}

function fmtTime(iso: string): string {
  const d = new Date(iso)
  return isNaN(d.getTime()) ? iso : d.toLocaleString('zh-CN', { hour12: false })
}
</script>

<template>
  <div class="page-head">
    <div>
      <h2>知识库</h2>
      <div class="desc">每个知识库拥有独立的解析引擎工作区，文档互不干扰</div>
    </div>
    <button class="btn btn-primary" @click="openCreate">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14" /></svg>
      新建知识库
    </button>
  </div>

  <!-- 加载态 -->
  <div v-if="loading" class="kb-grid">
    <div v-for="i in 3" :key="i" class="kb-card skeleton">
      <div class="sk sk-icon"></div>
      <div class="sk sk-name"></div>
      <div class="sk sk-line"></div>
    </div>
  </div>

  <!-- 错误态 -->
  <div v-else-if="error" class="kb-empty">
    <svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="#b23a2c" stroke-width="1.5"><circle cx="12" cy="12" r="9" /><path d="M12 8v5M12 16.5h.01" /></svg>
    <div class="big">知识库列表加载失败</div>
    <div>{{ error }}</div>
    <br />
    <button class="btn btn-plain" @click="load">重试</button>
  </div>

  <!-- 空态 -->
  <div v-else-if="kbs.length === 0" class="kb-empty">
    <svg width="52" height="52" viewBox="0 0 24 24" fill="none" stroke="#b8c4ba" stroke-width="1.4"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" /></svg>
    <div class="big">还没有任何知识库</div>
    <div>点击右上角「新建知识库」，为团队建立第一个可问答的空间</div>
    <br />
    <button class="btn btn-primary" @click="openCreate">新建知识库</button>
  </div>

  <!-- 列表 -->
  <div v-else class="kb-grid">
    <div v-for="kb in kbs" :key="kb.id" class="kb-card" @click="enter(kb)">
      <div class="kb-icon">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#0e6b43" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" /></svg>
      </div>
      <div class="kb-name">
        {{ kb.name }}
        <span class="kb-lang" :class="kb.language">{{ kb.language === 'zh' ? '中文' : 'EN' }}</span>
      </div>
      <div class="kb-desc">独立的解析引擎工作区与向量存储</div>
      <div class="kb-meta">
        <span>创建于 {{ fmtTime(kb.created_at) }}</span>
        <span class="kb-del" @click.stop="askDelete(kb)">删除</span>
      </div>
    </div>
  </div>

  <!-- 新建知识库 -->
  <AppDialog :open="createOpen" title="新建知识库" @close="createOpen = false">
    <div class="field" :class="{ invalid: nameError }">
      <label>知识库名称</label>
      <input
        v-model="form.name"
        class="input"
        placeholder="例如：产品文档库"
        :maxlength="100"
        @keyup.enter="submitCreate"
      />
      <div class="err-msg">{{ nameError }}</div>
    </div>
    <div class="field lang-field">
      <label>抽取语言<span class="lang-hint">决定图谱实体与关系的输出语言，创建后不可修改</span></label>
      <div class="lang-choice" role="radiogroup" aria-label="抽取语言">
        <label class="lang-opt" :class="{ active: form.language === 'zh' }">
          <input v-model="form.language" type="radio" name="kb-language" value="zh" />
          <span class="lang-name">中文</span>
          <span class="lang-sub">实体 / 关系 / 关键词按中文抽取</span>
        </label>
        <label class="lang-opt" :class="{ active: form.language === 'en' }">
          <input v-model="form.language" type="radio" name="kb-language" value="en" />
          <span class="lang-name">English</span>
          <span class="lang-sub">Entities &amp; relations extracted in English</span>
        </label>
      </div>
    </div>
    <template #foot>
      <button class="btn btn-plain" :disabled="creating" @click="createOpen = false">取消</button>
      <button class="btn btn-primary" :disabled="creating || !form.language" @click="submitCreate">
        {{ creating ? '创建中…' : '创 建' }}
      </button>
    </template>
  </AppDialog>

  <!-- 删除确认 -->
  <AppDialog :open="deleteOpen" title="删除知识库" @close="deleteOpen = false">
    <p>
      确定删除「<b>{{ deleteTarget?.name }}</b>」吗？<br />
      <span class="danger-note">该操作会清空此库的全部文档与索引，且不可恢复。</span>
    </p>
    <template #foot>
      <button class="btn btn-plain" :disabled="deleting" @click="deleteOpen = false">取消</button>
      <button class="btn btn-danger" :disabled="deleting" @click="submitDelete">
        {{ deleting ? '删除中…' : '确认删除' }}
      </button>
    </template>
  </AppDialog>
</template>

<style scoped src="./kblist.css"></style>
