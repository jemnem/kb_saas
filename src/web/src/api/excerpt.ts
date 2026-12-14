/** 摘录接口（对应 src/app/routers/excerpts.py，MVP2 片段收藏） */

import { request } from './client'

/** 摘录列表项（GET 列表，不含正文快照，只回字符数） */
export interface ExcerptItem {
  id: string
  title: string
  source_session_id: string | null
  /** 来源会话标题（MVP3 D5）：会话已删除 → null → 显示"来源会话已删除" */
  source_session_title: string | null
  content_chars: number
  created_at: string
  updated_at: string
}

export interface ExcerptListResp {
  items: ExcerptItem[]
  total: number
  page: number
  page_size: number
}

/** 摘录详情（只读快照，含全文） */
export interface ExcerptDetail extends ExcerptItem {
  content: string
  source_msg_refs: Array<{ msg_role: string; msg_created_at: string; seq: number }>
}

/** 消息引用：服务端按 (session_id, msg_created_at) 回读生成 Markdown，防篡改 */
export interface ExcerptMessageRef {
  session_id: string
  msg_created_at: string
  seq: number
}

export const excerptApi = {
  create: (kbId: string, body: { title?: string; messages: ExcerptMessageRef[] }) =>
    request<ExcerptDetail>(`/kb/${kbId}/excerpts`, { method: 'POST', body }),

  list: (kbId: string, page = 1, pageSize = 50) =>
    request<ExcerptListResp>(
      `/kb/${kbId}/excerpts?page=${page}&page_size=${pageSize}`,
    ),

  detail: (kbId: string, id: string) =>
    request<ExcerptDetail>(`/kb/${kbId}/excerpts/${id}`),

  rename: (kbId: string, id: string, title: string) =>
    request<ExcerptDetail>(`/kb/${kbId}/excerpts/${id}`, {
      method: 'PATCH',
      body: { title },
    }),

  remove: (kbId: string, id: string) =>
    request<void>(`/kb/${kbId}/excerpts/${id}`, { method: 'DELETE' }),
}
