/**
 * 界面状态：当前选中的知识库（文档管理/智能问答页都挂在某个知识库下）。
 */
import { defineStore } from 'pinia'
import type { KB } from '../api/kb'

export const useUiStore = defineStore('ui', {
  state: () => ({
    selectedKb: null as KB | null,
  }),
  actions: {
    setKb(kb: KB) {
      this.selectedKb = kb
    },
  },
})
