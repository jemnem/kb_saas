<script setup lang="ts">
import { computed, onUnmounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { authApi } from '../api/auth'
import { useAuthStore } from '../stores/auth'
import { friendlyMessage } from '../utils/errors'
import { toast } from '../utils/toast'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const mode = ref<'login' | 'register' | 'forgot'>('login')
const loading = ref(false)
const remember = ref(true)
// 登录：邮箱+密码；注册：邮箱+验证码+昵称+密码（两步式，设计方案 D4）；
// 忘记密码（MVP5）：邮箱+验证码+新密码+确认新密码
const form = reactive({ email: '', code: '', username: '', password: '', new_password: '', confirm_password: '' })
const errors = reactive({ email: '', code: '', username: '', password: '', confirm_password: '' })

// 验证码 60s 倒计时：200 即启动；429/网络错误不启动。切换视图不重置，
// onUnmounted 统一清理，杜绝计时器叠加
const countdown = ref(0)
const sending = ref(false)
let timer: number | null = null

const _EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

// 会话过期被踢回（401 刷新也失败）时给出提示
const expired = computed(() => route.query.expired === '1')

function validateEmail(): boolean {
  errors.email = ''
  const email = form.email.trim()
  if (!email) {
    errors.email = '请输入邮箱'
  } else if (!_EMAIL_RE.test(email)) {
    errors.email = '邮箱格式不正确'
  }
  return !errors.email
}

function validate(): boolean {
  errors.email = ''
  errors.code = ''
  errors.username = ''
  errors.password = ''
  errors.confirm_password = ''
  const okEmail = validateEmail()
  if (mode.value === 'forgot') {
    const code = form.code.trim()
    if (!code) {
      errors.code = '请输入验证码'
    } else if (!/^\d{6}$/.test(code)) {
      errors.code = '验证码为 6 位数字'
    }
    if (!form.new_password) {
      errors.password = '请输入新密码'
    } else if (form.new_password.length < 8 || form.new_password.length > 64) {
      errors.password = '密码长度 8-64 位'
    }
    if (!form.confirm_password) {
      errors.confirm_password = '请再次输入新密码'
    } else if (form.confirm_password !== form.new_password) {
      errors.confirm_password = '两次输入的密码不一致'
    }
  } else if (mode.value === 'register') {
    const code = form.code.trim()
    if (!code) {
      errors.code = '请输入验证码'
    } else if (!/^\d{6}$/.test(code)) {
      errors.code = '验证码为 6 位数字'
    }
    if (!form.username.trim()) {
      errors.username = '请输入昵称'
    } else if (form.username.trim().length < 3 || form.username.trim().length > 32) {
      errors.username = '昵称长度 3-32 个字符'
    } else if (!/^[a-zA-Z0-9_-]+$/.test(form.username.trim())) {
      errors.username = '仅支持字母、数字、下划线和连字符'
    }
    if (!form.password) {
      errors.password = '请输入密码'
    } else if (form.password.length < 8 || form.password.length > 64) {
      errors.password = '密码长度 8-64 位'
    }
  } else if (!form.password) {
    errors.password = '请输入密码'
  }
  return okEmail && !errors.code && !errors.username && !errors.password && !errors.confirm_password
}

async function submit() {
  if (!validate()) return
  loading.value = true
  try {
    if (mode.value === 'login') {
      await auth.login(form.email.trim(), form.password)
      toast('登录成功。令牌存于内存 + Pinia store，刷新令牌走 HttpOnly Cookie——不落 localStorage。')
    } else if (mode.value === 'register') {
      await auth.register({
        email: form.email.trim(),
        code: form.code.trim(),
        username: form.username.trim(),
        password: form.password,
      })
      toast('注册成功，已自动登录并创建你的默认空间。')
    } else {
      await auth.resetPassword({
        email: form.email.trim(),
        code: form.code.trim(),
        new_password: form.new_password,
      })
      toast('密码已重置，已自动登录。原登录会话已在全部设备下线。')
    }
    router.push((route.query.redirect as string) ?? '/')
  } catch (err) {
    toast(friendlyMessage(err), 'err')
  } finally {
    loading.value = false
  }
}

async function sendCode() {
  // 前端预校验邮箱不过不发请求；倒计时期间按钮 disabled 防连点
  if (countdown.value > 0 || sending.value) return
  if (!validateEmail()) return
  sending.value = true
  try {
    if (mode.value === 'forgot') {
      await authApi.sendPasswordResetCode(form.email.trim())
    } else {
      await authApi.sendRegisterCode(form.email.trim())
    }
    countdown.value = 60
    timer = window.setInterval(() => {
      countdown.value--
      if (countdown.value <= 0 && timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }, 1000)
    toast(
      mode.value === 'forgot'
        ? '验证码已发送。若该邮箱已注册，验证码稍后送达（10 分钟内有效）。'
        : '验证码已发送，请查收邮件（10 分钟内有效）。若未收到，请确认邮箱是否已被注册。',
    )
  } catch (err) {
    // 429/网络错误：提示文案，不启动倒计时，按钮恢复可点
    toast(friendlyMessage(err), 'err')
  } finally {
    sending.value = false
  }
}

onUnmounted(() => {
  if (timer !== null) clearInterval(timer)
})

function switchMode() {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  clearFieldErrors()
}

function goForgot() {
  mode.value = 'forgot'
  clearFieldErrors()
}

function backToLogin() {
  mode.value = 'login'
  clearFieldErrors()
}

function clearFieldErrors() {
  errors.email = ''
  errors.code = ''
  errors.username = ''
  errors.password = ''
  errors.confirm_password = ''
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

    <!-- 右：登录卡（登录/注册双视图切换） -->
    <div class="login-panel">
      <form class="login-card" novalidate @submit.prevent="submit">
        <div v-if="mode !== 'forgot'" class="auth-tabs">
          <button type="button" class="auth-tab" :class="{ active: mode === 'login' }" @click="mode !== 'login' && switchMode()">登 录</button>
          <button type="button" class="auth-tab" :class="{ active: mode === 'register' }" @click="mode !== 'register' && switchMode()">注 册</button>
        </div>
        <div v-else class="auth-tabs">
          <button type="button" class="auth-tab active">忘记密码</button>
        </div>
        <h2>{{ mode === 'login' ? '欢迎回来' : mode === 'register' ? '创建账号' : '找回你的账号' }}</h2>
        <div class="sub">
          {{
            mode === 'login'
              ? '登录以进入你的知识库工作台'
              : mode === 'register'
                ? '邮箱验证码注册，自动创建你的默认空间'
                : '凭注册邮箱验证码重置密码，成功后自动登录'
          }}
        </div>

        <div v-if="expired" class="expired-banner">登录已失效，请重新登录</div>

        <div class="field" :class="{ invalid: errors.email }">
          <label>邮箱</label>
          <input
            v-model="form.email"
            class="input"
            type="email"
            placeholder="you@example.com"
            autocomplete="email"
            :maxlength="254"
          />
          <div class="err-msg">{{ errors.email }}</div>
        </div>

        <div v-if="mode === 'register' || mode === 'forgot'" class="field" :class="{ invalid: errors.code }">
          <label>验证码</label>
          <div class="code-row">
            <input
              v-model="form.code"
              class="input"
              placeholder="6 位数字"
              autocomplete="one-time-code"
              inputmode="numeric"
              :maxlength="6"
            />
            <button class="btn-ghost" type="button" :disabled="countdown > 0 || sending" @click="sendCode">
              {{ sending ? '发送中…' : countdown > 0 ? `${countdown}s 后重发` : '获取验证码' }}
            </button>
          </div>
          <div class="err-msg">{{ errors.code }}</div>
        </div>

        <div v-if="mode === 'register'" class="field" :class="{ invalid: errors.username }">
          <label>昵称</label>
          <input
            v-model="form.username"
            class="input"
            placeholder="怎么称呼你"
            autocomplete="nickname"
            :maxlength="32"
          />
          <div class="err-msg">{{ errors.username }}</div>
        </div>

        <div v-if="mode !== 'forgot'" class="field" :class="{ invalid: errors.password }">
          <label>密码</label>
          <input
            v-model="form.password"
            class="input"
            type="password"
            placeholder="••••••••"
            :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
            :maxlength="64"
          />
          <div class="err-msg">{{ errors.password }}</div>
        </div>

        <template v-if="mode === 'forgot'">
          <div class="field" :class="{ invalid: errors.password }">
            <label>新密码</label>
            <input
              v-model="form.new_password"
              class="input"
              type="password"
              placeholder="8-64 位"
              autocomplete="new-password"
              :maxlength="64"
            />
            <div class="err-msg">{{ errors.password }}</div>
          </div>
          <div class="field" :class="{ invalid: errors.confirm_password }">
            <label>确认新密码</label>
            <input
              v-model="form.confirm_password"
              class="input"
              type="password"
              placeholder="再输入一遍新密码"
              autocomplete="new-password"
              :maxlength="64"
            />
            <div class="err-msg">{{ errors.confirm_password }}</div>
          </div>
        </template>

        <div v-if="mode === 'login'" class="login-extra">
          <span class="remember">
            <span class="switch" :class="{ on: remember }" @click="remember = !remember"></span>
            记住我
          </span>
          <a href="javascript:void(0)" @click="goForgot">忘记密码？</a>
        </div>
        <div v-else class="login-extra-spacer"></div>

        <button class="btn-primary" type="submit" :disabled="loading">
          {{
            loading
              ? mode === 'login' ? '登录中…' : mode === 'register' ? '注册中…' : '重置中…'
              : mode === 'login' ? '登 录' : mode === 'register' ? '注 册并进入' : '重置密码并登录'
          }}
        </button>

        <div class="login-switch">
          <template v-if="mode === 'login'">还没有账号？</template>
          <template v-else-if="mode === 'register'">已有账号？</template>
          <template v-else>想起来了？</template>
          <a href="javascript:void(0)" @click="mode === 'forgot' ? backToLogin() : switchMode()">
            {{ mode === 'login' ? '立即注册' : mode === 'register' ? '去登录' : '返回登录' }}
          </a>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped src="./login.css"></style>
