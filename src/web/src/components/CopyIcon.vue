<script setup lang="ts">
/**
 * 行内复制图标按钮（开发者页 5 处复用）。
 *
 * - hover / 键盘聚焦时显示 CSS 提示气泡（原生 title 有约 1s 延迟，体验差）
 * - 点击成功：图标切换为 ✓ 1.4s + toast 反馈；气泡文案同步变「已复制」
 * - 颜色经 CSS 变量暴露（--copy-color / --copy-hover / --copy-hover-bg / --copy-ok），
 *   深色代码块上的实例由父级覆写变量，组件内不写死
 * - 剪贴板：优先 navigator.clipboard，权限拒绝 / 非安全上下文走 execCommand 兜底
 */
import { onBeforeUnmount, ref } from 'vue'
import { toast } from '../utils/toast'

const props = defineProps<{
  /** 要复制到剪贴板的完整文本 */
  text: string
  /** hover 提示文案（缺省「复制」） */
  tip?: string
  /** 复制成功的 toast 文案（缺省「已复制」） */
  msg?: string
  disabled?: boolean
}>()

const ok = ref(false)
let timer: number | null = null

async function copy() {
  if (props.disabled || !props.text) return
  await writeClipboard(props.text)
  ok.value = true
  toast(props.msg ?? '已复制')
  if (timer !== null) clearTimeout(timer)
  timer = window.setTimeout(() => (ok.value = false), 1400)
}

async function writeClipboard(text: string) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // 权限拒绝 / 非安全上下文 → 走 fallback
    }
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  document.execCommand('copy')
  document.body.removeChild(ta)
}

onBeforeUnmount(() => {
  if (timer !== null) clearTimeout(timer)
})
</script>

<template>
  <button
    type="button"
    class="copy-icon"
    :class="{ ok }"
    :disabled="disabled"
    :aria-label="tip ?? '复制'"
    @click="copy"
  >
    <svg v-if="!ok" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
      <rect x="9" y="9" width="12" height="12" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
    <svg v-else width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M20 6L9 17l-5-5" />
    </svg>
    <span class="copy-tip" role="tooltip">{{ ok ? '已复制' : (tip ?? '复制') }}</span>
  </button>
</template>

<style scoped>
.copy-icon {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border: none;
  background: none;
  border-radius: 6px;
  cursor: pointer;
  color: var(--copy-color, var(--muted));
  transition:
    color 0.12s,
    background 0.12s;
}

.copy-icon:hover {
  color: var(--copy-hover, var(--brand));
  background: var(--copy-hover-bg, var(--brand-soft));
}

.copy-icon:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 1px;
}

.copy-icon:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.copy-icon.ok {
  color: var(--copy-ok, var(--brand-deep));
}

/* 提示气泡：hover / 聚焦即现（无延迟），复制成功文案切换为「已复制」 */
.copy-tip {
  position: absolute;
  bottom: calc(100% + 6px);
  left: 50%;
  transform: translateX(-50%);
  background: #1f2a24;
  color: #fff;
  font-size: 11px;
  line-height: 1;
  padding: 5px 8px;
  border-radius: 5px;
  white-space: nowrap;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transition: opacity 0.12s;
  z-index: 30;
}

.copy-icon:hover .copy-tip,
.copy-icon:focus-visible .copy-tip {
  opacity: 1;
  visibility: visible;
}
</style>
