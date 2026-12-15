<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import Chart from '../components/Chart.vue'

const emit = defineEmits(['notify'])
const data = ref(null)
let timer = null

const CLASS_COLOR = {
  '2xx': 'var(--ok)',
  '3xx': 'var(--accent-2)',
  '4xx': 'var(--warn)',
  '5xx': 'var(--err)'
}

async function load() {
  try {
    data.value = await api.overview(30)
  } catch (e) {
    emit('notify', '概览加载失败：' + e.message)
  }
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 3000)
})
onUnmounted(() => window.clearInterval(timer))

const metrics = computed(() => data.value?.metrics || {})
const series = computed(() => data.value?.series || [])
const nodes = computed(() => data.value?.upstreams?.nodes || [])

const reqSeries = computed(() => series.value.map((x) => x.count))
const errSeries = computed(() => series.value.map((x) => x.err))
const avgSeries = computed(() => series.value.map((x) => x.avg_ms))
const peak = computed(() => Math.max(1, ...reqSeries.value))
const errTotal = computed(() => errSeries.value.reduce((a, b) => a + b, 0))
const clientErr = computed(() => metrics.value.status_class?.['4xx'] || 0)

const statusRows = computed(() => {
  const src = metrics.value.status_class || {}
  const total = Object.values(src).reduce((a, b) => a + b, 0) || 1
  return ['2xx', '3xx', '4xx', '5xx']
    .filter((k) => src[k])
    .map((k) => ({ key: k, count: src[k], pct: (src[k] / total) * 100, color: CLASS_COLOR[k] }))
})

const codes = computed(() =>
  Object.entries(metrics.value.codes || {})
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)
)

const hist = computed(() => {
  const rows = metrics.value.latency_hist || []
  const max = Math.max(1, ...rows.map((r) => r.count))
  return rows.map((r) => ({ ...r, h: Math.max(2, (r.count / max) * 100), hot: (r.upper ?? 1e9) > 1000 }))
})

const hostRows = computed(() => {
  const rows = metrics.value.hosts || []
  const max = Math.max(1, ...rows.map((r) => r.count))
  return rows.map((r) => ({ ...r, pct: (r.count / max) * 100 }))
})

const methodChips = computed(() => Object.entries(metrics.value.methods || {}).sort((a, b) => b[1] - a[1]))

const kindChips = computed(() => {
  const info = data.value?.sites
  if (!info) return []
  const labels = info.kind_labels || {}
  return Object.entries(info.by_kind || {}).map(([k, v]) => ({ key: k, label: labels[k] || k, value: v }))
})

const downCount = computed(() =>
  nodes.value.filter((n) => !n.healthy || n.ejected_s > 0).length
)

const portText = computed(() => {
  const p = data.value?.ports || {}
  const fmt = (list) => (list && list.length ? list.join(', ') : '—')
  return { http: fmt(p.http), tcp: fmt(p.tcp), tls: fmt(p.tls) }
})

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
  if (d) return `${d}d ${h}h`
  return h ? `${h}h ${m}m` : `${m}m ${Math.floor(s % 60)}s`
}

function shortTs(ts) {
  return ts ? String(ts).replace('T', ' ').slice(5, 19) : '—'
}
</script>

