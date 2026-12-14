<script setup lang="ts">
/**
 * 来源面板（MVP3 溯源 v4 收纳式，对照原型 .src-panel）：
 *
 * - 聊天区右缘滑入（340px），父组件 Chat.vue 控制 open 并配合避让布局
 * - 「文档 / 实体 / 关系」三组 tab + 计数；组为空显示空态（快速回答模式只有文档组）
 * - 条目行内展开：描述 + 来源片段（snippet 3 行截断，点击展开/收起）；
 *   实体/关系条目带「在图谱中查看」（父组件存面板状态 → 跳图谱）
 * - reveal(tab, key)：切到指定组、滚动定位到匹配条目并触发高亮脉冲
 *   （匹配键：文档组=chunk_id/file_path，实体=entity_name，关系=src→tgt）
 * - 关闭：× 按钮 / Esc（面板内容全部纯文本插值，不走 v-html）
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { Citations } from '../api/chat'
import { relKey, srcCounts, typeLabel, type SrcTab } from '../utils/citations'

const props = defineProps<{ open: boolean; citations: Citations | null }>()
const emit = defineEmits<{
  close: []
  /** 点「在图谱中查看」：name 供图谱 ?focus= 定位，key 供返回还原面板条目 */
  jump: [p: { tab: 'ent' | 'rel'; name: string; key: string }]
}>()

const tab = ref<SrcTab>('ent') // 与原型一致：无焦点打开时默认实体组
const bodyEl = ref<HTMLElement | null>(null)

const counts = computed(() => (props.citations ? srcCounts(props.citations) : { doc: 0, ent: 0, rel: 0 }))

/** 文档组条目：按 file_path 分组（同一文档的片段聚在一处），并列出关联实体 */
const docGroups = computed(() => {
  const c = props.citations
  if (!c) return []
  return [...new Set(c.chunks.map((x) => x.file_path))].map((fp) => {
    const chunks = c.chunks.filter((x) => x.file_path === fp)
    const entities = c.entities
      .filter((e) => chunks.some((ch) => ch.chunk_id === e.source_id))
      .map((e) => e.entity_name)
    return { file_path: fp, chunks, entities }
  })
})

// ---------- 行内展开状态（条目 exp / 片段 clamp），以 tab+key 记录 ----------

const expandedItems = ref(new Set<string>())
const expandedChunks = ref(new Set<string>())

function toggleItem(key: string) {
  const s = new Set(expandedItems.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  expandedItems.value = s
}

function toggleChunk(key: string) {
  const s = new Set(expandedChunks.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  expandedChunks.value = s
}

/** 实体/关系的来源片段：source_id 关联 chunks；找不到或片段为空时降级提示 */
function sourceOf(sourceId: string) {
  if (!sourceId || !props.citations) return null
  const ch = props.citations.chunks.find((x) => x.chunk_id === sourceId)
  return ch && ch.snippet ? ch : null
}

/** 条目在 DOM 上的定位键（reveal 用；文档条目组上为 file_path、片段上为 chunk_id） */
const ikeyOf = {
  doc: (g: { file_path: string }) => g.file_path,
  ent: (e: { entity_name: string }) => e.entity_name,
  rel: (r: { src: string; tgt: string }) => relKey(r),
}

/** 实体条目色点：按类型哈希色相（与 Graph.vue typeColor 同源的最小实现，固定神经元主题色） */
function typeColor(t: string): string {
  let h = 0
  for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) >>> 0
  return `hsl(${h % 360},62%,60%)`
}

function switchTab(t: SrcTab) {
  tab.value = t
}

// ---------- Esc 关闭 ----------

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.open) emit('close')
}

watch(
  () => props.open,
  (v) => {
    if (v) window.addEventListener('keydown', onKeydown)
    else window.removeEventListener('keydown', onKeydown)
  },
)

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

// ---------- reveal：切组 + 定位条目 + 高亮脉冲（父组件在锚点点击/还原时调用） ----------

async function reveal(t: SrcTab, key: string) {
  tab.value = t
  if (!key) return // 无焦点打开（chip 点击）：只切组，不定位
  await nextTick() // 等待切换后的组内容渲染
  const el = bodyEl.value?.querySelector<HTMLElement>(`[data-ikey="${CSS.escape(key)}"]`)
  if (!el) return
  // 先移除高亮再强制 reflow，让重复 reveal 同一条目也能重新触发脉冲动画
  el.classList.remove('hl')
  void el.offsetWidth
  el.classList.add('hl', 'exp')
  expandedItems.value = new Set([...expandedItems.value, key])
  window.setTimeout(() => el.scrollIntoView({ block: 'center', behavior: 'smooth' }), 180)
  window.setTimeout(() => el.classList.remove('hl'), 1400)
}

defineExpose({ reveal })
</script>

