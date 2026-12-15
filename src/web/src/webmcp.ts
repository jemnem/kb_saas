/**
 * WebMCP：浏览器内 Agent 工具注册（MVP6 Stage 5，决策 D1/D6）。
 *
 * 全部宿主适配收口在本文件——宿主注册 API 签名变化时只改这里：
 * - feature detection：'modelContext' in document；不支持 → 一条 console.debug 后静默 return
 *   （不抛错、不 toast、无 UI 变化，"无风险降级"）
 * - 注册 API 按宿主惯例容错：优先 registerContext({ tools })，退化到逐个 registerTool/addTool
 * - 只注册 3 个只读工具（D6 回归锁）：list_knowledge_bases / search_kb / query_kb，
 *   全部 readOnlyHint: true，不注册任何写/删除工具
 * - 登录态在 handler 运行时检查（不在注册时锁死——登录态会变）：
 *   未登录 → 引导文本；401 → "登录已过期"引导文本；均作为工具结果返回，非异常
 * - description 一律事实陈述句，不含命令式指令（Ora injection-surface 检查：
 *   工具元数据会被 Agent 读进上下文，"请先调用 X"类文案是元数据注入面）；
 *   引导语义放参数 description 与运行结果文本（那两处不是注入面）
 */
import { kbApi, type KB } from './api/kb'
import { documentsApi } from './api/documents'
import { chatApi } from './api/chat'
import { ApiError } from './utils/errors'
import { useAuthStore } from './stores/auth'

// ---------- 宿主 modelContext 局部类型（不改全局 Document 类型，签名按宿主惯例容错） ----------

/** 单个工具的注册描述（name/description/inputSchema/annotations/execute，MCP 风格） */
export interface ModelContextTool {
  name: string
  description: string
  inputSchema: {
    type: 'object'
    properties: Record<string, unknown>
    required: string[]
  }
  annotations?: { readOnlyHint?: boolean; [key: string]: unknown }
  /** Agent 调用入口：以字符串返回结果（Agent 可读文本），不向宿主抛未捕获异常 */
  execute: (args: Record<string, unknown>) => Promise<string>
}

/** 宿主在 document 上暴露的 modelContext 对象（注册 API 形态各宿主可能不同） */
interface ModelContextHost {
  registerContext?: (options: { tools: ModelContextTool[] }) => unknown
  registerTool?: (tool: ModelContextTool) => unknown
  addTool?: (tool: ModelContextTool) => unknown
}

type DocumentWithMCP = Document & { modelContext?: ModelContextHost }

// ---------- 幂等守卫：防热更新 / 重复初始化导致重复注册 ----------

let registered = false

/** main.ts 应用启动后调用一次；重复调用零副作用 */
export function initWebMCP(): void {
  if (registered) return
  const doc = document as DocumentWithMCP
  if (!('modelContext' in doc) || !doc.modelContext) {
    // 不支持的宿主（普通 Chrome 等）：静默跳过，仅一条 debug（debug 而非 warn——不属于用户可感知问题）
    console.debug('[webmcp] 当前宿主未暴露 document.modelContext，跳过 Agent 工具注册')
    return
  }
  registered = true
  try {
    registerTools(doc.modelContext)
  } catch (err) {
    // 注册失败不影响页面其余功能
    console.debug('[webmcp] 工具注册失败，已静默跳过', err)
  }
}

function registerTools(host: ModelContextHost): void {
  if (typeof host.registerContext === 'function') {
    try {
      host.registerContext({ tools: webMcpTools })
      return
    } catch (err) {
      console.debug('[webmcp] registerContext 调用失败，尝试逐工具注册', err)
    }
  }
  const registerOne = host.registerTool ?? host.addTool
  if (typeof registerOne !== 'function') {
    console.debug('[webmcp] 宿主未提供可识别的注册 API（registerContext/registerTool/addTool），跳过')
    return
  }
  for (const tool of webMcpTools) {
    try {
      registerOne.call(host, tool)
    } catch (err) {
      console.debug(`[webmcp] 工具 ${tool.name} 注册失败，已跳过`, err)
    }
  }
}

// ---------- handler 公共逻辑 ----------

const NOT_LOGGED_IN_TEXT = '用户未登录，请先在页面登录后再使用本工具。'
const EXPIRED_TEXT = '登录已过期，请在页面重新登录后再使用本工具。'
const RATE_LIMITED_TEXT =
  '请求过于频繁或今日额度已用完（RATE_LIMITED）。请等待一段时间（额度窗口重置）后再重试。'

