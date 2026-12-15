import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import Login from '../views/Login.vue'
import AppShell from '../components/AppShell.vue'
import KbList from '../views/KbList.vue'
import Documents from '../views/Documents.vue'
import Chat from '../views/Chat.vue'
import Graph from '../views/Graph.vue'
import ExcerptVault from '../views/ExcerptVault.vue'
import Developer from '../views/Developer.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: Login, meta: { public: true } },
    {
      path: '/',
      component: AppShell,
      children: [
        { path: '', name: 'kbs', component: KbList },
        { path: 'kb/:kbId/documents', name: 'documents', component: Documents },
        { path: 'kb/:kbId/chat', name: 'chat', component: Chat },
        { path: 'kb/:kbId/graph', name: 'graph', component: Graph },
        { path: 'kb/:kbId/excerpts', name: 'vault', component: ExcerptVault },
        { path: 'developer', name: 'developer', component: Developer },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

// 路由守卫：未登录访问受保护页面时，先尝试凭 HttpOnly Cookie 静默恢复会话
router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) {
    // 已登录还去登录页 → 直接回首页
    if (to.name === 'login' && auth.isLoggedIn) return { name: 'kbs' }
    return true
  }
  if (auth.isLoggedIn) return true
  const restored = await auth.tryRestore()
  if (restored) return true
  return { name: 'login', query: { redirect: to.fullPath } }
})

export default router
