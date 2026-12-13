/** 文档接口（对应 src/app/routers/documents.py） */

import { request } from './client'

export type DocStatus = 'pending' | 'processing' | 'processed' | 'failed'

/** 显示名/描述更新结果（PATCH /documents/{docId}/meta） */
export interface DocMetaOut {
  id: string
  display_name: string | null
  description: string | null
  updated_at: string
}

export interface DocListItem {
  id: string
  status: DocStatus | string
  file_path: string | null
  /** 业务层显示名（doc_meta）；null = 显示引擎原文件名 */
  display_name: string | null
  /** 业务层描述（管理备注，不参与检索） */
  description: string | null
  created_at: string
  updated_at: string
}

export interface UploadOut {
  id: string
  status: DocStatus | string
  file_path: string | null
  duplicate: boolean
}

export interface DocStatusOut {
  id: string
  status: DocStatus | string
  file_path: string | null
  content_length: number | null
  content_summary: string | null
  chunks_count: number | null
  error_msg: string | null
  created_at: string
  updated_at: string
}

/** workspace 级流水线动态（引擎不提供逐文档百分比，以此展示"正在做什么"） */
export interface PipelineOut {
  busy: boolean
  job_name: string
  docs: number
  batchs: number
  cur_batch: number
  latest_message: string
  history_messages: string[]
}

export const documentsApi = {
  /** multipart 上传，字段名固定为 file（与后端 File(...) 对齐） */
  upload: (kbId: string, file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<UploadOut>(`/kb/${kbId}/documents`, { method: 'POST', formData: fd })
  },

  list: (kbId: string) => request<DocListItem[]>(`/kb/${kbId}/documents`),

  status: (kbId: string, docId: string) =>
    request<DocStatusOut>(`/kb/${kbId}/documents/${docId}/status`),

  pipeline: (kbId: string) => request<PipelineOut>(`/kb/${kbId}/documents/pipeline`),

  /** 更新显示名/描述（部分更新：显式 null = 清除该字段） */
  patchMeta: (kbId: string, docId: string, body: { display_name?: string | null; description?: string | null }) =>
    request<DocMetaOut>(`/kb/${kbId}/documents/${docId}/meta`, { method: 'PATCH', body }),

  remove: (kbId: string, docId: string) =>
    request<void>(`/kb/${kbId}/documents/${docId}`, { method: 'DELETE' }),
}
