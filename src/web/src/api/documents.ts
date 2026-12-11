/** 文档接口（对应 src/app/routers/documents.py） */

import { request } from './client'

export type DocStatus = 'pending' | 'processing' | 'processed' | 'failed'

export interface DocListItem {
  id: string
  status: DocStatus | string
  file_path: string | null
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

  remove: (kbId: string, docId: string) =>
    request<void>(`/kb/${kbId}/documents/${docId}`, { method: 'DELETE' }),
}
