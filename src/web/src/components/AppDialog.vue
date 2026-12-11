<script setup lang="ts">
/** 模态对话框：与原型 .dialog-mask/.dialog 的视觉与动效一致 */
defineProps<{ open: boolean; title: string }>()
defineEmits<{ close: [] }>()
</script>

<template>
  <Teleport to="body">
    <div class="dialog-mask" :class="{ open }" @click.self="$emit('close')">
      <div class="dialog">
        <div class="dialog-head">{{ title }}</div>
        <div class="dialog-body">
          <slot />
        </div>
        <div class="dialog-foot">
          <slot name="foot" />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.dialog-mask {
  position: fixed;
  inset: 0;
  background: rgba(12, 27, 19, 0.45);
  display: none;
  align-items: center;
  justify-content: center;
  z-index: 200;
}

.dialog-mask.open {
  display: flex;
}

.dialog {
  width: 440px;
  max-width: calc(100vw - 40px);
  background: var(--surface);
  border-radius: 12px;
  box-shadow: 0 12px 40px rgba(12, 27, 19, 0.25);
  overflow: hidden;
  animation: pop 0.18s ease-out;
}

@keyframes pop {
  from {
    transform: scale(0.96);
    opacity: 0;
  }
  to {
    transform: scale(1);
    opacity: 1;
  }
}

.dialog-head {
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 16px;
  color: var(--ink);
}

.dialog-body {
  padding: 20px;
  color: var(--ink);
  font-size: 14px;
}

.dialog-foot {
  padding: 12px 20px;
  border-top: 1px solid var(--border);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
</style>
