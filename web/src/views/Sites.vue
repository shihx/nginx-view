<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import Modal from '../components/Modal.vue'
import OptionsForm from '../components/OptionsForm.vue'
import { confirmDialog } from '../confirm'

const emit = defineEmits(['notify'])

const STRATEGY = { round_robin: '轮询', weighted: '加权', ip_hash: 'IP 哈希' }

const KINDS = {
  http: { label: 'HTTP 端口代理', short: '端口代理', code: 'HTTP', tip: '按域名 + 路径把请求转发到后端，可多台上游负载均衡' },
  static: { label: '本地文件夹', short: '文件夹', code: 'DIR', tip: '把本机目录原样对外提供，可开目录列表；不走上游' },
  spa: { label: 'Web 服务', short: 'Web', code: 'WEB', tip: '把本机目录（前端 dist、文档站、任意静态文件）发布成网站：默认返回 index.html，前端路由刷新不 404；不走上游' },
  redirect: { label: '跳转站点', short: '跳转', code: '301', tip: '整站跳转：http 跳 https、老域名跳新域名，选 301/302/307/308；不走上游' },
  fastcgi: { label: 'FastCGI / PHP', short: 'PHP', code: 'FCGI', tip: '把请求交给 PHP-FPM（fastcgi_pass），老 PHP 站点直接挂过来' },
  tcp: { label: 'TCP / 数据库转发', short: 'TCP', code: 'TCP', tip: '四层端口转发，MySQL / PostgreSQL / Redis 都能过' },
  udp: { label: 'UDP 转发', short: 'UDP', code: 'UDP', tip: 'DNS / NTP / Syslog 等 UDP 服务转发，按客户端维护上游会话' },
  mail: { label: '邮件代理', short: '邮件', code: 'MAIL', tip: 'SMTP / IMAP / POP3 四层透传，STARTTLS 由客户端与上游直接协商' }
}

const KIND_NO_HOSTS = ['tcp', 'udp', 'mail']
const KIND_TARGET = ['tcp', 'udp', 'mail', 'fastcgi']
const KIND_ROOT = ['static', 'spa', 'fastcgi']

function hasHosts(kind) {
  return !KIND_NO_HOSTS.includes(kind)
}

function rowSummary(s) {
  const o = s.options || {}
  if (KIND_TARGET.includes(s.kind)) return '→ ' + (o.target || '（未填目标）')
  if (s.kind === 'redirect') return '→ ' + (o.redirect_to || '（未填目标）') + '  ' + (o.redirect_code || 301)
  if (s.root_path) return (s.hosts || []).join(' · ') + '  ' + s.root_path
  return (s.hosts || []).join(' · ')
}

const sites = ref([])
const selectedId = ref(null)
const busy = ref(false)

const showSite = ref(false)
const siteForm = reactive({
  name: '',
  kind: 'http',
  hosts: '*',
  listen: '80',
  tls: false,
  root: '',
  target: '',
  redirect_to: '',
  redirect_code: 301,
  keep_path: true,
  opts: {}
})
const kindDefaults = ref({})

const showRoute = ref(false)
const editingRouteId = ref(null)
const routeForm = reactive({
  path_prefix: '/',
  strip_prefix: false,
  strategy: 'round_robin',
  health_path: '',
  max_fails: 3,
  fail_timeout: 10,
  upstreams: ''
})

const edit = reactive({ hosts: '', listen: '', tls: false, kind: 'http', opts: {} })

const selected = computed(() => sites.value.find((s) => s.id === selectedId.value) || null)

function syncEdit() {
  const s = selected.value
  if (!s) return
  edit.hosts = s.hosts.join(', ')
  edit.listen = s.listen.join(', ')
  edit.tls = s.tls
  edit.kind = s.kind
  edit.opts = JSON.parse(JSON.stringify(s.options || {}))
}

watch(() => selected.value, syncEdit, { immediate: true })

async function load() {
  try {
    sites.value = await api.sites()
    if (!sites.value.some((s) => s.id === selectedId.value)) {
      selectedId.value = sites.value[0]?.id ?? null
    }
  } catch (e) {
    emit('notify', '加载站点失败：' + e.message)
  }
}

function splitList(text) {
  return String(text)
    .split(/[\s,，]+/)
    .map((x) => x.trim())
    .filter(Boolean)
}