<template>
  <div class="grid c4" style="margin-bottom: 14px">
    <div class="card stat">
      <div class="label">累计请求</div>
      <div class="value">{{ (metrics.total ?? 0).toLocaleString() }}</div>
      <div class="foot">1s {{ metrics.rps_1s ?? 0 }} · 60s {{ metrics.rps_60s ?? 0 }} req/s</div>
    </div>
    <div class="card stat">
      <div class="label">当前吞吐</div>
      <div class="value">{{ metrics.rps_10s ?? 0 }}<small>req/s</small></div>
      <div class="foot">最近 10 秒滑动平均 · 峰值 {{ peak }}</div>
    </div>
    <div class="card stat">
      <div class="label">P95 延迟</div>
      <div class="value">{{ metrics.p95_ms ?? 0 }}<small>ms</small></div>
      <div class="foot">P50 {{ metrics.p50_ms ?? 0 }}ms · P99 {{ metrics.p99_ms ?? 0 }}ms</div>
    </div>
    <div class="card stat">
      <div class="label">错误率</div>
      <div class="value" :style="{ color: (metrics.error_rate ?? 0) > 0.01 ? 'var(--err)' : 'var(--ok)' }">
        {{ ((metrics.error_rate ?? 0) * 100).toFixed(2) }}<small>%</small>
      </div>
      <div class="foot">4xx + 5xx 占比</div>
    </div>
  </div>

  <div class="grid c4" style="margin-bottom: 16px">
    <div class="card stat">
      <div class="label">出口流量</div>
      <div class="value" style="font-size: 22px">{{ bytes(metrics.bytes_out) }}</div>
      <div class="foot">响应体累计字节</div>
    </div>
    <div class="card stat">
      <div class="label">TCP 活跃连接</div>
      <div class="value">{{ data?.tcp?.active ?? 0 }}</div>
      <div class="foot">
        累计 {{ data?.tcp?.total ?? 0 }} 条 · ↑{{ bytes(data?.tcp?.bytes_in) }} ↓{{ bytes(data?.tcp?.bytes_out) }}
      </div>
    </div>
    <div class="card stat">
      <div class="label">访问日志</div>
      <div class="value" style="font-size: 22px">{{ (data?.logs?.rows ?? 0).toLocaleString() }}<small>条</small></div>
      <div class="foot">
        DB {{ bytes(data?.logs?.db_bytes) }} · 队列 {{ data?.logs?.queued ?? 0 }}
        <span v-if="data?.logs?.dropped" style="color: var(--warn)"> · 丢弃 {{ data.logs.dropped }}</span>
      </div>
    </div>
    <div class="card stat">
      <div class="label">运行时长</div>
      <div class="value" style="font-size: 22px">{{ uptime(data?.uptime_s) }}</div>
      <div class="foot">配置版本 v{{ data?.version ?? 0 }} · {{ data?.sites?.total ?? 0 }} 站点</div>
    </div>
  </div>

  <div class="grid c2" style="margin-bottom: 16px">
    <div class="card">
      <div class="card-head">
        <h3>请求量趋势</h3>
        <span class="hint">最近 30 分钟 · 每分钟</span>
      </div>
      <Chart :data="reqSeries" color="var(--accent)" />
    </div>
    <div class="card">
      <div class="card-head">
        <h3>错误与耗时</h3>
        <span class="hint">最近 30 分钟 · 每分钟</span>
      </div>
      <template v-if="errTotal">
        <div class="hint-line" style="margin: 0 0 2px">5xx 数量 · 共 {{ errTotal }} 条</div>
        <Chart :data="errSeries" color="var(--err)" :height="86" />
      </template>
      <div v-else class="hint-line" style="margin: 6px 0 10px; color: var(--ok)">
        最近 30 分钟没有 5xx<span v-if="clientErr" style="color: var(--muted)">（4xx {{ clientErr }} 条只计入错误率，不进这张图）</span>
      </div>
      <div class="hint-line" style="margin: 8px 0 2px">
        平均耗时 · 峰值 {{ Math.round(Math.max(0, ...avgSeries)) }}ms
      </div>
      <Chart :data="avgSeries" color="var(--accent-2)" :height="86" />
    </div>
  </div>

  <div class="grid c2" style="margin-bottom: 16px">
    <div class="card">
      <div class="card-head">
        <h3>状态码分布</h3>
        <span class="hint">累计</span>
      </div>
      <div v-if="statusRows.length" class="bars">
        <div v-for="row in statusRows" :key="row.key" class="bar-row">
          <span class="tag" :class="{ ok: row.key === '2xx', warn: row.key === '4xx', err: row.key === '5xx' }">
            {{ row.key }}
          </span>
          <div class="bar-track">
            <div class="bar-fill" :style="{ width: row.pct + '%', background: row.color }"></div>
          </div>
          <span class="num">{{ row.count }}</span>
        </div>
      </div>
      <div v-else class="empty">还没有流量</div>
      <div v-if="codes.length" class="chip-row" style="margin-top: 14px">
        <span v-for="[code, n] in codes" :key="code" class="chip">{{ code }}<b>{{ n }}</b></span>
      </div>
      <div v-if="methodChips.length" class="chip-row" style="margin-top: 10px">
        <span v-for="[m, n] in methodChips" :key="m" class="chip">{{ m }}<b>{{ n }}</b></span>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>延迟分布</h3>
        <span class="hint">毫秒分桶 · 红色为 &gt;1s</span>
      </div>
      <div v-if="metrics.total" class="hist">
        <div v-for="(b, i) in hist" :key="i" class="hist-col">
          <div class="hist-bar" :class="{ hot: b.hot }" :style="{ height: b.h + '%' }" :title="`${b.label}ms：${b.count}`"></div>
          <div class="hist-lbl">{{ b.label }}</div>
        </div>
      </div>
      <div v-else class="empty">还没有请求经过</div>
    </div>
  </div>

  <div class="grid c2" style="margin-bottom: 16px">
    <div class="card">
      <div class="card-head">
        <h3>热门域名</h3>
        <span class="hint">按请求量 Top {{ hostRows.length || 8 }}</span>
      </div>
      <div v-if="hostRows.length" class="mini-list">
        <div v-for="h in hostRows" :key="h.host" class="mini-row">
          <span class="name" :title="h.host">{{ h.host }}</span>
          <div class="bar-track"><div class="bar-fill" :style="{ width: h.pct + '%', background: 'var(--accent)' }"></div></div>
          <span class="num">{{ h.count }}</span>
        </div>
      </div>
      <div v-else class="empty">还没有域名维度的流量</div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>站点与端口</h3>
        <span class="hint">{{ data?.sites?.enabled ?? 0 }}/{{ data?.sites?.total ?? 0 }} 启用</span>
      </div>
      <div class="chip-row" style="margin-bottom: 14px">
        <span v-for="k in kindChips" :key="k.key" class="chip">{{ k.label }}<b>{{ k.value }}</b></span>
        <span v-if="!kindChips.length" class="chip">还没有站点</span>
      </div>
      <dl class="kv">
        <dt>HTTP 端口</dt>
        <dd>{{ portText.http }}</dd>
        <dt>TCP 端口</dt>
        <dd>{{ portText.tcp }}</dd>
        <dt>TLS 端口</dt>
        <dd>{{ portText.tls }}</dd>
        <dt>上游健康</dt>
        <dd>
          {{ data?.upstreams?.healthy ?? 0 }} / {{ data?.upstreams?.total ?? 0 }}
          <span v-if="downCount" style="color: var(--warn)">（{{ downCount }} 个异常）</span>
        </dd>
      </dl>
    </div>
  </div>

  <div class="card" style="margin-bottom: 16px">
    <div class="card-head">
      <h3>上游健康</h3>
      <span class="hint">
        共 {{ nodes.length }} 个节点
        <template v-if="downCount"> · <span style="color: var(--warn)">{{ downCount }} 个异常</span></template>
      </span>
    </div>
    <div v-if="nodes.length" class="tbl-wrap">
      <table class="tbl">
        <thead>
          <tr>
            <th>地址</th>
            <th>路由前缀</th>
            <th>权重</th>
            <th>状态</th>
            <th>成功</th>
            <th>失败</th>
            <th>摘除剩余</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="n in nodes" :key="n.url + n.site_prefix">
            <td class="mono">{{ n.url }}</td>
            <td class="mono dim">{{ n.site_prefix }}</td>
            <td class="num">{{ n.weight }}</td>
            <td>
              <span v-if="!n.healthy" class="tag err">探测失败</span>
              <span v-else-if="n.ejected_s > 0" class="tag warn">熔断中</span>
              <span v-else class="tag ok">健康</span>
            </td>
            <td class="num">{{ n.total_ok }}</td>
            <td class="num" :style="{ color: n.total_fail ? 'var(--err)' : '' }">{{ n.total_fail }}</td>
            <td class="num dim">{{ n.ejected_s > 0 ? n.ejected_s + 's' : '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty">还没有配置上游，去「站点」页建一个</div>
  </div>

  <div class="grid c2" style="margin-bottom: 16px">
    <div class="card">
      <div class="card-head">
        <h3>日志管道</h3>
        <span class="hint">{{ data?.logs?.enabled ? '记录中' : '已关闭' }}</span>
      </div>
      <dl class="kv">
        <dt>采样率</dt>
        <dd>{{ Math.round((data?.logs?.sample ?? 0) * 100) }}%</dd>
        <dt>批量 / 刷盘</dt>
        <dd>{{ data?.logs?.batch ?? '—' }} 条 / {{ data?.logs?.flush_ms ?? '—' }} ms</dd>
        <dt>保留天数</dt>
        <dd>{{ data?.logs?.retain_days ? data.logs.retain_days + ' 天' : '不自动清理' }}</dd>
        <dt>队列深度</dt>
        <dd>{{ data?.logs?.queued ?? 0 }}（已写 {{ data?.logs?.written ?? 0 }}，丢弃 {{ data?.logs?.dropped ?? 0 }}）</dd>
        <dt>最早 / 最新</dt>
        <dd>{{ shortTs(data?.logs?.oldest) }} → {{ shortTs(data?.logs?.newest) }}</dd>
      </dl>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>运行时</h3>
        <span class="hint">只读</span>
      </div>
      <dl class="kv">
        <dt>控制台</dt>
        <dd>{{ data?.runtime?.admin ?? '—' }}</dd>
        <dt>数据面绑定</dt>
        <dd>{{ data?.runtime?.bind ?? '—' }}</dd>
        <dt>Python / 循环</dt>
        <dd>{{ data?.runtime?.python ?? '—' }} · {{ data?.runtime?.loop ?? '—' }}</dd>
        <dt>平台</dt>
        <dd>{{ data?.runtime?.platform ?? '—' }}</dd>
        <dt>进程 PID</dt>
        <dd>{{ data?.runtime?.pid ?? '—' }}</dd>
        <dt>数据库</dt>
        <dd>{{ data?.runtime?.db ?? '—' }}（{{ bytes(data?.logs?.db_bytes) }}）</dd>
      </dl>
    </div>
  </div>

  <div class="card">
    <div class="card-head">
      <h3>最近 5xx</h3>
      <span class="hint">从访问日志里取最近 {{ data?.recent_errors?.length ?? 0 }} 条</span>
    </div>
    <div v-if="data?.recent_errors?.length" class="tbl-wrap">
      <table class="tbl">
        <thead>
          <tr>
            <th>时间</th>
            <th>状态</th>
            <th>方法</th>
            <th>Host</th>
            <th>路径</th>
            <th>上游</th>
            <th>耗时</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.recent_errors" :key="r.id">
            <td class="mono dim">{{ shortTs(r.ts) }}</td>
            <td><span class="tag err">{{ r.status }}</span></td>
            <td class="mono">{{ r.method }}</td>
            <td class="mono">{{ r.host }}</td>
            <td class="mono path" :title="r.path">{{ r.path }}</td>
            <td class="mono dim">{{ r.upstream || '—' }}</td>
            <td class="num">{{ r.duration_ms }}ms</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty">最近没有 5xx，很干净</div>
  </div>
</template>