/** handler 运行时登录态检查：未登录返回引导文本，已登录返回 null */
function requireLogin(): string | null {
  try {
    if (!useAuthStore().isLoggedIn) return NOT_LOGGED_IN_TEXT
    return null
  } catch {
    return NOT_LOGGED_IN_TEXT
  }
}

/** api 层异常 → Agent 可读引导文本（401/429 特判，其余透传后端文案），不抛出 */
function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401 || err.code === 'UNAUTHORIZED') return EXPIRED_TEXT
    if (err.status === 429 || err.code === 'RATE_LIMITED') {
      return err.message ? `${RATE_LIMITED_TEXT}（${err.message}）` : RATE_LIMITED_TEXT
    }
    return `调用失败：${err.message || '请求未成功'}（code: ${err.code}）。请稍后重试。`
  }
  return '调用失败：发生未知错误，请稍后重试。'
}

/** kb_id 缺省时解析目标库：唯一库自动取用；多库/零库返回引导文本 */
async function resolveKbId(rawKbId: unknown): Promise<{ kbId?: string; text?: string }> {
  const kbId = typeof rawKbId === 'string' ? rawKbId.trim() : ''
  if (kbId) return { kbId }
  const kbs = await kbApi.list()
  if (kbs.length === 1) return { kbId: kbs[0].id }
  if (kbs.length === 0) {
    return { text: '当前账号还没有任何知识库，无法执行检索。请先在页面创建知识库并上传文档。' }
  }
  return {
    text: `当前账号有 ${kbs.length} 个知识库且未指定 kb_id，无法确定目标库。请先调用 list_knowledge_bases 获取 kb_id 后重试。`,
  }
}

// ---------- SSE 聚合（复用 chat.ts 请求入口，逐事件聚合为一次调用可返回的完整文本） ----------

interface AggregateResult {
  answer: string
  files: string[] // 引用来源 file_path 去重清单
  finished: boolean // 是否收到 done 收尾事件
  streamError: string | null // 流中 error 事件文案（HTTP 头已发出，后端只能用事件告知）
  fetchError: unknown // 请求/响应头阶段异常（网络、401、429 等）
}

/**
 * 发起问答并消费 SSE 流聚合结果。SSE 事件边界由 chat.ts 按"空行分块 + 半块留待拼接"
 * 的行缓冲处理（一次 chunk 截断半条 event:/data: 行不会丢 citations 事件）。
 * mode 显式取 'mix'（检索+回答），与后端缺省一致——锁死语义，避免直答无引用。
 */
async function aggregateAnswer(kbId: string, query: string): Promise<AggregateResult> {
  let answer = ''
  const files: string[] = []
  let finished = false
  let streamError: string | null = null
  let fetchError: unknown = null
  try {
    await chatApi.stream(
      kbId,
      query,
      null, // 每次工具调用都是新会话，不带多轮上下文
      {
        onCitations: (c) => {
          for (const ch of c.chunks ?? []) {
            if (ch.file_path && !files.includes(ch.file_path)) files.push(ch.file_path)
          }
        },
        onToken: (content) => {
          answer += content
        },
        onDone: () => {
          finished = true
        },
        onError: (message) => {
          streamError = message
        },
      },
      undefined,
      { mode: 'mix' },
    )
  } catch (err) {
    fetchError = err
  }
  return { answer, files, finished, streamError, fetchError }
}

/**
 * 聚合结果 → Agent 可读文本。
 * search_kb 返回"回答摘要 + 引用文件清单"；query_kb 返回"完整回答 + 引用"；
 * 均含"共 N 条引用"计数。中断/流中失败：返回已聚合部分 + 说明文本，不抛异常。
 */
