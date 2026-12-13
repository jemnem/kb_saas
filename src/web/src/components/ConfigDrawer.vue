<script setup lang="ts">
/**
 * 检索与回答设置抽屉 v2（MVP2 §3.5 方案 B + UX v2 定稿）：
 * - 立体卡片化：分组小签 + 选项卡片（左色柱/hover 抬升）+ 顶部渐变洗染
 * - 数值字段 = 档位药丸（快速选择）+「自定义」档（范围内任意整数，行内校验）
 * - 每个选项配 ⓘ tooltip：作用 + 不同选择的效果（文案见 queryConfig.OPT_TIPS）
 * - 自定义提示词：多行编辑框（≤500 字实时计数）+ 快捷指令 chips
 * - 底栏：当前组合 chip + 恢复默认；选择即时生效，作用于下一次提问
 * - 重排序为全局运维能力：未部署 rerank 模型，置灰提示（不可选）
 * 说明：卡片显式展开（不做通用循环）——8 张卡片字段形态各异（枚举/数值/
 * 文本），显式写法的可读性远高于循环 + 分支配置。
 */
import { computed, reactive } from 'vue'
import {
  BUDGET_LABEL,
  CHUNK_TOP_K_LABEL,
  configChip,
  HISTORY_OPTIONS,
  MODE_LABEL,
  OPT_TIPS,
  QO_RANGES,
  RESPONSE_LABEL,
  TOP_K_LABEL,
  DEFAULT_QUERY_CONFIG,
  type QueryConfig,
} from '../api/queryConfig'

const open = defineModel<boolean>('open', { default: false })
const cfg = defineModel<QueryConfig>('cfg', { required: true })

type NumField = 'history_turns' | 'top_k' | 'chunk_top_k' | 'max_total_tokens'
type StrField = 'mode' | 'response_type'

const customOpen = reactive<Record<NumField, boolean>>({
  history_turns: false, top_k: false, chunk_top_k: false, max_total_tokens: false,
})
const customInvalid = reactive<Record<NumField, boolean>>({
  history_turns: false, top_k: false, chunk_top_k: false, max_total_tokens: false,
})

function isOn(field: StrField | NumField, v: string | number): boolean {
  return (cfg.value as unknown as Record<string, string | number>)[field] === v
}

function isCustom(field: NumField): boolean {
  return typeof (cfg.value as unknown as Record<string, string | number>)[field] === 'number'
}

/** 档位 → 该档映射值（与后端档位常量镜像），作为自定义输入框的种子值 */
function seedCustomValue(field: NumField): number {
  const v = (cfg.value as unknown as Record<string, string | number>)[field]
  if (typeof v === 'number') return v
  const gearMap: Record<string, Record<string, number>> = {
    history_turns: {},
    top_k: { narrow: 30, standard: 60, wide: 100 },
    chunk_top_k: { few: 6, standard: 12, many: 24 },
    max_total_tokens: { lean: 3000, balanced: 30000, rich: 8000 },
  }
  return gearMap[field][String(v)] ?? DEFAULT_QUERY_CONFIG.history_turns
}

const customSeed = reactive<Record<NumField, number>>({
  history_turns: 5, top_k: 60, chunk_top_k: 12, max_total_tokens: 12000,
})

function pick(field: StrField | NumField, v: string | number) {
  if (v === 'custom') {
    const f = field as NumField
    customOpen[f] = true
    customSeed[f] = seedCustomValue(f)
    customInvalid[f] = false
    // 种子值立即生效（档位 → 等值切换），此后输入实时生效
    ;(cfg.value as unknown as Record<string, string | number>)[f] = customSeed[f]
    return
  }
  customOpen[field as NumField] = false
  customInvalid[field as NumField] = false
  ;(cfg.value as unknown as Record<string, string | number>)[field] = v
}

function onCustomInput(field: NumField, ev: Event) {
  const v = Number((ev.target as HTMLInputElement).value)
  const { min, max } = QO_RANGES[field]
  const ok = Number.isInteger(v) && v >= min && v <= max
  customInvalid[field] = !ok
  if (ok) {
    customSeed[field] = v
    ;(cfg.value as unknown as Record<string, string | number>)[field] = v
  }
}

