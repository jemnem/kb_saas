/** 认证接口：注册 / 登录 / 刷新 / 当前用户（对应 src/app/routers/auth.py） */

import { request } from './client'

export interface User {
  id: string
  username: string
  role: string
  tenant_id: string
  tenant_name: string
}

export interface TokenPairOut {
  access_token: string
  /** 刷新令牌已由后端写入 HttpOnly Cookie，前端忽略该字段、绝不保存 */
  refresh_token: string
  token_type: string
  user: User
}

export interface RefreshedOut {
  access_token: string
  refresh_token: string
  token_type: string
}

export const authApi = {
  register: (username: string, password: string) =>
    request<TokenPairOut>('/auth/register', {
      method: 'POST',
      body: { username, password },
      auth: false,
    }),

  login: (username: string, password: string) =>
    request<TokenPairOut>('/auth/login', {
      method: 'POST',
      body: { username, password },
      auth: false,
    }),

  /** 凭 HttpOnly Cookie 换新令牌对（body 留空，后端优先读 Cookie） */
  refresh: () =>
    request<RefreshedOut>('/auth/refresh', {
      method: 'POST',
      body: {},
      auth: false,
    }),

  me: () => request<User>('/auth/me'),
}