function parseUpstreams(text) {
  return String(text)
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      const [url, weight] = line.split(',').map((x) => x.trim())
      const item = { url }
      if (weight) item.weight = Number(weight) || 1
      return item
    })
}

function fmtUpstreams(list) {
  return (list || []).map((u) => (u.weight && u.weight !== 1 ? `${u.url}, ${u.weight}` : u.url)).join('\n')
}

async function run(fn, okMsg) {
  busy.value = true
  try {
    await fn()
    if (okMsg) emit('notify', okMsg)
    await load()
  } catch (e) {
    emit('notify', '操作失败：' + e.message)
  } finally {
    busy.value = false
  }
}

function ports(text) {
  const list = splitList(text).map(Number).filter((n) => n > 0 && n <= 65535)
  return list.length ? list : null
}

function openCreateSite(kind = 'http') {
  siteForm.name = ''
  siteForm.kind = kind
  siteForm.hosts = '*'
  siteForm.listen = hasHosts(kind) ? '80' : ''
  siteForm.tls = false
  siteForm.root = ''
  siteForm.target = ''
  siteForm.redirect_to = ''
  siteForm.redirect_code = 301
  siteForm.keep_path = true
  siteForm.opts = kindDefaults.value ? JSON.parse(JSON.stringify(kindDefaults.value)) : {}
  showSite.value = true
}

function pickKind(key) {
  const had = hasHosts(siteForm.kind)
  siteForm.kind = key
  const now = hasHosts(key)
  // 带域名的类型默认 80，纯四层类型不预填，避免把 HTTP 端口名占给 TCP/UDP
  if (now && !siteForm.listen.trim()) siteForm.listen = '80'
  if (!now && siteForm.listen.trim() === '80') siteForm.listen = ''
}

async function createSite() {
  const listen = ports(siteForm.listen)
  if (!siteForm.name.trim()) return emit('notify', '站点名不能为空')
  if (!listen) return emit('notify', '至少填一个合法监听端口')

  const options = { ...(siteForm.opts || {}) }
  if (KIND_ROOT.includes(siteForm.kind)) {
    if (!siteForm.root.trim()) return emit('notify', `${KINDS[siteForm.kind].label} 必须填本地目录`)
    options.root = siteForm.root.trim()
  }
  if (KIND_TARGET.includes(siteForm.kind)) {
    if (!siteForm.target.trim()) return emit('notify', `${KINDS[siteForm.kind].label} 必须填 host:port`)
    options.target = siteForm.target.trim()
  }
  if (siteForm.kind === 'redirect') {
    if (!siteForm.redirect_to.trim()) return emit('notify', '跳转站点必须填目标地址')
    options.redirect_to = siteForm.redirect_to.trim()
    options.redirect_code = Number(siteForm.redirect_code) || 301
    options.keep_path = !!siteForm.keep_path
  }

  const body = {
    name: siteForm.name.trim(),
    kind: siteForm.kind,
    listen,
    options
  }
  if (hasHosts(siteForm.kind)) {
    body.hosts = splitList(siteForm.hosts).length ? splitList(siteForm.hosts) : ['*']
    body.tls = siteForm.tls
  }

  busy.value = true
  try {
    const site = await api.createSite(body)
    showSite.value = false
    await load()
    selectedId.value = site.id
    emit('notify', `已创建「${site.name}」（${KINDS[site.kind].label}），端口 ${site.listen.join(',')} 已监听`)
  } catch (e) {
    emit('notify', '创建失败：' + e.message)
  } finally {
    busy.value = false
  }
}

function saveSite() {
  const s = selected.value
  if (!s) return
  const listen = ports(edit.listen)
  if (!listen) return emit('notify', '至少填一个合法监听端口')

  const body = {
    kind: edit.kind,
    listen,
    options: edit.opts
  }
  if (hasHosts(edit.kind)) {
    body.hosts = splitList(edit.hosts).length ? splitList(edit.hosts) : ['*']
    body.tls = edit.tls
  }
  run(() => api.updateSite(s.id, body), '已保存，配置热生效')
}

function toggleSite(s) {
  run(() => api.updateSite(s.id, { enabled: !s.enabled }), s.enabled ? '站点已停用' : '站点已启用')
}

async function removeSite(s) {
  if (!(await confirmDialog(`删除站点「${s.name}」？其下所有路由会一并删除。`, { title: '删除站点', okText: '删除' }))) return
  run(() => api.deleteSite(s.id), '站点已删除')
}