const promptText = computed({
  get: () => cfg.value.user_prompt,
  set: (v: string) => { cfg.value.user_prompt = v.slice(0, 500) },
})
const PROMPT_CHIPS = ['用表格对比', '面向初学者', '给出原文出处']
function addPromptChip(text: string) {
  promptText.value = promptText.value ? `${promptText.value}；${text}` : text
}

const chipText = computed(() => configChip(cfg.value))

function close() {
  open.value = false
}

function reset() {
  cfg.value = { ...DEFAULT_QUERY_CONFIG, user_prompt: '' }
  ;(Object.keys(customOpen) as NumField[]).forEach(k => {
    customOpen[k] = false
    customInvalid[k] = false
  })
}
</script>

<template>
  <Teleport to="body">
    <div class="drawer-mask" :class="{ open }" @click="close"></div>
    <aside class="drawer" :class="{ open }" aria-label="检索与回答设置抽屉">
      <div class="drawer-head">
        <span class="dw-title">检索与回答设置<small>仅作用于下一次提问 · 不保存偏好</small></span>
        <button class="drawer-close" aria-label="关闭设置抽屉" @click="close">×</button>
      </div>
      <div class="drawer-body">
        <div class="qo-group"><span class="g-tag">常用</span><span class="g-line"></span></div>

        <!-- 检索范围（枚举） -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">检索范围</span><span class="eng">mode · 枚举</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.mode.title }}</b><span class="fx">{{ OPT_TIPS.mode.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="(label, v) in MODE_LABEL" :key="v" type="button"
                    class="seg" :class="{ on: isOn('mode', v) }" @click="pick('mode', v)">{{ label }}</button>
          </div>
        </div>

        <!-- 回答格式（枚举） -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">回答格式</span><span class="eng">response_type · 枚举</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.response_type.title }}</b><span class="fx">{{ OPT_TIPS.response_type.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="(label, v) in RESPONSE_LABEL" :key="v" type="button"
                    class="seg" :class="{ on: isOn('response_type', v) }" @click="pick('response_type', v)">{{ label }}</button>
          </div>
        </div>

        <!-- 上下文记忆（数值可自定义） -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">上下文记忆</span><span class="eng">history_turns</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.history_turns.title }}</b><span class="fx">{{ OPT_TIPS.history_turns.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="o in HISTORY_OPTIONS" :key="o.v" type="button"
                    class="seg" :class="{ on: isOn('history_turns', o.v) }" @click="pick('history_turns', o.v)">{{ o.label }}</button>
            <button type="button" class="seg custom" :class="{ on: isCustom('history_turns') }" @click="pick('history_turns', 'custom')">自定义</button>
          </div>
          <div v-if="customOpen.history_turns" class="custom-row">
            <input type="number" :min="QO_RANGES.history_turns.min" :max="QO_RANGES.history_turns.max"
                   v-model.number="customSeed.history_turns" :class="{ invalid: customInvalid.history_turns }"
                   aria-label="自定义记忆轮数" @input="onCustomInput('history_turns', $event)" />
            <span class="range">范围 {{ QO_RANGES.history_turns.min }}–{{ QO_RANGES.history_turns.max }} · 整数</span>
            <span v-if="customInvalid.history_turns" class="err">超出范围</span>
          </div>
        </div>

        <!-- 自定义提示词（多行编辑框） -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">自定义提示词</span><span class="eng">user_prompt</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.user_prompt.title }}</b><span class="fx">{{ OPT_TIPS.user_prompt.body }}</span></span></span>
          </div>
          <div class="prompt-area">
            <textarea v-model="promptText" maxlength="500"
                      placeholder="给模型的附加指令，例如：&#10;• 用表格对比两个方案&#10;• 面向初学者，避免术语"></textarea>
            <span class="cnt">{{ promptText.length }} / 500</span>
          </div>
          <div class="prompt-chips">
            <button v-for="c in PROMPT_CHIPS" :key="c" type="button" class="p-chip" @click="addPromptChip(c)">{{ c }}</button>
          </div>
        </div>

        <div class="qo-group"><span class="g-tag">高级 · 档位 + 自定义</span><span class="g-line"></span></div>

        <!-- 检索广度 -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">检索广度</span><span class="eng">top_k</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.top_k.title }}</b><span class="fx">{{ OPT_TIPS.top_k.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="(label, v) in TOP_K_LABEL" :key="v" type="button"
                    class="seg" :class="{ on: isOn('top_k', v) }" @click="pick('top_k', v)">{{ label }}</button>
            <button type="button" class="seg custom" :class="{ on: isCustom('top_k') }" @click="pick('top_k', 'custom')">自定义</button>
          </div>
          <div v-if="customOpen.top_k" class="custom-row">
            <input type="number" :min="QO_RANGES.top_k.min" :max="QO_RANGES.top_k.max"
                   v-model.number="customSeed.top_k" :class="{ invalid: customInvalid.top_k }"
                   aria-label="自定义检索广度" @input="onCustomInput('top_k', $event)" />
            <span class="range">范围 {{ QO_RANGES.top_k.min }}–{{ QO_RANGES.top_k.max }}</span>
            <span v-if="customInvalid.top_k" class="err">超出范围</span>
          </div>
        </div>

        <!-- 引用密度 -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">引用密度</span><span class="eng">chunk_top_k</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.chunk_top_k.title }}</b><span class="fx">{{ OPT_TIPS.chunk_top_k.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="(label, v) in CHUNK_TOP_K_LABEL" :key="v" type="button"
                    class="seg" :class="{ on: isOn('chunk_top_k', v) }" @click="pick('chunk_top_k', v)">{{ label }}</button>
            <button type="button" class="seg custom" :class="{ on: isCustom('chunk_top_k') }" @click="pick('chunk_top_k', 'custom')">自定义</button>
          </div>
          <div v-if="customOpen.chunk_top_k" class="custom-row">
            <input type="number" :min="QO_RANGES.chunk_top_k.min" :max="QO_RANGES.chunk_top_k.max"
                   v-model.number="customSeed.chunk_top_k" :class="{ invalid: customInvalid.chunk_top_k }"
                   aria-label="自定义引用密度" @input="onCustomInput('chunk_top_k', $event)" />
            <span class="range">范围 {{ QO_RANGES.chunk_top_k.min }}–{{ QO_RANGES.chunk_top_k.max }}</span>
            <span v-if="customInvalid.chunk_top_k" class="err">超出范围</span>
          </div>
        </div>

        <!-- 回答预算 -->
        <div class="opt-card">
          <div class="opt-head">
            <span class="lb">回答预算</span><span class="eng">max_total_tokens</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.max_total_tokens.title }}</b><span class="fx">{{ OPT_TIPS.max_total_tokens.body }}</span></span></span>
          </div>
          <div class="segs">
            <button v-for="(label, v) in BUDGET_LABEL" :key="v" type="button"
                    class="seg" :class="{ on: isOn('max_total_tokens', v) }" @click="pick('max_total_tokens', v)">{{ label }}</button>
            <button type="button" class="seg custom" :class="{ on: isCustom('max_total_tokens') }" @click="pick('max_total_tokens', 'custom')">自定义</button>
          </div>
          <div v-if="customOpen.max_total_tokens" class="custom-row">
            <input type="number" :min="QO_RANGES.max_total_tokens.min" :max="QO_RANGES.max_total_tokens.max"
                   v-model.number="customSeed.max_total_tokens" :class="{ invalid: customInvalid.max_total_tokens }"
                   aria-label="自定义回答预算" @input="onCustomInput('max_total_tokens', $event)" />
            <span class="range">范围 {{ QO_RANGES.max_total_tokens.min }}–{{ QO_RANGES.max_total_tokens.max }}</span>
            <span v-if="customInvalid.max_total_tokens" class="err">超出范围</span>
          </div>
        </div>

        <!-- 重排序（全局运维能力，未部署置灰） -->
        <div class="opt-card disabled">
          <div class="opt-head">
            <span class="lb">重排序</span><span class="eng">rerank</span>
            <span class="tip">ⓘ<span class="tipbox"><b>{{ OPT_TIPS.rerank.title }}</b><span class="fx">{{ OPT_TIPS.rerank.body }}</span></span></span>
          </div>
          <div class="segs"><button type="button" class="seg" disabled>未部署 · 不可用</button></div>
        </div>
      </div>
      <div class="drawer-foot">
        <span class="cur">{{ chipText }}</span>
        <button class="btn btn-plain" @click="reset">恢复默认</button>
        <button class="btn btn-primary" @click="close">完成</button>
      </div>
    </aside>
  </Teleport>
