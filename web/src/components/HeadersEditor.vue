<script setup>
import { ref, watch, computed } from 'vue'

const props = defineProps({
  modelValue: { type: Object, default: () => ({}) },
  direction: { type: String, default: 'request' }
})
const emit = defineEmits(['update:modelValue'])

// 常用头清单：有固定取值的给下拉，没有的给输入框；group 用于下拉分组
const CATALOG = {
  request: [
    { group: '转发与原站', name: 'Host', desc: '改成上游认的域名', placeholder: 'internal.example.com' },
    { group: '转发与原站', name: 'X-Real-IP', desc: '真实客户端 IP（固定值）', placeholder: '203.0.113.9' },
    { group: '转发与原站', name: 'X-Forwarded-Proto', desc: '上游看到的协议', options: ['http', 'https'] },
    { group: '转发与原站', name: 'X-Forwarded-Host', desc: '原始域名', placeholder: 'www.example.com' },
    { group: '转发与原站', name: 'X-Request-Id', desc: '链路追踪 ID', placeholder: 'req-20261214-001' },
    { group: '转发与原站', name: 'X-Origin-Service', desc: '来源服务名', options: ['nginx-view'] },
    { group: '环境标识', name: 'X-Env', desc: '环境标识', options: ['prod', 'staging', 'dev', 'test'] },
    { group: '鉴权与身份', name: 'Authorization', desc: '后端鉴权', placeholder: 'Bearer eyJhbGci...' },
    { group: '鉴权与身份', name: 'X-Api-Key', desc: '上游 API Key', placeholder: 'sk-xxxx' },
    { group: '鉴权与身份', name: 'Cookie', desc: '固定 Cookie', placeholder: 'session=abc123' },
    { group: '内容协商', name: 'Content-Type', desc: '请求体类型', options: ['application/json', 'application/x-www-form-urlencoded', 'text/plain'] },
    { group: '内容协商', name: 'Accept', desc: '期望的响应类型', options: ['application/json', 'text/html', '*/*'] },
    { group: '内容协商', name: 'User-Agent', desc: '改 UA', options: ['nginx-view/0.1', 'curl/8.5.0'] }
  ],
  response: [
    { group: '安全头', name: 'X-Frame-Options', desc: '禁止被 iframe 嵌套', options: ['SAMEORIGIN', 'DENY'] },
    { group: '安全头', name: 'X-Content-Type-Options', desc: '禁止 MIME 嗅探', options: ['nosniff'] },
    { group: '安全头', name: 'Referrer-Policy', desc: 'Referer 策略', options: ['no-referrer', 'same-origin', 'strict-origin-when-cross-origin'] },
    { group: '安全头', name: 'Content-Security-Policy', desc: 'CSP 策略', options: ["default-src 'self'", "default-src 'self'; img-src * data:", "default-src 'self' 'unsafe-inline'"] },
    { group: '安全头', name: 'Strict-Transport-Security', desc: 'HSTS', options: ['max-age=31536000', 'max-age=31536000; includeSubDomains'] },
    { group: '安全头', name: 'Permissions-Policy', desc: '浏览器能力', options: ['geolocation=(), microphone=(), camera=()'] },
    { group: '安全头', name: 'X-Robots-Tag', desc: '爬虫指令', options: ['noindex', 'noindex, nofollow'] },
    { group: 'CORS', name: 'Access-Control-Allow-Origin', desc: 'CORS 来源', options: ['*', 'https://example.com'] },
    { group: 'CORS', name: 'Access-Control-Allow-Methods', desc: 'CORS 方法', options: ['GET, POST, PUT, DELETE, OPTIONS', '*'] },
    { group: 'CORS', name: 'Access-Control-Allow-Headers', desc: 'CORS 允许的头', options: ['*', 'Content-Type, Authorization'] },
    { group: 'CORS', name: 'Access-Control-Allow-Credentials', desc: 'CORS 携带凭证', options: ['true'] },
    { group: '缓存', name: 'Cache-Control', desc: '缓存策略', options: ['no-store', 'no-cache', 'public, max-age=3600', 'public, max-age=86400, immutable'] },
    { group: '缓存', name: 'Vary', desc: '缓存维度', options: ['Origin', 'Accept-Encoding', 'Origin, Accept-Encoding'] },
    { group: '其他', name: 'Server', desc: '改写 Server 头', options: ['nginx-view', 'nginx'] },
    { group: '其他', name: 'Content-Disposition', desc: '强制下载 / 内联', options: ['attachment', 'inline'] }
  ]
}

const CUSTOM = '__custom__'
const keyword = props.direction === 'request' ? '请求' : '响应'
const catalog = CATALOG[props.direction] || CATALOG.request
const byName = Object.fromEntries(catalog.map((h) => [h.name, h]))
const groups = catalog.reduce((acc, h) => {
  const g = acc.find((x) => x.label === h.group)
  if (g) g.items.push(h)
  else acc.push({ label: h.group, items: [h] })
  return acc
}, [])

const emptyRow = () => ({ name: '', customName: false, value: '', customValue: true })
const rows = ref([])
let muted = false

const namedCount = computed(() => rows.value.filter((r) => (r.name || '').trim()).length)

// 同名头会互相覆盖，标出来提醒
const dups = computed(() => {
  const seen = {}
  for (const r of rows.value) {
    const n = (r.name || '').trim().toLowerCase()
    if (n) seen[n] = (seen[n] || 0) + 1
  }
  return new Set(Object.keys(seen).filter((k) => seen[k] > 1))
})

function hasOptions(name) {
  return !!(byName[name] && byName[name].options)
}

function build(obj) {
  return Object.fromEntries(Object.entries(obj || {}).filter(([k]) => k && k.trim()))
}