function openRoute(route) {
  editingRouteId.value = route?.id ?? null
  routeForm.path_prefix = route?.path_prefix ?? '/'
  routeForm.strip_prefix = route?.strip_prefix ?? false
  routeForm.strategy = route?.strategy ?? 'round_robin'
  routeForm.health_path = route?.health_path ?? ''
  routeForm.max_fails = route?.max_fails ?? 3
  routeForm.fail_timeout = route?.fail_timeout ?? 10
  routeForm.upstreams = route ? fmtUpstreams(route.upstreams) : ''
  showRoute.value = true
}

async function saveRoute() {
  const s = selected.value
  if (!s) return
  const ups = parseUpstreams(routeForm.upstreams)
  if (!ups.length) return emit('notify', '至少填一个上游地址')
  const bad = ups.find((u) => !/^https?:\/\//.test(u.url))
  if (bad) return emit('notify', `上游地址必须以 http:// 或 https:// 开头：${bad.url}`)

  const body = {
    path_prefix: routeForm.path_prefix || '/',
    strip_prefix: !!routeForm.strip_prefix,
    strategy: routeForm.strategy,
    health_path: routeForm.health_path || null,
    max_fails: Number(routeForm.max_fails) || 3,
    fail_timeout: Number(routeForm.fail_timeout) || 10,
    upstreams: ups
  }
  busy.value = true
  try {
    if (editingRouteId.value) {
      await api.updateRoute(editingRouteId.value, body)
    } else {
      await api.createRoute(s.id, body)
    }
    showRoute.value = false
    await load()
    emit('notify', editingRouteId.value ? '路由已更新' : '路由已添加，已热生效')
  } catch (e) {
    emit('notify', '保存失败：' + e.message)
  } finally {
    busy.value = false
  }
}

async function removeRoute(r) {
  if (!(await confirmDialog(`删除路由 ${r.path_prefix}？`, { title: '删除路由', okText: '删除' }))) return
  run(() => api.deleteRoute(r.id), '路由已删除')
}

onMounted(async () => {
  await load()
  try {
    const meta = await api.kinds()
    kindDefaults.value = meta.defaults || {}
  } catch {
    kindDefaults.value = {}
  }
  const params = new URLSearchParams(window.location.search)
  if (params.has('site')) {
    const id = Number(params.get('site'))
    if (sites.value.some((s) => s.id === id)) selectedId.value = id
  }
  if (params.has('new')) openCreateSite(params.get('new') || 'http')
})
</script>

<template>
  <div class="split">
    <div class="card" style="padding: 12px">
      <div class="card-head" style="margin-bottom: 10px; padding: 0 4px">
        <h3>站点列表</h3>
        <button class="btn sm primary" @click="openCreateSite()">＋ 新建</button>
      </div>
      <div class="tbl-wrap" style="border: none">
        <table class="tbl">
          <tbody>
            <tr
              v-for="s in sites"
              :key="s.id"
              :class="{ selected: s.id === selectedId }"
              style="cursor: pointer"
              @click="selectedId = s.id"
            >
              <td>
                <div style="font-weight: 550; display: flex; align-items: center; gap: 6px">
                  <span class="kind-code">{{ KINDS[s.kind]?.code || 'HTTP' }}</span>
                  {{ s.name }}
                  <span v-if="!s.enabled" class="tag">停用</span>
                  <span v-if="s.root_exists === false" class="tag err">目录不存在</span>
                </div>
                <div class="dim mono" style="font-size: 11.5px; margin-top: 3px; white-space: normal; line-height: 1.55; overflow-wrap: break-word">
                  {{ rowSummary(s) }}
                </div>
                <div style="margin-top: 5px">
                  <span class="tag" :class="KIND_NO_HOSTS.includes(s.kind) ? 'warn' : s.tls ? 'blue' : ''">
                    {{ s.kind === 'udp' ? 'udp' : KIND_NO_HOSTS.includes(s.kind) ? 'tcp' : s.tls ? 'tls' : 'http' }}:{{ s.listen.join(',') }}
                  </span>
                  <span class="tag" style="margin-left: 4px">{{ KINDS[s.kind]?.short }}</span>
                </div>
              </td>
            </tr>
            <tr v-if="!sites.length">
              <td class="empty">还没有站点</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="selected">
      <div class="card" style="margin-bottom: 16px">
        <div class="card-head">
          <h3>
            {{ selected.name }}
            <span class="tag blue" style="margin-left: 8px">{{ KINDS[selected.kind]?.label }}</span>
          </h3>
          <div style="display: flex; gap: 8px">
            <button class="btn sm" :disabled="busy" @click="toggleSite(selected)">
              {{ selected.enabled ? '停用' : '启用' }}
            </button>
            <button class="btn sm danger" :disabled="busy" @click="removeSite(selected)">删除站点</button>
          </div>
        </div>
        <p class="hint-line">{{ KINDS[selected.kind]?.tip }}</p>

        <div class="row">
          <div class="field" style="flex: 0 0 170px">
            <label>站点类型</label>
            <select v-model="edit.kind" class="select">
              <option v-for="(meta, key) in KINDS" :key="key" :value="key">{{ meta.label }}</option>
            </select>
          </div>
          <div v-if="hasHosts(edit.kind)" class="field">
            <label>域名（Host，逗号分隔，支持 *.x.com 与 *）</label>
            <input v-model="edit.hosts" class="input mono" placeholder="example.com, *.example.com 或 *" />
          </div>
          <div class="field" style="flex: 0 0 118px">
            <label>监听端口</label>
            <input v-model="edit.listen" class="input mono" placeholder="80 或 80, 443" />
          </div>
          <div v-if="hasHosts(edit.kind)" class="field" style="flex: 0 0 92px">
            <label>TLS</label>
            <label class="check" style="height: 34px">
              <input v-model="edit.tls" type="checkbox" />
              启用
            </label>
          </div>
        </div>
        <p class="hint-line" style="margin: -4px 0 6px">
          <template v-if="edit.kind === 'tcp' || edit.kind === 'mail'">
            端口独占：同一个端口不能再给 HTTP 站点用；UDP 站与 TCP 站端口互不影响。
          </template>
          <template v-else-if="edit.kind === 'udp'">UDP 端口与 TCP/HTTP 是两套命名空间，53/udp 与 53/tcp 可以同时开。</template>
          <template v-else>
            域名留空或 * 作兜底站；多个域名用逗号分隔；勾选 TLS 前先在「证书」页上传对应证书。
          </template>
        </p>

        <OptionsForm v-if="selected" :kind="edit.kind" :opts="edit.opts" />

        <p
          v-if="KIND_ROOT.includes(selected.kind) && selected.root_path"
          class="hint-line mono"
          :style="{ color: selected.root_exists ? 'var(--muted)' : 'var(--err)' }"
        >
          实际目录：{{ selected.root_path }}
          <template v-if="selected.root_exists === false">（不存在，请求会一直 404；改成绝对路径，或用 {home}/子目录 指向项目根）</template>
        </p>

        <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 16px">
          <span class="hint-line" style="margin: 0">保存后立即重建快照；端口变更会原地重绑，不重启、不断连。</span>
          <button class="btn primary" :disabled="busy" @click="saveSite">保存修改</button>
        </div>
      </div>

      <div v-if="selected.kind === 'http'" class="card">
        <div class="card-head">
          <h3>路由</h3>
          <button class="btn sm primary" @click="openRoute(null)">＋ 添加路由</button>
        </div>
        <div class="tbl-wrap">
          <table class="tbl">
            <thead>
              <tr>
                <th>前缀</th>
                <th>策略</th>
                <th>上游</th>
                <th>剥离前缀</th>
                <th>健康检查</th>
                <th>熔断</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in selected.routes" :key="r.id">
                <td class="mono">{{ r.path_prefix }}</td>
                <td><span class="tag">{{ STRATEGY[r.strategy] || r.strategy }}</span></td>
                <td>
                  <div v-for="u in r.upstreams" :key="u.url" class="mono" style="font-size: 11.8px; line-height: 1.6">
                    {{ u.url }}<span v-if="u.weight !== 1" class="dim"> ×{{ u.weight }}</span>
                  </div>
                </td>
                <td>{{ r.strip_prefix ? '是' : '否' }}</td>
                <td class="mono dim">{{ r.health_path || '—' }}</td>
                <td class="dim">{{ r.max_fails }} 次 / {{ r.fail_timeout }}s</td>
                <td style="text-align: right">
                  <button class="btn sm" @click="openRoute(r)">编辑</button>
                  <button class="btn sm danger" style="margin-left: 6px" @click="removeRoute(r)">删</button>
                </td>
              </tr>
              <tr v-if="!selected.routes.length">
                <td colspan="7" class="empty">还没有路由，加一条把流量导到上游</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-else class="card">
        <div class="card-head">
          <h3>{{ KINDS[selected.kind]?.label }}说明</h3>
        </div>
        <p class="hint-line" style="margin: 0">
          <template v-if="selected.kind === 'static'">
            请求直接落到本机目录，<b>不经过上游、不需要配路由</b>；没有 index 且未开 autoindex 的目录返回 403。
          </template>
          <template v-else-if="selected.kind === 'spa'">
            请求直接落到本机目录，<b>不经过上游、不需要配路由</b>：命中文件就返回文件；未命中且路径没有扩展名时回退到
            <code>index.html</code>（可在上面关掉「单页应用回退」），前端路由刷新不会 404。
          </template>
          <template v-else-if="selected.kind === 'redirect'">
            整站跳转，不查上游：命中 Host 就直接回 <code>{{ selected.options.redirect_code || 301 }}</code> 和
            <code>Location: {{ selected.options.redirect_to }}</code>{{ selected.options.keep_path ? '（保留原路径与查询串）' : '（不保留原路径）' }}。
            常见用法：80 → 443、老域名 → 新域名、站点下线兜底。
          </template>
          <template v-else-if="selected.kind === 'fastcgi'">
            请求交给 FastCGI 后端（PHP-FPM），参数按 CGI 规范下发：<code>SCRIPT_FILENAME</code> =
            本地目录 + 请求路径（目录请求补 <code>{{ selected.options.fcgi_index || 'index.php' }}</code>），
            HTTP 头会转成 <code>HTTP_*</code> 参数，响应头与正文按 CGI 规范解析回客户端。
          </template>
          <template v-else-if="selected.kind === 'udp'">
            UDP 报文按客户端地址维护一条上游会话，双向原样转发；超过「读超时」没流量就回收。DNS 53、NTP 123、Syslog 514 都走这里。
          </template>
          <template v-else-if="selected.kind === 'mail'">
            SMTP / IMAP / POP3 四层透传：字节原样搬运，STARTTLS 由客户端与上游邮件服务器直接协商。做反代或跨网段收口时用。
          </template>
          <template v-else>
            四层字节透传，不做 TLS 卸载与协议解析；连接数、字节量、成功率同样进指标和日志。
          </template>
        </p>
      </div>
    </div>

    <div v-else class="card empty">左边还没有站点，点「新建」开始</div>

    <Modal v-if="showSite" title="新建站点" @close="showSite = false">
      <div class="field">
        <label>站点类型</label>
        <div class="kind-grid">
          <button
            v-for="(meta, key) in KINDS"
            :key="key"
            class="kind-cell"
            :class="{ active: siteForm.kind === key }"
            @click="pickKind(key)"
          >
            <span class="code">{{ meta.code }}</span>
            <span class="name">{{ meta.label }}</span>
            <span class="desc">{{ meta.tip }}</span>
          </button>
        </div>
      </div>
      <div class="field">
        <label>站点名</label>
        <input v-model="siteForm.name" class="input" placeholder="例如 blog / admin-dist / mysql" />
      </div>
      <div v-if="hasHosts(siteForm.kind)" class="field">
        <label>域名</label>
        <input v-model="siteForm.hosts" class="input mono" placeholder="example.com, www.example.com 或 *" />
        <span class="tip">留空或 * 表示兜底站点，匹配所有未命中的 Host</span>
      </div>
      <div class="field">
        <label>监听端口</label>
        <input v-model="siteForm.listen" class="input mono" placeholder="80 或 80, 443" />
        <span class="tip">多个端口用逗号分隔；TCP / 邮件站端口独占，UDP 与 TCP 互不影响。</span>
      </div>
      <div v-if="KIND_ROOT.includes(siteForm.kind)" class="field">
        <label>本地目录{{ siteForm.kind === 'fastcgi' ? '（PHP 项目根）' : '' }}</label>
        <input v-model="siteForm.root" class="input mono" placeholder="D:\site\public 或 /var/www/html 或 {home}/web/dist" />
        <span class="tip">
          绝对路径最直接；迁移机器用 <code>{home}</code>（项目根）。目录不存在时请求返回 404，列表会标「目录不存在」。
        </span>
      </div>
      <div v-if="KIND_TARGET.includes(siteForm.kind)" class="field">
        <label>转发目标（host:port）</label>
        <input v-model="siteForm.target" class="input mono" :placeholder="siteForm.kind === 'fastcgi' ? '127.0.0.1:9000 或 unix:/run/php/php8.2-fpm.sock' : siteForm.kind === 'udp' ? '127.0.0.1:53' : siteForm.kind === 'mail' ? '127.0.0.1:25' : '127.0.0.1:3306'" />
        <span class="tip">
          <template v-if="siteForm.kind === 'fastcgi'">PHP-FPM 监听地址；FastCGI 用 TCP 或 unix socket，Docker 里常见 9000。</template>
          <template v-else-if="siteForm.kind === 'udp'">UDP 服务地址，例如 DNS 127.0.0.1:53、NTP 123。</template>
          <template v-else-if="siteForm.kind === 'mail'">SMTP 25 / SMTPS 465 / IMAP 143 / POP3 110，四层透传。</template>
          <template v-else>MySQL 3306 / PostgreSQL 5432 / Redis 6379。</template>
        </span>
      </div>
      <template v-if="siteForm.kind === 'redirect'">
        <div class="row">
          <div class="field">
            <label>跳转到</label>
            <input v-model="siteForm.redirect_to" class="input mono" placeholder="https://example.com 或 /new-path" />
            <span class="tip">可写完整 URL 或站内路径（/ 开头）。</span>
          </div>
          <div class="field" style="flex: 0 0 130px">
            <label>状态码</label>
            <select v-model.number="siteForm.redirect_code" class="select">
              <option :value="301">301 永久</option>
              <option :value="302">302 临时</option>
              <option :value="307">307 临时（保留方法）</option>
              <option :value="308">308 永久（保留方法）</option>
            </select>
          </div>
        </div>
        <label class="check">
          <input v-model="siteForm.keep_path" type="checkbox" />
          保留原路径与查询串（/a/b?x=1 → 目标/a/b?x=1）
        </label>
      </template>
      <label v-if="hasHosts(siteForm.kind)" class="check">
        <input v-model="siteForm.tls" type="checkbox" />
        启用 TLS（需要先上传证书）
      </label>
      <div class="modal-actions">
        <button class="btn" @click="showSite = false">取消</button>
        <button class="btn primary" :disabled="busy" @click="createSite">创建</button>
      </div>
    </Modal>

    <Modal v-if="showRoute" :title="editingRouteId ? '编辑路由' : '添加路由'" @close="showRoute = false">
      <div class="row">
        <div class="field">
          <label>路径前缀</label>
          <input v-model="routeForm.path_prefix" class="input mono" placeholder="/api" />
          <span class="tip">最长前缀匹配；/ 表示站点默认路由。</span>
        </div>
        <div class="field">
          <label>负载策略</label>
          <select v-model="routeForm.strategy" class="select">
            <option value="round_robin">轮询 round_robin</option>
            <option value="weighted">平滑加权 weighted</option>
            <option value="ip_hash">IP 哈希 ip_hash</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label>上游列表（每行一个，可写 url, 权重）</label>
        <textarea v-model="routeForm.upstreams" class="input" spellcheck="false"></textarea>
        <span class="tip">例如 http://127.0.0.1:8080 或 https://10.0.0.5:8443, 3</span>
      </div>
      <div class="row">
        <div class="field">
          <label>健康检查路径</label>
          <input v-model="routeForm.health_path" class="input mono" placeholder="/healthz（留空不主动探测）" />
        </div>
        <div class="field">
          <label>熔断阈值（次数）</label>
          <input v-model.number="routeForm.max_fails" type="number" min="1" class="input" />
        </div>
        <div class="field">
          <label>摘除时长（秒）</label>
          <input v-model.number="routeForm.fail_timeout" type="number" min="1" class="input" />
        </div>
      </div>
      <label class="check">
        <input v-model="routeForm.strip_prefix" type="checkbox" />
        转发时去掉路径前缀
      </label>
      <div class="modal-actions">
        <button class="btn" @click="showRoute = false">取消</button>
        <button class="btn primary" :disabled="busy" @click="saveRoute">保存</button>
      </div>
    </Modal>
  </div>
</template>
