<script setup>
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../api'
import { confirmDialog } from '../confirm'

const emit = defineEmits(['notify'])
const busy = ref(false)
const runtime = ref(null)
const queue = reactive({ written: 0, dropped: 0, queued: 0, rows: 0, db_bytes: 0, oldest: null, newest: null })

const MB = 1048576
const form = reactive({
  log_enabled: true,
  log_sample: 1,
  retain_days: 7,
  log_batch: 200,
  log_flush_ms: 1000,
  health_enabled: true,
  health_interval: 5,
  probe_timeout: 3,
  body_limit_mb: 0,
  default_connect_timeout: 5,
  default_read_timeout: 60,
  default_access_log: true,
  session_hours: 12
})
const pwd = reactive({ old: '', next: '', confirm: '' })
const pwdBusy = ref(false)
let timer = null

async function load() {
  try {
    const s = await api.settings()
    form.log_enabled = !!s.log_enabled
    form.log_sample = Number(s.log_sample ?? 1)
    form.retain_days = Number(s.retain_days ?? 7)
    form.log_batch = Number(s.log_batch ?? 200)
    form.log_flush_ms = Number(s.log_flush_ms ?? 1000)
    form.health_enabled = !!s.health_enabled
    form.health_interval = Number(s.health_interval ?? 5)
    form.probe_timeout = Number(s.probe_timeout ?? 3)
    form.body_limit_mb = Number(s.default_client_max_body_size ?? 0) / MB
    form.default_connect_timeout = Number(s.default_connect_timeout ?? 5)
    form.default_read_timeout = Number(s.default_read_timeout ?? 60)
    form.default_access_log = !!s.default_access_log
    form.session_hours = Number(s.session_hours ?? 12)
    runtime.value = s.runtime
    Object.assign(queue, s.queue || {})
  } catch (e) {
    emit('notify', '加载设置失败：' + e.message)
  }
}

async function save() {
  busy.value = true
  try {
    await api.saveSettings({
      log_enabled: !!form.log_enabled,
      log_sample: clamp(form.log_sample, 0, 1),
      retain_days: clamp(form.retain_days, 0, 3650),
      log_batch: clamp(form.log_batch, 1, 5000),
      log_flush_ms: clamp(form.log_flush_ms, 50, 60000),
      health_enabled: !!form.health_enabled,
      health_interval: clamp(form.health_interval, 1, 600),
      probe_timeout: clamp(form.probe_timeout, 0.2, 60),
      default_client_max_body_size: Math.round(Math.max(0, Number(form.body_limit_mb) || 0) * MB),
      default_connect_timeout: clamp(form.default_connect_timeout, 0.1, 300),
      default_read_timeout: clamp(form.default_read_timeout, 0.1, 3600),
      default_access_log: !!form.default_access_log,
      session_hours: clamp(form.session_hours, 0.02, 720)
    })
    emit('notify', '设置已保存，立即生效')
    await load()
  } catch (e) {
    emit('notify', '保存失败：' + e.message)
  } finally {
    busy.value = false
  }
}

async function changePassword() {
  if (!pwd.old || !pwd.next) {
    emit('notify', '请填写原密码和新密码')
    return
  }
  if (pwd.next.length < 8) {
    emit('notify', '新密码至少 8 位')
    return
  }
  if (pwd.next !== pwd.confirm) {
    emit('notify', '两次输入的新密码不一致')
    return
  }
  pwdBusy.value = true
  try {
    await api.changePassword({ old_password: pwd.old, new_password: pwd.next })
    pwd.old = ''
    pwd.next = ''
    pwd.confirm = ''
    emit('notify', '密码已更新，其它设备上的会话已失效')
  } catch (e) {
    emit('notify', '改密码失败：' + e.message)
  } finally {
    pwdBusy.value = false
  }
}

async function clearLogs() {
  if (!(await confirmDialog('清空全部访问日志？此操作不可撤销，指标不会被清空。', { title: '清空日志', okText: '清空' }))) return
  try {
    await api.clearLogs()
    emit('notify', '访问日志已清空')
    await load()
  } catch (e) {
    emit('notify', '清空失败：' + e.message)
  }
}

function clamp(v, lo, hi) {
  const n = Number(v)
  if (Number.isNaN(n)) return lo
  return Math.max(lo, Math.min(hi, n))
}

function bytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return v + ' B'
  const unit = ['KB', 'MB', 'GB', 'TB']
  let x = v / 1024
  let i = 0
  while (x >= 1024 && i < unit.length - 1) {
    x /= 1024
    i++
  }
  return (x < 10 ? x.toFixed(1) : Math.round(x)) + ' ' + unit[i]
}

function uptime(s) {
  if (s === undefined || s === null) return '—'
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 5000)
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <div class="grid c2" style="align-items: start">
    <div style="display: flex; flex-direction: column; gap: 16px">
      <div class="card">
        <div class="card-head">
          <h3>访问日志</h3>
          <span class="hint">异步队列 + 批量落库</span>
        </div>
        <label class="check" style="margin-bottom: 14px">
          <input v-model="form.log_enabled" type="checkbox" />
          记录访问日志（关掉后只在内存里统计指标）
        </label>
        <div class="field">
          <label>采样率：{{ Number(form.log_sample).toFixed(2) }}</label>
          <input v-model.number="form.log_sample" type="range" min="0" max="1" step="0.05" style="width: 100%; max-width: 340px; accent-color: var(--accent)" />
          <span class="tip">1.0 记录全部；高流量下可降到 0.1，指标仍然精确，只丢明细。</span>
        </div>
        <div class="row">
          <div class="field">
            <label>批量大小（条）</label>
            <input v-model.number="form.log_batch" type="number" min="1" max="5000" class="input" />
            <span class="tip">每次事务写多少条，越大越省 IO，越大越占内存。</span>
          </div>
          <div class="field">
            <label>刷盘间隔（毫秒）</label>
            <input v-model.number="form.log_flush_ms" type="number" min="50" step="50" class="input" />
            <span class="tip">凑不满一批时最多等这么久就写一次。</span>
          </div>
          <div class="field">
            <label>保留天数</label>
            <input v-model.number="form.retain_days" type="number" min="0" max="3650" class="input" />
            <span class="tip">0 = 不自动清理。</span>
          </div>
        </div>
        <span class="hint-line" style="margin: 0; display: block">
          已写入 {{ queue.written }} 条 · 队列 {{ queue.queued }} · 丢弃 {{ queue.dropped }} 条
        </span>
        <p v-if="queue.dropped" class="hint-line" style="margin-top: 10px; color: var(--warn)">
          出现丢弃说明落库跟不上流量：调小采样率、加大批量，或换更快的磁盘。
        </p>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>数据维护</h3>
          <span class="hint">{{ (queue.rows ?? 0).toLocaleString() }} 条 · {{ bytes(queue.db_bytes) }}</span>
        </div>
        <dl class="kv" style="margin-bottom: 16px">
          <dt>最早一条</dt>
          <dd>{{ queue.oldest ? String(queue.oldest).replace('T', ' ').slice(0, 19) : '—' }}</dd>
          <dt>最新一条</dt>
          <dd>{{ queue.newest ? String(queue.newest).replace('T', ' ').slice(0, 19) : '—' }}</dd>
          <dt>数据库文件</dt>
          <dd>{{ runtime?.db ?? '—' }}</dd>
        </dl>
        <div style="display: flex; gap: 10px">
          <button class="btn danger" @click="clearLogs">清空访问日志</button>
          <button class="btn" :disabled="busy" @click="load">刷新统计</button>
        </div>
        <p class="hint-line" style="margin-top: 12px">
          清空只删明细表，站点、路由、证书和内存指标都不受影响。
        </p>
      </div>
    </div>

    <div style="display: flex; flex-direction: column; gap: 16px">
      <div class="card">
        <div class="card-head">
          <h3>安全</h3>
          <span class="hint">登录会话与密码</span>
        </div>
        <dl class="kv" style="margin-bottom: 14px">
          <dt>当前账号</dt>
          <dd>{{ runtime?.auth?.username || '—' }}</dd>
          <dt>鉴权</dt>
          <dd>
            {{ runtime?.auth?.enabled === false ? '已关闭（NGINXVIEW_AUTH=off）' : '已开启' }}
          </dd>
          <dt>控制台</dt>
          <dd>{{ runtime?.admin ?? '—' }}</dd>
        </dl>
        <div class="field">
          <label>会话时长（小时）</label>
          <input v-model.number="form.session_hours" type="number" min="0.1" max="720" step="1" class="input" />
          <span class="tip">登录后多久失效；剩余不足 1/4 时自动续期。改完点右下角「保存全部设置」。</span>
        </div>
        <div class="pwd-box">
          <div class="pwd-title">改密码</div>
          <input v-model="pwd.old" class="input" type="password" placeholder="原密码" autocomplete="current-password" />
          <input v-model="pwd.next" class="input" type="password" placeholder="新密码（至少 8 位）" autocomplete="new-password" />
          <input v-model="pwd.confirm" class="input" type="password" placeholder="再输一次新密码" autocomplete="new-password" />
          <button class="btn" :disabled="pwdBusy" @click="changePassword">
            {{ pwdBusy ? '提交中…' : '改密码' }}
          </button>
          <p class="hint-line" style="margin: 0">
            改完会立刻把自己这边的会话换成新的，其它设备/浏览器上的旧会话一起失效。
          </p>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>健康检查</h3>
          <span class="hint">全局参数，改动即时生效</span>
        </div>
        <label class="check" style="margin-bottom: 14px">
          <input v-model="form.health_enabled" type="checkbox" />
          开启主动探测（只探测配了健康检查路径的路由）
        </label>
        <div class="row">
          <div class="field">
            <label>探测间隔（秒）</label>
            <input v-model.number="form.health_interval" type="number" min="1" step="1" class="input" />
            <span class="tip">间隔越短发现越快，上游压力越大。</span>
          </div>
          <div class="field">
            <label>探测超时（秒）</label>
            <input v-model.number="form.probe_timeout" type="number" min="0.2" step="0.5" class="input" />
            <span class="tip">超过就算这次探测失败。</span>
          </div>
        </div>
        <p class="hint-line" style="margin: 0">
          熔断阈值（连续失败次数 / 摘除时长）是按路由配的，在「站点 → 路由」里单独调。
        </p>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>新站点默认值</h3>
          <span class="hint">只作为新建表单的初始值</span>
        </div>
        <div class="row">
          <div class="field">
            <label>请求体上限（MB，0 不限）</label>
            <input v-model.number="form.body_limit_mb" type="number" min="0" step="1" class="input" />
          </div>
          <div class="field">
            <label>连接超时（秒）</label>
            <input v-model.number="form.default_connect_timeout" type="number" min="0.1" step="0.5" class="input" />
          </div>
          <div class="field">
            <label>读超时（秒）</label>
            <input v-model.number="form.default_read_timeout" type="number" min="0.1" step="1" class="input" />
          </div>
        </div>
        <label class="check">
          <input v-model="form.default_access_log" type="checkbox" />
          新站点默认记录访问日志
        </label>
        <p class="hint-line" style="margin: 12px 0 0">
          改完不影响已有站点，只影响下一个新建的站。
        </p>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>运行时</h3>
          <span class="hint">只读</span>
        </div>
        <dl class="kv">
          <dt>控制台</dt>
          <dd>{{ runtime?.admin ?? '—' }}</dd>
          <dt>数据面绑定</dt>
          <dd>{{ runtime?.bind ?? '—' }}</dd>
          <dt>Python</dt>
          <dd>{{ runtime?.python ?? '—' }}</dd>
          <dt>事件循环</dt>
          <dd>{{ runtime?.loop ?? '—' }}</dd>
          <dt>平台</dt>
          <dd>{{ runtime?.platform ?? '—' }}</dd>
          <dt>进程 PID</dt>
          <dd>{{ runtime?.pid ?? '—' }}</dd>
          <dt>健康检查</dt>
          <dd>
            {{ runtime?.health_enabled ? '开' : '关' }} ·
            {{ runtime?.health_interval ?? '—' }}s 间隔 ·
            {{ runtime?.probe_timeout ?? '—' }}s 超时
          </dd>
          <dt>运行时长</dt>
          <dd>{{ uptime(runtime?.uptime_s) }}</dd>
        </dl>
        <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 18px; gap: 12px">
          <span class="hint-line" style="margin: 0">保存后对运行中的进程立即生效，不需要重启。</span>
          <button class="btn primary" :disabled="busy" @click="save">保存全部设置</button>
        </div>
      </div>
    </div>
  </div>
</template>

