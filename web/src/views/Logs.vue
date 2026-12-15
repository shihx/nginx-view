<script setup>
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../api'
import { confirmDialog } from '../confirm'

const emit = defineEmits(['notify'])
const rows = ref([])
const busy = ref(false)
const auto = ref(true)
const page = ref(0)
const PAGE = 50

const filters = reactive({ status: '', host: '', path: '', upstream: '', min_ms: '' })

let timer = null

async function load() {
  busy.value = true
  try {
    const q = {
      limit: PAGE,
      offset: page.value * PAGE,
      status: filters.status || undefined,
      host: filters.host.trim() || undefined,
      path: filters.path.trim() || undefined,
      upstream: filters.upstream.trim() || undefined,
      min_ms: filters.min_ms === '' ? undefined : Number(filters.min_ms)
    }
    rows.value = await api.logs(q)
  } catch (e) {
    emit('notify', '加载日志失败：' + e.message)
  } finally {
    busy.value = false
  }
}

function apply() {
  page.value = 0
  load()
}

function next() {
  page.value += 1
  load()
}

function prev() {
  if (page.value === 0) return
  page.value -= 1
  load()
}

async function clearAll() {
  if (!(await confirmDialog('清空全部访问日志？此操作不可恢复。', { title: '清空日志', okText: '清空' }))) return
  try {
    await api.clearLogs()
    page.value = 0
    await load()
    emit('notify', '日志已清空')
  } catch (e) {
    emit('notify', '清空失败：' + e.message)
  }
}

function statusTag(s) {
  if (s >= 500) return 'err'
  if (s >= 400) return 'warn'
  if (s >= 300) return 'blue'
  return 'ok'
}

function time(s) {
  if (!s) return '—'
  const d = new Date(s)
  if (Number.isNaN(d.getTime())) return s
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function kb(n) {
  if (!n && n !== 0) return '—'
  if (n < 1024) return n + 'B'
  return (n / 1024).toFixed(1) + 'K'
}

onMounted(() => {
  load()
  timer = window.setInterval(() => {
    if (auto.value && !busy.value) load()
  }, 2500)
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <div class="card" style="margin-bottom: 16px">
    <div class="row" style="flex-wrap: wrap; align-items: flex-end">
      <div class="field" style="margin: 0; flex: 0 0 120px">
        <label>状态码</label>
        <select v-model="filters.status" class="select" @change="apply">
          <option value="">全部</option>
          <option value="2xx">2xx</option>
          <option value="3xx">3xx</option>
          <option value="4xx">4xx</option>
          <option value="5xx">5xx</option>
          <option value="200">200</option>
          <option value="404">404</option>
          <option value="502">502</option>
        </select>
      </div>
      <div class="field" style="margin: 0">
        <label>域名</label>
        <input v-model="filters.host" class="input mono" placeholder="精确匹配" @keyup.enter="apply" />
      </div>
      <div class="field" style="margin: 0">
        <label>路径包含</label>
        <input v-model="filters.path" class="input mono" placeholder="/api" @keyup.enter="apply" />
      </div>
      <div class="field" style="margin: 0; flex: 0 0 190px">
        <label>上游</label>
        <input v-model="filters.upstream" class="input mono" placeholder="http://127.0.0.1:8080" @keyup.enter="apply" />
      </div>
      <div class="field" style="margin: 0; flex: 0 0 110px">
        <label>最慢 ms ≥</label>
        <input v-model="filters.min_ms" class="input mono" placeholder="0" @keyup.enter="apply" />
      </div>
      <button class="btn primary" :disabled="busy" @click="apply">查询</button>
      <button class="btn" :disabled="busy" @click="clearAll">清空</button>
    </div>
    <div style="margin-top: 12px; display: flex; justify-content: space-between; align-items: center">
      <label class="check">
        <input v-model="auto" type="checkbox" />
        自动刷新（2.5s）
      </label>
      <div style="display: flex; gap: 8px; align-items: center">
        <span class="hint">第 {{ page + 1 }} 页 · {{ rows.length }} 条</span>
        <button class="btn sm" :disabled="page === 0 || busy" @click="prev">上一页</button>
        <button class="btn sm" :disabled="rows.length < PAGE || busy" @click="next">下一页</button>
      </div>
    </div>
  </div>

  <div class="tbl-wrap">
    <table class="tbl">
      <thead>
        <tr>
          <th>时间</th>
          <th>状态</th>
          <th>方法</th>
          <th>域名</th>
          <th>路径</th>
          <th>上游</th>
          <th>耗时</th>
          <th>大小</th>
          <th>客户端</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in rows" :key="r.id">
          <td class="num dim">{{ time(r.ts) }}</td>
          <td><span class="tag" :class="statusTag(r.status)">{{ r.status }}</span></td>
          <td class="mono dim">{{ r.method }}</td>
          <td class="mono">{{ r.host }}</td>
          <td class="path" :title="r.path">{{ r.path }}</td>
          <td class="mono dim" style="font-size: 11.5px">{{ r.upstream || '—' }}</td>
          <td class="num" :style="{ color: r.duration_ms > 1000 ? 'var(--warn)' : '' }">{{ r.duration_ms }}ms</td>
          <td class="num dim">{{ kb(r.size) }}</td>
          <td class="num dim">{{ r.client_ip }}</td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="9" class="empty">{{ busy ? '加载中…' : '没有匹配的请求记录' }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

