/** 认证接口：注册 / 登录 / 刷新 / 当前用户（对应 src/app/routers/auth.py） */

import { request } from './client'

export interface User {
  id: string
  /** 唯一登录账号（MVP4） */
  email: string
  /** 昵称，仅展示，可重复 */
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

export interface RegisterPayload {
  email: string
  /** 6 位数字验证码 */
  code: string
  /** 昵称（3-32，仅展示可重复） */
  username: string
  password: string
}

export interface PasswordResetPayload {
  email: string
  /** 6 位数字验证码 */
  code: string
  /** 新密码（8-64，允许与旧密码相同） */
  new_password: string
}

export const authApi = {
  /** 发送注册验证码：200 统一文案（防枚举，已注册邮箱也不发信）；429 频控 */
  sendRegisterCode: (email: string) =>
    request<{ message: string }>('/auth/email/code', {
      method: 'POST',
      body: { email },
      auth: false,
    }),

  /** 发送密码重置验证码（MVP5）：只发给已注册邮箱，未注册也返回统一文案（防枚举） */
  sendPasswordResetCode: (email: string) =>
    request<{ message: string }>('/auth/password/reset/code', {
      method: 'POST',
      body: { email },
      auth: false,
    }),

  /** 验证码重置密码（MVP5）：成功返回新令牌对（自动登录），旧会话全端下线 */
  resetPassword: (payload: PasswordResetPayload) =>
    request<TokenPairOut>('/auth/password/reset', {
      method: 'POST',
      body: payload,
      auth: false,
    }),

  /** 验证码注册，成功即登录（返回令牌对，与 login 同构） */
  register: (payload: RegisterPayload) =>
    request<TokenPairOut>('/auth/register', {
      method: 'POST',
      body: payload,
      auth: false,
    }),

  /** 登录标识为邮箱（MVP4） */
  login: (email: string, password: string) =>
    request<TokenPairOut>('/auth/login', {
      method: 'POST',
      body: { email, password },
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