<template>
  <!-- 常驻容器（transform 滑入/滑出），open 由父组件控制 -->
  <aside class="src-panel" :class="{ open }" role="complementary" aria-label="回答依据来源面板">
    <div class="sp-head">
      <div class="sp-title">📎 依据来源</div>
      <button class="sp-close" type="button" title="收起 (Esc)" aria-label="收起来源面板" @click="emit('close')">×</button>
    </div>
    <div v-if="citations" class="sp-sub">
      本次回答共引用 {{ counts.doc }} 篇文档 · {{ counts.ent }} 个实体 · {{ counts.rel }} 条关系 —— 点击条目展开详情
    </div>
    <div v-if="citations" class="sp-tabs" role="tablist">
      <button
        v-for="t in (['doc', 'ent', 'rel'] as const)"
        :key="t"
        type="button"
        class="sp-tab"
        role="tab"
        :class="{ on: tab === t }"
        :aria-selected="tab === t"
        @click="switchTab(t)"
      >
        {{ t === 'doc' ? '📄' : t === 'ent' ? '◇' : '⇄' }}
        {{ t === 'doc' ? '文档' : t === 'ent' ? '实体' : '关系' }} ({{ counts[t] }})
      </button>
    </div>
    <div v-if="citations" ref="bodyEl" class="sp-body">
      <!-- 文档组：按 file_path 分组，行内展开关联实体与原文片段 -->
      <template v-if="tab === 'doc'">
        <div v-if="docGroups.length === 0" class="sp-empty">没有文档依据</div>
        <div
          v-for="g in docGroups"
          :key="g.file_path"
          class="sp-item"
          :data-ikey="ikeyOf.doc(g)"
          :class="{ exp: expandedItems.has(ikeyOf.doc(g)) }"
          @click="toggleItem(ikeyOf.doc(g))"
        >
          <div class="sp-row">
            <span class="sp-dot doc"></span>
            <span class="sp-name">📄 {{ g.file_path }}</span>
            <span class="sp-type">{{ g.chunks.length }} 个片段</span>
            <span class="sp-chev">▸</span>
          </div>
          <div class="sp-detail">
            <div v-if="g.entities.length" class="sp-desc">关联实体：{{ g.entities.join('、') }}</div>
            <div v-for="(ch, ci) in g.chunks" :key="ch.chunk_id || ci" class="sp-chunk" :data-ikey="ch.chunk_id">
              <div class="hd">{{ ch.file_path }}</div>
              <div
                v-if="ch.snippet"
                class="sn"
                :class="{ clamp: !expandedChunks.has(ikeyOf.doc(g) + '#' + ci) }"
                title="点击展开 / 收起原文"
                @click.stop="toggleChunk(ikeyOf.doc(g) + '#' + ci)"
              >{{ ch.snippet }}</div>
              <div v-else class="sp-empty">来源片段不在本次检索结果中</div>
            </div>
          </div>
        </div>
      </template>

      <!-- 实体组 -->
      <template v-else-if="tab === 'ent'">
        <div v-if="citations.entities.length === 0" class="sp-empty">本次检索没有返回实体</div>
        <div
          v-for="e in citations.entities"
          :key="e.entity_name"
          class="sp-item"
          :data-ikey="ikeyOf.ent(e)"
          :class="{ exp: expandedItems.has(ikeyOf.ent(e)) }"
          @click="toggleItem(ikeyOf.ent(e))"
        >
          <div class="sp-row">
            <span class="sp-dot" :style="{ background: typeColor(e.entity_type) }"></span>
            <span class="sp-name">{{ e.entity_name }}</span>
            <span class="sp-type">{{ typeLabel(e.entity_type) }}</span>
            <span class="sp-chev">▸</span>
          </div>
          <div class="sp-detail">
            <div class="sp-desc">{{ e.description || '暂无描述' }}</div>
            <div v-if="sourceOf(e.source_id)" class="sp-chunk">
              <div class="hd">📄 {{ sourceOf(e.source_id)!.file_path }}</div>
              <div
                class="sn"
                :class="{ clamp: !expandedChunks.has('ent#' + ikeyOf.ent(e)) }"
                title="点击展开 / 收起原文"
                @click.stop="toggleChunk('ent#' + ikeyOf.ent(e))"
              >{{ sourceOf(e.source_id)!.snippet }}</div>
            </div>
            <div v-else class="sp-empty">来源片段不在本次检索结果中</div>
            <button
              class="sp-jump"
              type="button"
              @click.stop="emit('jump', { tab: 'ent', name: e.entity_name, key: ikeyOf.ent(e) })"
            >⊕ 在图谱中查看</button>
          </div>
        </div>
      </template>

      <!-- 关系组 -->
      <template v-else>
        <div v-if="citations.relationships.length === 0" class="sp-empty">本次检索没有返回关系</div>
        <div
          v-for="r in citations.relationships"
          :key="ikeyOf.rel(r)"
          class="sp-item"
          :data-ikey="ikeyOf.rel(r)"
          :class="{ exp: expandedItems.has(ikeyOf.rel(r)) }"
          @click="toggleItem(ikeyOf.rel(r))"
        >
          <div class="sp-row">
            <span class="sp-dot rel"></span>
            <span class="sp-name">{{ r.src }} → {{ r.tgt }}</span>
            <span class="sp-type">{{ r.keywords }}</span>
            <span class="sp-chev">▸</span>
          </div>
          <div class="sp-detail">
            <div class="sp-desc">{{ r.description || '暂无说明' }}</div>
            <div v-if="sourceOf(r.source_id)" class="sp-chunk">
              <div class="hd">📄 {{ sourceOf(r.source_id)!.file_path }}</div>
              <div
                class="sn"
                :class="{ clamp: !expandedChunks.has('rel#' + ikeyOf.rel(r)) }"
                title="点击展开 / 收起原文"
                @click.stop="toggleChunk('rel#' + ikeyOf.rel(r))"
              >{{ sourceOf(r.source_id)!.snippet }}</div>
            </div>
            <div v-else class="sp-empty">来源片段不在本次检索结果中</div>
            <button
              class="sp-jump"
              type="button"
              @click.stop="emit('jump', { tab: 'rel', name: r.src, key: ikeyOf.rel(r) })"
            >⊕ 在图谱中查看</button>
          </div>
        </div>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.src-panel {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: 340px;
  background: var(--paper);
  border-left: 1px solid var(--border);
  box-shadow: -16px 0 40px rgba(15, 40, 25, 0.1);
  transform: translateX(105%);
  transition: transform 0.28s cubic-bezier(0.2, 0.8, 0.25, 1);
  display: flex;
  flex-direction: column;
  z-index: 50;
}
.src-panel.open {
  transform: none;
}
.sp-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 16px 10px;
  border-bottom: 1px solid var(--border);
}
.sp-title {
  font-weight: 700;
  font-size: 14px;
  flex: 1;
  font-family: var(--font-display);
}
.sp-close {
  cursor: pointer;
  color: var(--muted);
  font-size: 16px;
  padding: 2px 6px;
  border-radius: 6px;
  border: none;
  background: none;
  flex: none;
  line-height: 1;
}
.sp-close:hover {
  color: var(--text);
  background: var(--brand-soft);
}
.sp-sub {
  font-size: 11.5px;
  color: var(--muted);
  padding: 8px 16px;
  border-bottom: 1px dashed var(--border);
}
.sp-tabs {
  display: flex;
  gap: 4px;
  padding: 10px 16px 0;
}
.sp-tab {
  font-size: 12px;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid transparent;
  color: var(--muted);
  cursor: pointer;
  background: none;
}
.sp-tab:hover {
  color: var(--brand-deep);
}
.sp-tab.on {
  background: var(--brand-soft);
  border-color: var(--brand-line);
  color: var(--brand-deep);
  font-weight: 600;
}
.sp-body {
  flex: 1;
  overflow: auto;
  padding: 10px 16px 16px;
}
.sp-item {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.sp-item:hover {
  border-color: var(--brand-line);
}
.sp-item.hl {
  border-color: var(--brand);
  background: var(--brand-soft);
  animation: spPulse 1.2s ease-out;
}
@keyframes spPulse {
  0% {
    box-shadow: 0 0 0 0 rgba(14, 107, 67, 0.25);
  }
  100% {
    box-shadow: 0 0 0 12px rgba(14, 107, 67, 0);
  }
}
.sp-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sp-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}
.sp-dot.doc {
  background: #8aa3b8;
}
.sp-dot.rel {
  background: var(--brand);
}
.sp-name {
  font-weight: 600;
  font-size: 13px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sp-type {
  font-size: 10.5px;
  color: var(--muted);
  white-space: nowrap;
}
.sp-chev {
  color: var(--muted);
  font-size: 11px;
  transition: transform 0.2s;
  flex: none;
}
.sp-item.exp .sp-chev {
  transform: rotate(90deg);
}
.sp-detail {
  display: none;
  margin-top: 8px;
  border-top: 1px dashed var(--border);
  padding-top: 8px;
}
.sp-item.exp .sp-detail {
  display: block;
}
.sp-desc {
  font-size: 12.5px;
  line-height: 1.6;
}
.sp-chunk {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  margin-top: 8px;
  background: #fbfdfc;
}
.sp-chunk .hd {
  font-size: 11px;
  color: var(--muted);
  margin-bottom: 4px;
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sp-chunk .sn {
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  cursor: pointer;
  position: relative;
  overflow-wrap: anywhere;
}
.sp-chunk .sn.clamp {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.sp-chunk .sn.clamp::after {
  content: '… 展开原文';
  position: absolute;
  right: 0;
  bottom: 0;
  background: #fbfdfc;
  color: var(--brand);
  font-size: 11px;
  padding-left: 6px;
}
.sp-jump {
  margin-top: 8px;
  font-size: 12px;
  color: var(--brand-deep);
  cursor: pointer;
  display: inline-flex;
  gap: 5px;
  align-items: center;
  background: none;
  border: none;
  padding: 0;
}
.sp-jump:hover {
  text-decoration: underline;
}
.sp-empty {
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
  padding: 10px 0;
}
.sp-body > .sp-empty {
  padding: 24px 0;
}
</style>
