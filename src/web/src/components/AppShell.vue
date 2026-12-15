<script setup lang="ts">
/** 应用外壳：侧边栏 + 顶栏 + 内容区（与原型 shell 1:1 对应） */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { useUiStore } from '../stores/ui'
import { apiBaseUrl } from '../api/client'
import { kbApi } from '../api/kb'
import { toast } from '../utils/toast'
import AppDialog from './AppDialog.vue'

const auth = useAuthStore()
const ui = useUiStore()
const route = useRoute()
const router = useRouter()

const offline = ref(false)
const logoutOpen = ref(false)

const onOffline = () => (offline.value = true)
const onOnline = () => (offline.value = false)
onMounted(() => {
  offline.value = !navigator.onLine
  window.addEventListener('offline', onOffline)
  window.addEventListener('online', onOnline)
})
onBeforeUnmount(() => {
  window.removeEventListener('offline', onOffline)
  window.removeEventListener('online', onOnline)
})

const activeNav = computed(() => String(route.name ?? ''))

const crumb = computed(() => {
  const titles: Record<string, string> = {
    kbs: '知识库',
    documents: '文档管理',
    chat: '智能问答',
    graph: '知识图谱',
    developer: '开发者',
  }
  const base = titles[activeNav.value] ?? '知识库'
  const kb = ui.selectedKb?.name
  return activeNav.value === 'kbs' || activeNav.value === 'developer' || !kb
    ? base
    : `${base} · ${kb}`
})

const initial = computed(() => (auth.user?.username ?? '?').charAt(0).toUpperCase())

async function go(nav: string) {
  if (nav === 'kbs') {
    router.push('/')
    return
  }
  // developer 是顶级视图，不依赖选中的知识库
  if (nav === 'developer') {
    router.push('/developer')
    return
  }
  // 未选库不再拦截提示：自动选中第一个知识库直达（一个库都没有才提示去创建）
  let kb = ui.selectedKb
  if (!kb) {
    const list = await kbApi.list().catch(() => [])
    if (!list.length) {
      toast('请先创建一个知识库', 'warn')
      return
    }
    kb = list[0]
    ui.setKb(kb)
  }
  router.push(`/kb/${kb.id}/${nav}`)
}

function doLogout() {
  logoutOpen.value = false
  auth.logout()
  router.push({ name: 'login' })
}
</script>

<template>
  <div class="shell">
    <aside class="sidebar">
      <div class="side-logo">
        <div class="logo">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#3fd08c" stroke-width="1.8"><path d="M4 5a2 2 0 0 1 2-2h13v18H6a2 2 0 0 1-2-2V5z" /><path d="M4 15h15" /><path d="M8 7h7M8 10h7" /></svg>
        </div>
        知库 kb-saas
      </div>
      <nav class="nav">
        <button class="nav-item" :class="{ active: activeNav === 'kbs' }" @click="go('kbs')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" /></svg>
          知识库
        </button>
        <button class="nav-item" :class="{ active: activeNav === 'documents' }" @click="go('documents')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6z" /><path d="M14 3v6h6" /><path d="M9 13h6M9 17h6" /></svg>
          文档管理
        </button>
        <button class="nav-item" :class="{ active: activeNav === 'chat' }" @click="go('chat')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12a8 8 0 0 1-8 8H4l2.5-3A8 8 0 1 1 21 12z" /><path d="M9 11h6M9 14h4" /></svg>
          智能问答
        </button>
        <button class="nav-item" :class="{ active: activeNav === 'graph' }" @click="go('graph')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="5" cy="6" r="2.2" /><circle cx="19" cy="6" r="2.2" /><circle cx="12" cy="18" r="2.2" /><path d="M6.6 7.6l4 8M17.4 7.6l-4 8M7.2 6h9.6" /></svg>
          知识图谱
        </button>
        <button class="nav-item" :class="{ active: activeNav === 'developer' }" @click="go('developer')">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="8" cy="16" r="4.2" /><path d="M11.2 12.8L20 4M15.5 8.5l3 3M18.5 5.5l2.2 2.2" /></svg>
          开发者
        </button>
      </nav>
      <div class="side-foot">多租户知识库平台</div>
    </aside>

    <div class="main">
      <div class="offline-banner" :class="{ show: offline }">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M2 2l20 20M8.5 16.4a5 5 0 0 1 7 0M5 12.5a10 10 0 0 1 5.2-2.7M19 12.5a10 10 0 0 0-3.2-2.1M12 20h.01" /></svg>
        网络连接已断开——你的修改将暂停同步，恢复后自动重试
      </div>
      <div class="topbar">
        <div class="crumb">{{ crumb }}</div>
        <div class="topbar-right">
          <span class="env-chip">API · {{ apiBaseUrl }}</span>
          <span class="avatar" :title="auth.user?.username" @click="logoutOpen = true">{{ initial }}</span>
        </div>
      </div>
      <div class="content">
        <router-view />
      </div>
    </div>

    <AppDialog :open="logoutOpen" title="退出登录" @close="logoutOpen = false">
      <p>确定要退出当前账号吗？</p>
      <template #foot>
        <button class="btn btn-plain" @click="logoutOpen = false">取消</button>
        <button class="btn btn-danger" @click="doLogout">退 出</button>
      </template>
    </AppDialog>
  </div>
</template>

<style scoped src="../styles/shell.css"></style>
