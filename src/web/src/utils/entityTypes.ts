/**
 * 实体类型中文固化（走查用户反馈 #1）：类型值来自引擎抽取，为英文小写
 * 复合词（43 种，如 concept/person/medicalcondition），UI 全部以中文展示。
 *
 * 未收录的类型兜底：原样返回——引擎类型随数据增长，映射表只固化已知值，
 * 不猜译（宁可显示英文也不显示错误中文）。新增类型时往表里补一行即可。
 */
export const ENTITY_TYPE_ZH: Record<string, string> = {
  concept: '概念',
  person: '人物',
  organization: '组织',
  artifact: '人造物',
  content: '内容',
  UNKNOWN: '未分类',
  location: '地点',
  naturalobject: '自然物',
  method: '方法',
  event: '事件',
  group: '群组',
  creature: '生物',
  data: '数据',
  behavior: '行为',
  activity: '活动',
  disease: '疾病',
  program: '程序',
  industry: '行业',
  organism: '生物体',
  biologicalorganism: '生物体',
  regulation: '规章',
  occupation: '职业',
  naturalresource: '自然资源',
  medicalcondition: '医疗状况',
  meditationpractice: '冥想练习',
  gamingequipment: '游戏装备',
  biologicalstructure: '生物结构',
  species: '物种',
  naturalsubstance: '天然物质',
  molecule: '分子',
  policy: '政策',
  neuralpathway: '神经通路',
  capability: '能力',
  emotion: '情绪',
  scale: '尺度',
  economicactivity: '经济活动',
  practice: '实践',
  brainstructure: '脑结构',
  illness: '疾病',
  game: '游戏',
  other: '其他',
  neurotransmitter: '神经递质',
  chemicalcompound: '化合物',
  plant: '植物',
}

/** 类型中文名（未收录原样返回）；unknown 兜底走 UNKNOWN */
export function entityTypeZh(t: string | null | undefined): string {
  if (!t) return '未分类'
  const key = t === 'unknown' ? 'UNKNOWN' : t
  return ENTITY_TYPE_ZH[key] ?? t
}
