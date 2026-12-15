/** PAT 接口（对应 src/app/routers/auth.py 的 /auth/api-keys 三端点，MVP6 Stage 3） */

import { request } from './client'

export type ApiKeyScope = 'read_only' | 'read_write'

export interface ApiKeyItem {
  id: string
  name: string
  scope: ApiKeyScope
  prefix: string
  created_at: string
  last_used_at: string | null
  revoked_at: string | null
}

/** 生成响应：key 明文仅在这一次响应出现（D8），之后永不回显 */
export interface ApiKeyCreated extends ApiKeyItem {
  key: string
}

export const apiKeysApi = {
  list: () => request<ApiKeyItem[]>('/auth/api-keys'),

  create: (name: string, scope: ApiKeyScope) =>
    request<ApiKeyCreated>('/auth/api-keys', { method: 'POST', body: { name, scope } }),

  revoke: (id: string) =>
    request<void>(`/auth/api-keys/${id}`, { method: 'DELETE' }),
}
