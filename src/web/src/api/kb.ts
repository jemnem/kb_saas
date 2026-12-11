/** 知识库接口（对应 src/app/routers/kb.py） */

import { request } from './client'

export interface KB {
  id: string
  name: string
  created_at: string
}

export const kbApi = {
  list: () => request<KB[]>('/kb'),

  create: (name: string) =>
    request<KB>('/kb', { method: 'POST', body: { name } }),

  remove: (id: string) =>
    request<void>(`/kb/${id}`, { method: 'DELETE' }),
}
