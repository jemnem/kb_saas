/**
 * 轻量 toast：与原型 #toast-wrap / .toast 的视觉与动效一致。
 * 类型：info（墨绿）、warn（土黄）、err（砖红）。
 */
import { reactive } from 'vue'

export interface ToastItem {
  id: number
  text: string
  type: 'info' | 'warn' | 'err'
}

export const toastState = reactive<{ items: ToastItem[] }>({ items: [] })

let seq = 0

export function toast(text: string, type: ToastItem['type'] = 'info'): void {
  const id = ++seq
  toastState.items.push({ id, text, type })
  setTimeout(() => {
    const idx = toastState.items.findIndex((t) => t.id === id)
    if (idx >= 0) toastState.items.splice(idx, 1)
  }, 3200)
}
