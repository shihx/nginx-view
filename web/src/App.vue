<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, AuthError } from './api'
import Overview from './views/Overview.vue'
import Sites from './views/Sites.vue'
import Certs from './views/Certs.vue'
import Logs from './views/Logs.vue'
import Settings from './views/Settings.vue'
import Login from './views/Login.vue'
import ConfirmModal from './components/ConfirmModal.vue'

const tabs = [
  {
    key: 'overview',
    label: '概览',
    hint: '实时流量、状态码分布与上游健康',
    comp: Overview,
    icon: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z'
  },
  {
    key: 'sites',
    label: '站点',
    hint: '虚拟主机、路由与上游，改动即时生效',
    comp: Sites,
    icon: 'M12 3a9 9 0 100 18 9 9 0 000-18zM3.5 9h17M3.5 15h17M12 3c2.6 2.6 2.6 15.4 0 18M12 3c-2.6 2.6-2.6 15.4 0 18'
  },
  {
    key: 'certs',
    label: '证书',
    hint: '上传 PEM 证书，按 SNI 自动匹配域名',
    comp: Certs,
    icon: 'M12 3l7 3v5.5c0 4.6-3 7.8-7 9.5-4-1.7-7-4.9-7-9.5V6zM9.2 12.2l2 2 3.6-3.9'
  },
  {
    key: 'logs',
    label: '日志',
    hint: '请求明细，支持按状态、域名、路径、耗时过滤',
    comp: Logs,
    icon: 'M4 6h16M4 12h16M4 18h10'
  },
  {
    key: 'settings',
    label: '设置',
    hint: '日志管道、健康检查与新站点默认参数',
    comp: Settings,
    icon: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4'
  }
]

const active = ref(
  tabs.some((t) => t.key === (window.location.hash || '').replace('#', ''))
    ? window.location.hash.replace('#', '')
    : 'overview'
)
const status = ref(null)
const metrics = ref(null)
const toast = ref('')
const auth = ref(null)
const ready = ref(false)
let timer = null

// 浅色 / 暗色：写 <html data-theme>，localStorage 记住选择
const THEME_KEY = 'nginxview-theme'
const theme = ref('dark')

function applyTheme(next) {
  theme.value = next === 'light' ? 'light' : 'dark'
  document.documentElement.setAttribute('data-theme', theme.value)
  try {
    window.localStorage.setItem(THEME_KEY, theme.value)
  } catch {
    /* 隐私模式下写不进去也照常用 */
  }
}

function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark')
}

try {
  const saved = window.localStorage.getItem(THEME_KEY)
  if (saved === 'light' || saved === 'dark') applyTheme(saved)
  else applyTheme('dark')
} catch {
  applyTheme('dark')
}

const needLogin = computed(() => !!auth.value && auth.value.auth_enabled !== false && !auth.value.authenticated)

async function checkAuth() {
  try {
    auth.value = await api.me()
  } catch {
    auth.value = { auth_enabled: true, authenticated: false }
  }
  ready.value = true
}

function startPoll() {
  stopPoll()
  poll()
  timer = window.setInterval(poll, 3000)
}

function stopPoll() {
  window.clearInterval(timer)
  timer = null
}

async function onLogin() {
  await checkAuth()
  startPoll()
}

async function logout() {
  try {
    await api.logout()
  } catch {
    /* 会话已经过期也照样退回登录页 */
  }
  stopPoll()
  status.value = null
  metrics.value = null
  await checkAuth()
}

watch(active, (v) => {
  if (window.location.hash !== '#' + v) window.history.replaceState(null, '', '#' + v)
})

window.addEventListener('hashchange', () => {
  const key = window.location.hash.replace('#', '')
  if (tabs.some((t) => t.key === key)) active.value = key
})

const current = computed(() => tabs.find((t) => t.key === active.value) || tabs[0])
const ports = computed(() => (status.value?.ports || []).join(', '))
const healthy = computed(() => {
  if (!status.value) return 0
  return (status.value.upstreams || 0) - (status.value.upstreams_down || 0)
})
const totalUp = computed(() => status.value?.upstreams || 0)
const rps = computed(() => metrics.value?.rps_10s ?? '—')

function notify(msg) {
  toast.value = msg
  window.clearTimeout(notify._t)
  notify._t = window.setTimeout(() => (toast.value = ''), 2600)
}

async function poll() {
  if (needLogin.value) return
  try {
    const [s, m] = await Promise.all([api.status(), api.metrics()])
    status.value = s
    metrics.value = m
  } catch (e) {
    if (e instanceof AuthError) {
      stopPoll()
      status.value = null
      metrics.value = null
      await checkAuth()
      return
    }
    status.value = null
  }
}

onMounted(async () => {
  await checkAuth()
  if (!needLogin.value) startPoll()
})
onUnmounted(() => stopPoll())
</script>

<template>
  <div v-if="!ready" class="boot">加载中…</div>
  <Login v-else-if="needLogin" :info="auth" @done="onLogin" />
  <div v-else class="shell">
    <aside class="sidebar">
      <div class="brand">
        <span class="dot"></span>
        <span>nginx<span class="accent">-view</span></span>
      </div>
      <nav>
        <button
          v-for="t in tabs"
          :key="t.key"
          class="nav-item"
          :class="{ active: active === t.key }"
          @click="active = t.key"
        >
          <span class="nav-ico">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
              <path :d="t.icon" />
            </svg>
          </span>
          {{ t.label }}
        </button>
      </nav>
      <div class="side-foot">
        <div>数据面监听</div>
        <div class="ports">{{ ports || '未启用' }}</div>
        <div class="side-user">
          <span class="mono">{{ auth?.username || '—' }}</span>
          <button v-if="auth?.auth_enabled !== false" class="link" type="button" @click="logout">退出</button>
        </div>
        <button class="theme-btn" type="button" :title="theme === 'dark' ? '切到浅色主题' : '切到暗色主题'" @click="toggleTheme">
          <svg v-if="theme === 'dark'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4" />
          </svg>
          <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
            <path d="M20 14.5A8.5 8.5 0 019.5 4a8.5 8.5 0 1010.5 10.5z" />
          </svg>
          主题
          <span class="state">{{ theme === 'dark' ? '暗色' : '浅色' }}</span>
        </button>
        <div>v0.1.0</div>
      </div>
    </aside>

    <main>
      <header class="topbar">
        <div>
          <h1>{{ current.label }}</h1>
          <p class="sub">{{ current.hint }}</p>
        </div>
        <div class="pills">
          <span class="pill" :class="status ? 'ok' : 'err'">{{ status ? '运行中' : '连接断开' }}</span>
          <span class="pill">端口 {{ ports || '—' }}</span>
          <span class="pill">{{ status?.sites ?? 0 }} 站点</span>
          <span class="pill" :class="totalUp - healthy ? 'warn' : ''">上游 {{ healthy }}/{{ totalUp }} 健康</span>
          <span class="pill mono">{{ rps }} rps</span>
        </div>
      </header>

      <section class="content">
        <component :is="current.comp" :key="active" @notify="notify" />
      </section>
    </main>

    <div v-if="toast" class="toast">{{ toast }}</div>
    <ConfirmModal />
  </div>
</template>
