<script setup lang="ts">
import { toastState } from '../utils/toast'
</script>

<template>
  <div id="toast-wrap">
    <div v-for="item in toastState.items" :key="item.id" class="toast" :class="item.type">
      {{ item.text }}
    </div>
  </div>
</template>

<style scoped>
#toast-wrap {
  position: fixed;
  top: 18px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 300;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: center;
  pointer-events: none;
}

.toast {
  background: var(--brand-ink);
  color: #e8f2ea;
  padding: 10px 18px;
  border-radius: 8px;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.25);
  font-size: 13px;
  animation: toast-in 0.25s ease-out;
}

.toast.warn {
  background: #5c4310;
}

.toast.err {
  background: #571f16;
}

@keyframes toast-in {
  from {
    transform: translateY(-8px);
    opacity: 0;
  }
  to {
    transform: translateY(0);
    opacity: 1;
  }
}
</style>
