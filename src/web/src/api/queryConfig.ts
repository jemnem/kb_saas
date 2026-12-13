/**
 * 问答配置常量（MVP2 功能三 · UX v2：档位 + 自定义数值并存）——前端唯一事实源。
 *
 * ⚠ 同源契约：档位↔数值映射与数值自定义范围均与后端镜像——
 *   档位：src/app/services/query_service.py（TOP_K_GEARS / CHUNK_TOP_K_GEARS / BUDGET_GEARS）
 *   范围：src/app/routers/query.py（*_RANGE 常量）
 * 改动必须两处同改。枚举字段（mode/response_type）不可自定义。
 *
 * 缺省行为零漂移：DEFAULT_QUERY_CONFIG 与引擎现值一致；configPayload
 * 只发「用户改过的字段」——未改动的请求体与 MVP1 完全相同（缺省全等）。
 */

export type QueryMode = 'mix' | 'hybrid' | 'global' | 'local' | 'naive' | 'bypass'
export type ResponseType = 'Multiple Paragraphs' | 'Bullet Points' | 'Single Paragraph'
/** 数值型字段：档位标识（快速选择）或范围内整数（自定义） */
export type TopKGear = 'narrow' | 'standard' | 'wide' | number
export type ChunkTopKGear = 'few' | 'standard' | 'many' | number
export type BudgetGear = 'lean' | 'balanced' | 'rich' | number

export interface QueryConfig {
  mode: QueryMode
  response_type: ResponseType
  user_prompt: string
  history_turns: number // 0–20
  top_k: TopKGear
  chunk_top_k: ChunkTopKGear
  max_total_tokens: BudgetGear
}

export const DEFAULT_QUERY_CONFIG: QueryConfig = {
  mode: 'mix',
  response_type: 'Multiple Paragraphs',
  user_prompt: '',
  history_turns: 5,
  top_k: 'standard',
  chunk_top_k: 'standard',
  max_total_tokens: 'balanced',
}

// ---------- 数值自定义范围（与后端 query.py *_RANGE 镜像） ----------
export const QO_RANGES = {
  history_turns: { min: 0, max: 20 },
  top_k: { min: 10, max: 200 },
  chunk_top_k: { min: 1, max: 50 },
  max_total_tokens: { min: 1000, max: 30000 },
} as const

// ---------- UI 标签 ----------
export const MODE_LABEL: Record<QueryMode, string> = {
  mix: '标准',
  hybrid: '混合检索',
  global: '全局',
  local: '深挖',
  naive: '快速回答',
  bypass: '直答',
}
export const RESPONSE_LABEL: Record<ResponseType, string> = {
  'Multiple Paragraphs': '详述',
  'Bullet Points': '要点',
  'Single Paragraph': '简短',
}
/** 档位药丸文案（含映射数值，数值仅作展示——契约面是档位语义） */
export const TOP_K_LABEL: Record<string, string> = {
  narrow: '窄 · 30',
  standard: '标准 · 60',
  wide: '宽 · 100',
}
export const CHUNK_TOP_K_LABEL: Record<string, string> = {
  few: '少 · 6',
  standard: '标准 · 12',
  many: '多 · 24',
}
export const BUDGET_LABEL: Record<string, string> = {
  lean: '精简 · 3000',
  balanced: '平衡',
  rich: '详尽 · 8000',
}
/** 历史轮数档位 */
export const HISTORY_OPTIONS: Array<{ v: number; label: string }> = [
  { v: 0, label: '单轮' },
  { v: 3, label: '3 轮' },
  { v: 5, label: '5 轮' },
  { v: 10, label: '10 轮' },
]

// ---------- 选项 tooltip（作用 + 不同选择的效果；UX v2 定稿文案） ----------
export interface OptTip {
  title: string
  body: string
  /** 高亮关键词包裹 */
  highlights?: string[]
}
export const OPT_TIPS: Record<string, OptTip> = {
  mode: {
    title: '决定回答前"查什么"',
    body: '标准 = 图谱 + 向量综合（推荐）；混合检索 = 本地 + 全局轮替融合；全局 = 跨文档主题归纳；深挖 = 实体细节；快速回答 = 纯向量最快；直答 = 完全不检索、无引用。引擎枚举，不可自定义数值。',
  },
  response_type: {
    title: '控制答案的组织形态',
    body: '详述 = 多段落完整论述（默认）；要点 = 项目符号列表，扫读快；简短 = 单段落精炼，最省 token。引擎枚举，不可自定义。',
  },
  history_turns: {
    title: '带最近几轮对话进提示词',
    body: '单轮（0）最快最省，适合独立问题；轮数越多追问越连贯，但更慢、token 成本更高。0–20 轮内可自定义任意整数，不局限于 3/5/10 档。',
  },
  user_prompt: {
    title: '每次提问附带给模型的额外指令',
    body: '例："用表格对比""面向初学者解释""只回答与 XX 相关的内容"。≤500 字，仅本次提问生效。留空 = 不附加。',
  },
  top_k: {
    title: '图谱检索的候选量',
    body: '窄 30 更快更聚焦；标准 60 平衡；宽 100 召回更全但更慢。10–200 内可自定义任意数值。仅影响图谱侧候选，纯向量/直答模式不生效。',
  },
  chunk_top_k: {
    title: '进入提示词的文档片段数量',
    body: '少 6 省 token、答案更凝练；标准 12 平衡；多 24 引用更丰富、综合更全面，token 成本最高。1–50 内可自定义。直接决定回答的"依据材料量"。',
  },
  max_total_tokens: {
    title: '单次回答的 token 上限保护',
    body: '精简 3000 短平快；平衡 = 引擎默认；详尽 8000 长答案。1000–30000 内可自定义；图谱实体/关系配比始终按预算比例自动联动，无需单独设置。',
  },
  rerank: {
    title: '对召回候选做二次精排，提升引用精度',
    body: '需要先部署 rerank 模型（全局运维配置）。当前未部署，此项置灰不可选。',
  },
}

/** 顶栏组合摘要 chip：`标准 · 详述 · 记忆5轮`（自定义数值时如实显示，如 记忆7轮） */
export function configChip(cfg: QueryConfig): string {
  const parts = [
    MODE_LABEL[cfg.mode],
    RESPONSE_LABEL[cfg.response_type],
    `记忆${cfg.history_turns}轮`,
  ]
  if (cfg.user_prompt.trim()) parts.push('自定义要求')
  return parts.join(' · ')
}

/**
 * 组装请求体配置字段：只发与缺省不同的字段（dirty-send）。
 * 档位发标识字符串、自定义值发数字——后端 QueryIn 双形态均收。
 * 未改任何设置时返回空对象——请求体与 MVP1 完全一致，缺省行为零漂移。
 */
export function configPayload(cfg: QueryConfig): Record<string, unknown> {
  const d = DEFAULT_QUERY_CONFIG
  const payload: Record<string, unknown> = {}
  if (cfg.mode !== d.mode) payload.mode = cfg.mode
  if (cfg.response_type !== d.response_type) payload.response_type = cfg.response_type
  if (cfg.user_prompt.trim()) payload.user_prompt = cfg.user_prompt.trim()
  if (cfg.history_turns !== d.history_turns) payload.history_turns = cfg.history_turns
  if (cfg.top_k !== d.top_k) payload.top_k = cfg.top_k
  if (cfg.chunk_top_k !== d.chunk_top_k) payload.chunk_top_k = cfg.chunk_top_k
  if (cfg.max_total_tokens !== d.max_total_tokens) payload.max_total_tokens = cfg.max_total_tokens
  return payload
}
