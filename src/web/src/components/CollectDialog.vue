<script lang="ts">
/** 一问一答轮次（来自服务端回读的消息，msg_created_at 为摘录引用定位） */
export interface CollectTurn {
  /** 该轮的会话内序号（第几轮，从 0 起） */
  turn: number
  user: { content: string; created_at: string }
  ai: { content: string; created_at: string } | null
}
</script>

<script setup lang="ts">
/**
 * 收藏弹窗（MVP2 交互定稿：弹窗式 + 默认全选）。
 * 勾选操作收敛在单一弹窗内；「完成收藏」直接落库（无预览步骤，路径最短）。
 * 内容引用由父组件构造（msg_created_at 来自服务端回读的消息），本组件只管勾选。
 */
import { computed, ref, watch } from 'vue'

const props = defineProps<{ open: boolean; turns: CollectTurn[] }>()
const emit = defineEmits<{ close: []; confirm: [selected: number[]] }>()

const selected = ref<number[]>([])

// 每次打开重置为默认全选（交互定稿：开弹窗 → 完成 = 2 次点击收藏全部）
watch(
  () => props.open,
  (v) => {
    if (v) selected.value = props.turns.map((t) => t.turn)
  },
)

function isSelected(turn: number): boolean {
  return selected.value.includes(turn)
}

function toggle(turn: number, checked: boolean) {
  if (checked) {
    if (!isSelected(turn)) selected.value = [...selected.value, turn]
  } else {
    selected.value = selected.value.filter((t) => t !== turn)
  }
}

function selectAll() {
  selected.value = props.turns.map((t) => t.turn)
}

function invert() {
  selected.value = props.turns
    .map((t) => t.turn)
    .filter((t) => !isSelected(t))
}

function preview(text: string, n: number): string {
  return text.length > n ? text.slice(0, n) + '…' : text
}

const count = computed(() => `${selected.value.length}`)

function confirm() {
  if (!selected.value.length) return // 0 轮在模板层就提示，不发出确认
  emit('confirm', [...selected.value].sort((a, b) => a - b))
}
</script>

<template>
  <Teleport to="body">
    <div class="dialog-mask" :class="{ open }" @click.self="$emit('close')">
      <div class="dialog collect-dialog">
        <div class="dialog-head">
          收藏对话
          <span class="dlg-tools">
            <button type="button" @click="selectAll">全选</button>
            <button type="button" @click="invert">反选</button>
          </span>
        </div>
        <div class="dialog-body">
          <div class="collect-hint">
            勾选需要收藏的一问一答轮次，点击「完成收藏」将以 Markdown 存入收藏夹。
          </div>
          <div class="cl-list">
            <label
              v-for="t in turns"
              :key="t.turn"
              class="cl-item"
              :class="{ on: isSelected(t.turn) }"
            >
              <input
                type="checkbox"
                :checked="isSelected(t.turn)"
                @change="toggle(t.turn, ($event.target as HTMLInputElement).checked)"
              />
              <div class="cl-body">
                <div class="cl-q">问：{{ preview(t.user.content, 60) }}</div>
                <div class="cl-a">答：{{ t.ai ? preview(t.ai.content, 110) : '（该轮 AI 回答尚未生成）' }}</div>
              </div>
            </label>
            <div v-if="turns.length === 0" class="cl-empty">该会话还没有可收藏的问答轮次</div>
          </div>
        </div>
        <div class="dialog-foot">
          <span class="cl-count">已选 {{ count }} 轮</span>
          <button class="btn btn-plain" @click="$emit('close')">取消</button>
          <button class="btn btn-primary" :disabled="!selected.length" @click="confirm">完成收藏</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.collect-dialog {
  width: 560px;
}

.dlg-tools {
  float: right;
  display: inline-flex;
  gap: 6px;
}
.dlg-tools button {
  border: 1px solid var(--border);
  background: var(--surface);
  border-radius: 6px;
  padding: 2px 10px;
  font-size: 12px;
  color: var(--ink);
  cursor: pointer;
  transition: all 0.15s;
}
.dlg-tools button:hover {
  border-color: var(--brand);
  color: var(--brand-deep);
  background: var(--brand-soft);
}

.collect-hint {
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 10px;
}

.cl-list {
  max-height: 380px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cl-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  cursor: pointer;
  transition: all 0.15s;
}
/* 选中行高亮描边（交互定稿：选中状态即时反馈） */
.cl-item.on {
  border-color: var(--brand-line);
  background: var(--brand-soft);
}
.cl-item input {
  width: 15px;
  height: 15px;
  accent-color: var(--brand);
  flex-shrink: 0;
  cursor: pointer;
}
.cl-body {
  min-width: 0;
  font-size: 13px;
  line-height: 1.6;
}
.cl-q {
  color: var(--ink);
}
.cl-a {
  color: var(--muted);
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.cl-empty {
  font-size: 12px;
  color: var(--muted);
  text-align: center;
  padding: 24px 0;
}

.cl-count {
  margin-right: auto;
  font-size: 12px;
  color: var(--muted);
}
.dialog-foot .btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
