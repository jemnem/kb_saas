/**
 * 实体类型中文固化（走查用户反馈 #1 + 二次反馈泛化）：
 * 类型值来自引擎抽取，为英文小写复合词（43 种，如 concept/medicalcondition）。
 *
 * 泛化原则（2026-12-14 用户定稿）：类型是**跨书本共用的一套粗枚举**，
 * 不细到"神经递质/冥想练习"这种具体领域值——细值归入对应大类，
 * 归不进任何大类的（含 UNKNOWN 与未收录新值）一律落到「其他」。
 */
export const ENTITY_TYPE_ZH: Record<string, string> = {
  // 概念类：抽象概念、机制、理论、策略等
  concept: '概念',
  capability: '概念',
  emotion: '概念',
  scale: '概念',
  mechanism: '概念',
  category: '概念',
  technology: '概念',
  theory: '概念',
  // 人物 / 组织
  person: '人物',
  occupation: '人物',
  organization: '组织',
  group: '组织',
  // 地点 / 事件
  location: '地点',
  geo: '地点',
  event: '事件',
  // 方法 / 行为：方法、实践、活动、职业行为等
  method: '方法',
  practice: '方法',
  behavior: '方法',
  activity: '方法',
  economicactivity: '方法',
  meditationpractice: '方法',
  // 数据 / 内容
  data: '数据',
  content: '内容',
  // 人造物 / 自然物
  artifact: '人造物',
  product: '人造物',
  gamingequipment: '人造物',
  equipment: '人造物',
  naturalobject: '自然物',
  naturalsubstance: '自然物',
  naturalresource: '自然物',
  molecule: '自然物',
  chemicalcompound: '自然物',
  material: '自然物',
  // 生物
  creature: '生物',
  organism: '生物',
  biologicalorganism: '生物',
  species: '生物',
  plant: '生物',
  biologicalstructure: '生物',
  brainstructure: '生物',
  neuralpathway: '生物',
  neurotransmitter: '生物',
  // 健康
  disease: '健康',
  illness: '健康',
  medicalcondition: '健康',
  // 制度 / 行业 / 游戏
  policy: '制度',
  regulation: '制度',
  standard: '制度',
  industry: '行业',
  program: '程序',
  game: '娱乐',
}

/** 类型中文名：按泛化枚举归类；UNKNOWN 与未收录新值一律「其他」 */
export function entityTypeZh(t: string | null | undefined): string {
  if (!t || t === 'unknown' || t === 'UNKNOWN' || t === 'other') return '其他'
  return ENTITY_TYPE_ZH[t] ?? '其他'
}