function fromModel(obj) {
  const src = obj || {}
  rows.value = Object.entries(src)
    .filter(([k]) => k)
    .map(([name, value]) => {
      const known = !!byName[name]
      const optionHit = hasOptions(name) && byName[name].options.includes(String(value))
      return {
        name,
        customName: !known,
        value: String(value ?? ''),
        customValue: !optionHit
      }
    })
}

function emitModel() {
  const out = {}
  for (const r of rows.value) {
    const name = (r.name || '').trim()
    if (!name) continue
    out[name] = String(r.value ?? '')
  }
  muted = true
  emit('update:modelValue', out)
  window.setTimeout(() => (muted = false), 0)
}

fromModel(props.modelValue)

watch(
  () => props.modelValue,
  (v) => {
    if (muted) return
    if (JSON.stringify(build(v)) === JSON.stringify(build(rowsToObject()))) return
    fromModel(v)
  }
)

function rowsToObject() {
  const out = {}
  for (const r of rows.value) if ((r.name || '').trim()) out[r.name.trim()] = r.value
  return out
}

function addRow(name = '', value = '') {
  rows.value.push(name ? { ...rowLike(name, value) } : emptyRow())
  emitModel()
}

function rowLike(name, value) {
  return {
    name,
    customName: !byName[name],
    value,
    customValue: !(hasOptions(name) && byName[name].options.includes(value))
  }
}

function removeRow(i) {
  rows.value.splice(i, 1)
  emitModel()
}

function pickName(row, v) {
  if (v === CUSTOM) {
    row.customName = true
    row.name = ''
    row.value = ''
    row.customValue = true
  } else {
    row.customName = false
    row.name = v
    const meta = byName[v]
    row.value = meta && meta.options && meta.options[0] ? meta.options[0] : ''
    row.customValue = !(meta && meta.options)
  }
  emitModel()
}

function pickValue(row, v) {
  if (v === CUSTOM) {
    row.customValue = true
  } else {
    row.customValue = false
    row.value = v
  }
  emitModel()
}

function onValueInput(row, v) {
  row.value = v
  emitModel()
}

function metaOf(row) {
  return byName[row.name] || null
}

// 常用组合，一键铺开
const PRESETS =
  props.direction === 'request'
    ? [
        { label: '开发环境标识', rows: [['X-Env', 'dev'], ['X-Origin-Service', 'nginx-view']] },
        { label: '上游鉴权', rows: [['Authorization', 'Bearer '], ['X-Api-Key', '']] }
      ]
    : [
        {
          label: '安全头三件套',
          rows: [
            ['X-Frame-Options', 'SAMEORIGIN'],
            ['X-Content-Type-Options', 'nosniff'],
            ['Referrer-Policy', 'strict-origin-when-cross-origin']
          ]
        },
        {
          label: 'CORS 全放行',
          rows: [
            ['Access-Control-Allow-Origin', '*'],
            ['Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS'],
            ['Access-Control-Allow-Headers', '*']
          ]
        },
        { label: '禁止缓存', rows: [['Cache-Control', 'no-store']] }
      ]

function applyPreset(preset) {
  for (const [name, value] of preset.rows) {
    if (rows.value.some((r) => r.name === name)) continue
    rows.value.push(rowLike(name, value))
  }
  emitModel()
}
</script>

<template>
  <div class="hdr-editor">
    <div v-if="rows.length" class="hdr-list">
      <div
        v-for="(row, i) in rows"
        :key="i"
        class="hdr-row"
        :class="{ custom: row.customName, dup: dups.has((row.name || '').trim().toLowerCase()) }"
        :title="dups.has((row.name || '').trim().toLowerCase()) ? '同名头会互相覆盖，只保留最后一条' : ''"
      >
        <select
          class="select"
          aria-label="头名"
          :value="row.customName ? CUSTOM : row.name"
          :title="metaOf(row)?.desc || '自定义头名'"
          @change="pickName(row, $event.target.value)"
        >
          <option value="" disabled>选择头名…</option>
          <optgroup v-for="g in groups" :key="g.label" :label="g.label">
            <option v-for="h in g.items" :key="h.name" :value="h.name">{{ h.name }}</option>
          </optgroup>
          <option :value="CUSTOM">自定义头名…</option>
        </select>
        <input
          v-if="row.customName"
          v-model="row.name"
          class="input mono"
          placeholder="头名，如 X-Trace-Id"
          @input="emitModel()"
        />
        <div class="hdr-value">
          <select
            v-if="!row.customValue && metaOf(row)?.options"
            class="select"
            aria-label="值"
            :value="row.value"
            :title="metaOf(row)?.desc || ''"
            @change="pickValue(row, $event.target.value)"
          >
            <option v-for="o in metaOf(row).options" :key="o" :value="o">{{ o || '（空值）' }}</option>
            <option :value="CUSTOM">自定义值…</option>
          </select>
          <input
            v-else
            class="input mono"
            :value="row.value"
            :placeholder="metaOf(row)?.placeholder || '值'"
            @input="onValueInput(row, $event.target.value)"
          />
        </div>
        <button class="hdr-del" type="button" title="删除这一条" @click="removeRow(i)">×</button>
      </div>
    </div>
    <div v-else class="hdr-empty">还没有{{ keyword }}头，从下面加一条</div>

    <div class="hdr-actions">
      <button class="btn sm" type="button" @click="addRow()">＋ 添加一条</button>
      <button
        v-for="p in PRESETS"
        :key="p.label"
        class="btn sm"
        type="button"
        @click="applyPreset(p)"
      >
        {{ p.label }}
      </button>
      <span v-if="namedCount" class="hdr-count">已配置 {{ namedCount }} 条</span>
    </div>
  </div>
</template>
