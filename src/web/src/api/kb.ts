/** 知识库接口（对应 src/app/routers/kb.py） */

import { request } from './client'

/** 抽取语言（MVP7）：KB 级属性，建库时必选，建后不可改 */
export type KBLanguage = 'zh' | 'en'

export interface KB {
  id: string
  name: string
  language: KBLanguage
  created_at: string
}

export const kbApi = {
  list: () => request<KB[]>('/kb'),

  create: (name: string, language: KBLanguage) =>
    request<KB>('/kb', { method: 'POST', body: { name, language } }),

  remove: (id: string) =>
    request<void>(`/kb/${id}`, { method: 'DELETE' }),
}
