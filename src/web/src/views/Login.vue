<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const mode = ref<'login' | 'register'>('login')
const loading = ref(false)
const remember = ref(true)
const form = reactive({ username: '', password: '' })
const errors = reactive({ username: '', password: '' })

// 会话过期被踢回（401 刷新也失败）时给出提示
const expired = computed(() => route.query.expired === '1')

function validate(): boolean {
  errors.username = ''
  errors.password = ''
  if (!form.username.trim()) {
    errors.username = '请输入用户名'
  } else if (mode.value === 'register') {
    if (form.username.length < 3 || form.username.length > 32) {
      errors.username = '用户名长度 3-32 个字符'
    } else if (!/^[a-zA-Z0-9_-]+$/.test(form.username)) {
      errors.username = '仅支持字母、数字、下划线和连字符'
    }
  }
  if (!form.password) {
    errors.password = '请输入密码'
  } else if (mode.value === 'register' && form.password.length < 8) {
    errors.password = '密码至少 8 位'
  }
  return !errors.username && !errors.password
}

async function submit() {
  if (!validate()) return
  loading.value = true
  try {
    if (mode.value === 'login') {
      await auth.login(form.username, form.password)
      toast('登录成功。令牌存于内存 + Pinia store，刷新令牌走 HttpOnly Cookie——不落 localStorage。')
    } else {
      await auth.register(form.username, form.password)
      toast('注册成功，已为你创建默认空间。')
    }
    router.push((route.query.redirect as string) ?? '/')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    loading.value = false
  }
}

function switchMode() {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  errors.username = ''
  errors.password = ''
}

function forgotPassword() {
  toast('MVP 暂未开放找回密码，请重新注册账号或联系管理员', 'warn')
}
</script>

<template>
  <div class="login-wrap">
    <!-- 左：品牌区 -->
    <div class="login-brand">
      <div class="login-mark">
        <div class="logo">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#3fd08c" stroke-width="1.8"><path d="M4 5a2 2 0 0 1 2-2h13v18H6a2 2 0 0 1-2-2V5z" /><path d="M4 15h15" /><path d="M8 7h7M8 10h7" /></svg>
        </div>
        知库 · kb-saas
      </div>
      <h1>把散落的知识，<br />变成<em>可问答</em>的资产。</h1>
      <p>多租户知识库 SaaS。上传文档，等待引擎解析入图，然后在对话框里用自然语言提问——答案带引用，逐字而来。</p>
    </div>

    <!-- 右：登录卡 -->
    <div class="login-panel">
      <form class="login-card" novalidate @submit.prevent="submit">        <h2>{{ mode === 'login' ? '欢迎回来' : '创建账号' }}</h2>
        <div class="sub">
          {{ mode === 'login' ? '登录以进入你的知识库工作台' : '注册即自动创建你的默认空间' }}
        </div>

        <div v-if="expired" class="expired-banner">登录已失效，请重新登录</div>

        <div class="field" :class="{ invalid: errors.username }">
          <label>用户名</label>
          <input
            v-model="form.username"
            class="input"
            placeholder="admin"
            autocomplete="username"
            :maxlength="32"
          />
          <div class="err-msg">{{ errors.username }}</div>
        </div>

        <div class="field" :class="{ invalid: errors.password }">
          <label>密码</label>
          <input
            v-model="form.password"
            class="input"
            type="password"
            placeholder="••••••••"
            autocomplete="current-password"
            :maxlength="64"
          />
          <div class="err-msg">{{ errors.password }}</div>
        </div>

        <div class="login-extra">
          <span class="remember">
            <span class="switch" :class="{ on: remember }" @click="remember = !remember"></span>
            记住我
          </span>
          <a href="javascript:void(0)" @click="forgotPassword">忘记密码？</a>
        </div>

        <button class="btn-primary" type="submit" :disabled="loading">
          {{ loading ? '登录中…' : mode === 'login' ? '登 录' : '注 册' }}
        </button>

        <div class="login-switch">
          <template v-if="mode === 'login'">还没有账号？</template>
          <template v-else>已有账号？</template>
          <a href="javascript:void(0)" @click="switchMode">
            {{ mode === 'login' ? '立即注册' : '去登录' }}
          </a>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped src="./login.css"></style>
