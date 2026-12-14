/**
 * 问答接口：SSE 命名事件流解析。
 *
 * 后端契约（src/app/routers/query.py）——data 均为单行 JSON：
 *   meta      → {"session_id": "..."}   流首事件，客户端凭它续会话
 *   citations → {chunks/entities/relationships} 溯源材料快照（MVP3 功能三；
 *               bypass 直答 / query 缓存命中时没有此事件）
 *   token     → {"content": "..."}      增量文本
 *   done      → {"session_id": "..."}   正常结束
 *   error     → {"message": "..."}      流中失败（HTTP 头已发出，只能用事件告知）
 */
import { request, requestRaw } from './client'

/** citations.chunks：检索命中的原文片段（chunk_id 同时是实体/关系的 source_id 关联键） */
export interface CitationChunk {
  chunk_id: string
  file_path: string
  snippet: string
}

/** citations.entities：检索命中的实体（source_id 指向所在 chunk） */
export interface CitationEntity {
  entity_name: string
  entity_type: string
  description: string
  source_id: string
}

/** citations.relationships：检索命中的关系（src/tgt 为实体名，source_id 指向所在 chunk） */
export interface CitationRelationship {
  src: string
  tgt: string
  keywords: string
  description: string
  source_id: string
}

/** 溯源材料快照（citations 事件 / 历史消息 citations 字段），结构与 query_service.normalize_citations 对齐 */
export interface Citations {
  chunks: CitationChunk[]
  entities: CitationEntity[]
  relationships: CitationRelationship[]
}

/** 会话列表项（GET /kb/{kbId}/sessions） */
export interface ChatSessionItem {
  session_id: string
  title: string
  custom_title: boolean
  msg_count: number
  last_active_at: string
}

/** 历史会话消息（GET /kb/{kbId}/sessions/{sessionId}/messages） */
export interface ChatHistoryMessage {
  role: 'user' | 'assistant'
  content: string
  created_at: string
  /** 溯源材料快照：user 消息恒 null；无材料的 AI 回复（直答/缓存命中）也是 null */
  citations: Citations | null
}

export const sessionsApi = {
  list: (kbId: string) => request<ChatSessionItem[]>(`/kb/${kbId}/sessions`),

  messages: (kbId: string, sessionId: string) =>
    request<ChatHistoryMessage[]>(`/kb/${kbId}/sessions/${sessionId}/messages`),

  /** 会话改名（MVP3）：去首尾空格后 1–50 字，空白后端 400 */
  rename: (kbId: string, sessionId: string, title: string) =>
    request<{ session_id: string; title: string; custom_title: boolean }>(
      `/kb/${kbId}/sessions/${sessionId}`,
      { method: 'PATCH', body: { title } },
    ),

  /** 删除会话（MVP3）：消息连带清除，摘录不受影响（D5） */
  remove: (kbId: string, sessionId: string) =>
    request<void>(`/kb/${kbId}/sessions/${sessionId}`, { method: 'DELETE' }),
}

export interface ChatHandlers {
  onMeta?: (sessionId: string) => void
  onCitations?: (c: Citations) => void
  onToken?: (content: string) => void
  onDone?: (sessionId: string) => void
  onError?: (message: string) => void
}

export const chatApi = {
  /**
   * 发起流式问答；传上次会话的 sessionId 即续接多轮上下文。
   * params：MVP2 问答配置字段（configPayload 的产物，只含用户改过的字段，
   * 缺省为空对象——请求体与 MVP1 完全一致，缺省行为零漂移）。
   */
  async stream(
    kbId: string,
    query: string,
    sessionId: string | null,
    handlers: ChatHandlers,
    signal?: AbortSignal,
    params: Record<string, unknown> = {},
  ): Promise<void> {
    const resp = await requestRaw(`/kb/${kbId}/query`, {
      body: { query, ...(sessionId ? { session_id: sessionId } : {}), ...params },
      signal,
    })

    const reader = resp.body!.getReader()
    const decoder = new TextDecoder()
    let buf = ''

    const dispatch = (block: string) => {
      let event = 'message'
      let data = ''
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data += line.slice(5).trim()
      }
      if (!data) return
      let payload: Record<string, unknown>
      try {
        payload = JSON.parse(data)
      } catch {
        return // 非 JSON 数据块忽略，不让单块脏数据中断整条流
      }
      if (event === 'meta' && typeof payload.session_id === 'string') {
        handlers.onMeta?.(payload.session_id)
      } else if (event === 'citations' && payload && typeof payload === 'object') {
        // 溯源材料快照（时序：meta → citations → token×N → done）；结构由后端契约保证
        handlers.onCitations?.(payload as unknown as Citations)
      } else if (event === 'token' && typeof payload.content === 'string') {
        handlers.onToken?.(payload.content)
      } else if (event === 'done' && typeof payload.session_id === 'string') {
        handlers.onDone?.(payload.session_id)
      } else if (event === 'error') {
        handlers.onError?.(typeof payload.message === 'string' ? payload.message : '查询处理失败，请稍后重试')
      }
    }

    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        // SSE 事件以空行分隔；逐块取出分发，剩余半块留待下次拼接
        let idx: number
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, idx)
          buf = buf.slice(idx + 2)
          if (block.trim()) dispatch(block)
        }
      }
      buf += decoder.decode()
      if (buf.trim()) dispatch(buf)
    } finally {
      reader.releaseLock()
    }
  },
}