</template>

<style scoped>
.drawer-mask {
  position: fixed;
  inset: 0;
  background: rgba(12, 27, 19, 0.35);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.2s;
  z-index: 210;
}
.drawer-mask.open {
  opacity: 1;
  pointer-events: auto;
}
/* 抽屉浮层：不改 chat 布局高度（Stage 4 常见坑） */
.drawer {
  position: fixed;
  top: 0;
  right: -380px;
  width: 380px;
  max-width: calc(100vw - 20px);
  height: 100vh;
  background: var(--surface);
  border-left: 1px solid var(--border);
  box-shadow: -16px 0 44px rgba(12, 27, 19, 0.28);
  transition: right 0.22s ease-out;
  z-index: 211;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.drawer::before {
  /* 顶部淡绿渐变洗染：氛围层（立体感 v2） */
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 220px;
  pointer-events: none;
  background: linear-gradient(180deg, rgba(14, 107, 67, 0.08), rgba(14, 107, 67, 0.02) 70%, transparent);
}
.drawer.open {
  right: 0;
}
.drawer-head {
  position: relative;
  padding: 16px 20px 12px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: rgba(255, 253, 247, 0.6);
  backdrop-filter: blur(4px);
}
.dw-title {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 16px;
  color: var(--ink);
}
.dw-title small {
  display: block;
  font-family: var(--font-body);
  font-weight: 400;
  font-size: 11px;
  color: var(--muted);
  margin-top: 3px;
}
.drawer-close {
  border: none;
  background: none;
  font-size: 20px;
  color: var(--muted);
  cursor: pointer;
  line-height: 1;
  padding: 2px 6px;
  border-radius: 6px;
}
.drawer-close:hover {
  color: var(--ink);
  background: var(--brand-soft);
}
.drawer-body {
  flex: 1;
  overflow: auto;
  padding: 16px 18px 8px;
  position: relative;
}
.qo-group {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 18px 0 10px;
}
.qo-group:first-child {
  margin-top: 0;
}
.qo-group .g-tag {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--brand-deep);
  background: var(--brand-soft);
  border: 1px solid var(--brand-line);
  padding: 2px 10px;
  border-radius: 999px;
  letter-spacing: 1px;
}
.qo-group .g-line {
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, var(--brand-line), transparent);
}
/* 选项立体卡片（UX v2） */
.opt-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px 14px 13px;
  margin-bottom: 10px;
  position: relative;
  box-shadow: 0 1px 4px rgba(29, 42, 34, 0.06);
  transition: box-shadow 0.18s, border-color 0.18s;
}
.opt-card::before {
  content: '';
  position: absolute;
  left: 0;
  top: 12px;
  bottom: 12px;
  width: 3px;
  border-radius: 3px;
  background: var(--brand-line);
  transition: background 0.18s;
}
.opt-card:hover {
  border-color: var(--brand-line);
  box-shadow: 0 4px 14px rgba(14, 107, 67, 0.12);
}
.opt-card:hover::before {
  background: var(--brand);
}
.opt-card.disabled {
  opacity: 0.62;
}
.opt-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 9px;
}
.opt-head .lb {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.opt-head .eng {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--muted);
  background: rgba(29, 42, 34, 0.06);
  padding: 1px 6px;
  border-radius: 4px;
}
/* ⓘ tooltip：hover 深底反白 */
.tip {
  position: relative;
  margin-left: auto;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  border: 1px solid var(--brand-line);
  color: var(--brand-deep);
  font-size: 10px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: help;
  flex-shrink: 0;
  font-family: var(--font-mono);
  background: var(--brand-soft);
}
.tip .tipbox {
  position: absolute;
  right: -8px;
  top: 24px;
  width: 252px;
  z-index: 60;
  background: var(--brand-ink);
  color: #dcebe0;
  font-size: 11.5px;
  line-height: 1.75;
  font-weight: 400;
  border-radius: 10px;
  padding: 11px 13px;
  box-shadow: 0 10px 30px rgba(12, 27, 19, 0.35);
  opacity: 0;
  visibility: hidden;
  transform: translateY(-4px);
  transition: all 0.16s ease-out;
  text-align: left;
  pointer-events: none;
}
.tip .tipbox::before {
  content: '';
  position: absolute;
  top: -5px;
  right: 12px;
  width: 9px;
  height: 9px;
  background: var(--brand-ink);
  transform: rotate(45deg);
}
.tip:hover .tipbox {
  opacity: 1;
  visibility: visible;
  transform: translateY(0);
}
.tip .tipbox b {
  color: #8fe3b4;
  display: block;
  margin-bottom: 3px;
  font-family: var(--font-display);
  font-size: 12px;
}
.tip .tipbox .fx {
  display: block;
  color: #a9c7b1;
}
/* 档位药丸（选中态渐变浮雕） */
.segs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.seg {
  position: relative;
  border: 1px solid var(--border);
  background: var(--surface);
  border-radius: 999px;
  padding: 5px 13px;
  font-size: 12.5px;
  color: var(--muted);
  cursor: pointer;
  transition: all 0.15s;
  user-select: none;
}
.seg:hover:not(:disabled) {
  border-color: var(--brand-line);
  color: var(--brand-deep);
}
.seg.on {
  background: linear-gradient(180deg, var(--brand), var(--brand-deep));
  border-color: var(--brand-deep);
  color: #fff;
  font-weight: 600;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25), 0 2px 8px rgba(14, 107, 67, 0.3);
}
.seg.custom {
  border-style: dashed;
}
.seg.custom.on {
  border-style: solid;
}
.seg:disabled {
  cursor: not-allowed;
  background: var(--paper);
}
/* 自定义数值展开区 */
.custom-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
  padding: 10px 12px;
  background: var(--brand-soft);
  border: 1px dashed var(--brand-line);
  border-radius: 10px;
}
.custom-row input {
  width: 84px;
  border: 1px solid var(--brand-line);
  border-radius: 8px;
  padding: 5px 8px;
  font-family: var(--font-mono);
  font-size: 13px;
  color: var(--ink);
  background: var(--surface);
  outline: none;
  text-align: center;
}
.custom-row input:focus {
  border-color: var(--brand);
  box-shadow: 0 0 0 3px rgba(14, 107, 67, 0.12);
}
.custom-row input.invalid {
  border-color: var(--danger);
}
.custom-row .range {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--muted);
}
.custom-row .err {
  color: var(--danger);
  font-size: 11px;
}
/* 自定义提示词编辑框 */
.prompt-area {
  position: relative;
}
.prompt-area textarea {
  width: 100%;
  min-height: 74px;
  max-height: 140px;
  resize: vertical;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--paper);
  font-family: var(--font-body);
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink);
  padding: 10px 12px 22px;
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.prompt-area textarea:focus {
  border-color: var(--brand);
  box-shadow: 0 0 0 3px rgba(14, 107, 67, 0.12);
  background: var(--surface);
}
.prompt-area .cnt {
  position: absolute;
  right: 10px;
  bottom: 8px;
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--muted);
}
.prompt-chips {
  display: flex;
  gap: 6px;
  margin-top: 8px;
  flex-wrap: wrap;
}
.p-chip {
  font-size: 11px;
  color: var(--brand-deep);
  background: var(--brand-soft);
  border: 1px dashed var(--brand-line);
  border-radius: 999px;
  padding: 3px 10px;
  cursor: pointer;
  transition: all 0.15s;
}
.p-chip:hover {
  background: var(--brand);
  color: #fff;
  border-style: solid;
}
.drawer-foot {
  padding: 12px 18px;
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 10px;
  background: rgba(255, 253, 247, 0.85);
  backdrop-filter: blur(4px);
}
.drawer-foot .cur {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--brand-deep);
  background: var(--brand-soft);
  border: 1px solid var(--brand-line);
  border-radius: 999px;
  padding: 4px 10px;
  margin-right: auto;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 190px;
}
</style>