function composeAnswer(result: AggregateResult, kind: 'search' | 'query'): string {
  // 请求头阶段就失败且无任何已聚合内容 → 直接给错误说明
  if (result.fetchError !== null && !result.answer) return errorText(result.fetchError)

  const answer = result.answer.trim() || '（本次查询未返回文本内容）'
  let body: string
  if (kind === 'search') {
    const SUMMARY_MAX = 600
    if (answer.length > SUMMARY_MAX) {
      body = `${answer.slice(0, SUMMARY_MAX)}……\n（以上为回答摘要，完整回答请调用 query_kb）`
    } else {
      body = answer
    }
  } else {
    body = answer
  }

  const citations = result.files.length
    ? `共 ${result.files.length} 条引用：\n${result.files.map((f, i) => `${i + 1}. ${f}`).join('\n')}`
    : '共 0 条引用（本次回答未携带溯源引用，可能为直答或缓存命中）。'

  let text =
    kind === 'search'
      ? `【回答摘要】\n${body}\n\n【引用来源】\n${citations}`
      : `【完整回答】\n${answer}\n\n【引用来源】\n${citations}`

  if (result.streamError) {
    text += `\n\n注意：回答生成中断——${result.streamError}。以上为已生成的部分内容。`
  } else if (!result.finished) {
    text += '\n\n注意：回答生成中断（连接提前结束）。以上为已生成的部分内容，可稍后重试。'
  }
  return text
}

/** search_kb / query_kb 共用执行体：登录态 → 参数 → 解析 kb_id → 聚合返回 */
async function runQueryTool(args: Record<string, unknown>, kind: 'search' | 'query'): Promise<string> {
  const notLoggedIn = requireLogin()
  if (notLoggedIn) return notLoggedIn
  try {
    const query = typeof args.query === 'string' ? args.query.trim() : ''
    if (!query) return '缺少必填参数 query：请提供要提问或检索的问题文本。'
    const { kbId, text } = await resolveKbId(args.kb_id)
    if (!kbId) return text ?? '无法确定目标知识库，请先调用 list_knowledge_bases。'
    return composeAnswer(await aggregateAnswer(kbId, query), kind)
  } catch (err) {
    return errorText(err)
  }
}

// ---------- 工具定义（全部只读，D6） ----------

/** 问答类工具共用 schema：kb_id 可缺省（唯一库自动取用），query 必填 */
const QA_SCHEMA: ModelContextTool['inputSchema'] = {
  type: 'object',
  properties: {
    kb_id: {
      type: 'string',
      description: '目标知识库 ID。账号仅有一个知识库时可省略（自动使用该库）；缺省且账号存在多个知识库时，返回知识库清单及各库 kb_id。',
    },
    query: { type: 'string', description: '要提问或检索的问题文本' },
  },
  required: ['query'],
}

const listKbTool: ModelContextTool = {
  name: 'list_knowledge_bases',
  description:
    '列出当前用户可访问的全部知识库，返回每个库的 kb_id、名称与文档数。适用于需要枚举 kb_id、判断账号下有几个知识库的场景。',
  inputSchema: { type: 'object', properties: {}, required: [] },
  annotations: { readOnlyHint: true },
  execute: async () => {
    const notLoggedIn = requireLogin()
    if (notLoggedIn) return notLoggedIn
    try {
      const kbs = await kbApi.list()
      if (kbs.length === 0) {
        return '当前账号还没有任何知识库。请先在页面创建知识库并上传文档后再查询。'
      }
      const lines = await Promise.all(
        kbs.map(async (kb: KB) => {
          let docCount = '未知'
          try {
            docCount = String((await documentsApi.list(kb.id)).length)
          } catch {
            // 文档数获取失败不阻断列表展示
          }
          return `- kb_id: ${kb.id}｜名称: ${kb.name}｜文档数: ${docCount}`
        }),
      )
      return `共 ${kbs.length} 个知识库：\n${lines.join('\n')}`
    } catch (err) {
      return errorText(err)
    }
  },
}

const searchKbTool: ModelContextTool = {
  name: 'search_kb',
  description:
    '在指定知识库中检索并返回回答摘要与引用文件清单，适合快速定位资料来源。kb_id 缺省且账号存在多个知识库时，返回账号的知识库清单及各库 kb_id。',
  inputSchema: QA_SCHEMA,
  annotations: { readOnlyHint: true },
  execute: async (args) => runQueryTool(args ?? {}, 'search'),
}

const queryKbTool: ModelContextTool = {
  name: 'query_kb',
  description:
    '向指定知识库提问，返回完整回答正文与全部引用来源（含引用条数）。kb_id 缺省且账号存在多个知识库时，返回账号的知识库清单及各库 kb_id。',
  inputSchema: QA_SCHEMA,
  annotations: { readOnlyHint: true },
  execute: async (args) => runQueryTool(args ?? {}, 'query'),
}

/** 注册给宿主的只读工具全集（导出供静态契约检查；D6：无任何写/删除工具） */
export const webMcpTools: ModelContextTool[] = [listKbTool, searchKbTool, queryKbTool]
