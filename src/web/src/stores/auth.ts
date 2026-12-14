/**
 * 认证状态 store：访问令牌 + 当前用户。
 *
 * 安全约定：
 * - access token 只存内存（Pinia），刷新页面即清空——绝不写 localStorage
 * - 刷新令牌在后端 HttpOnly Cookie 里，JS 不可读
 * - F5 后由 tryRestore() 凭 Cookie 静默换新令牌对，用户无感恢复会话
 */
import { defineStore } from 'pinia'
import { bindAuthHooks } from '../api/client'
import { authApi, type User } from '../api/auth'
import router from '../router'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    accessToken: null as string | null,
    user: null as User | null,
    /** 本次页面生命周期内是否已试过恢复会话：失败后不再反复打刷新接口 */
    restoreTried: false,
  }),

  getters: {
    isLoggedIn: (state) => state.accessToken !== null,
  },

  actions: {
    async login(email: string, password: string) {
      const pair = await authApi.login(email, password)
      this._adopt(pair)
    },

    async register(payload: { email: string; code: string; username: string; password: string }) {
      const pair = await authApi.register(payload)
      this._adopt(pair)
    },

    /** 忘记密码重置（MVP5）：成功即自动登录，旧会话已被服务端全端下线 */
    async resetPassword(payload: { email: string; code: string; new_password: string }) {
      const pair = await authApi.resetPassword(payload)
      this._adopt(pair)
    },

    /** F5 后恢复会话：Cookie 有效则静默续期，无效则回到未登录态 */
    async tryRestore(): Promise<boolean> {
      if (this.restoreTried) return false
      this.restoreTried = true
      try {
        const refreshed = await authApi.refresh()
        this.accessToken = refreshed.access_token
        this.user = await authApi.me()
        return true
      } catch {
        this.accessToken = null
        this.user = null
        return false
      }
    },

    /** 401 单飞刷新的落点：只换令牌，不动用户信息 */
    async doRefresh() {
      const refreshed = await authApi.refresh()
      this.accessToken = refreshed.access_token
    },

    logout() {
      // MVP 无登出接口：清前端状态即可；Cookie 过期（14 天）后自然失效
      this.$reset()
    },

    _adopt(pair: { access_token: string; user: User }) {
      this.accessToken = pair.access_token
      this.user = pair.user
      this.restoreTried = false
    },
  },
})

/** main.ts 启动时调用：把 store 与 client 的钩子接起来 */
export function setupAuthBridge(): void {
  const auth = useAuthStore()
  bindAuthHooks({
    getAccessToken: () => auth.accessToken,
    doRefresh: () => auth.doRefresh(),
    // 刷新也失败 = 会话彻底失效：清状态并踢回登录页（带 expired 标记提示用户）
    onAuthLost: () => {
      auth.accessToken = null
      auth.user = null
      if (router.currentRoute.value.name !== 'login') {
        router.push({ name: 'login', query: { expired: '1' } })
      }
    },
  })
}
