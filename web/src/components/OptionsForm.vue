<script setup>
import { ref, computed, watch } from 'vue'
import HeadersEditor from './HeadersEditor.vue'

const props = defineProps({
  kind: { type: String, default: 'http' },
  opts: { type: Object, required: true }
})

// ---------------- FastCGI 参数（fastcgi_param） ----------------
// 名字给下拉：常用参数连取值范围一起带上，没有固定结构的自己填值
const FCGI_PRESETS = [
  { name: 'HTTPS', label: 'HTTPS', options: ['on', 'off'], desc: '告诉 PHP 当前是 HTTPS' },
  { name: 'APP_ENV', label: 'APP_ENV', options: ['production', 'development', 'staging', 'local'], desc: '运行环境' },
  { name: 'APP_DEBUG', label: 'APP_DEBUG', options: ['0', '1'], desc: '调试开关' },
  { name: 'REDIRECT_STATUS', label: 'REDIRECT_STATUS', options: ['200'], desc: 'PHP-FPM 要求' },
  { name: 'PATH_INFO', label: 'PATH_INFO', placeholder: '/index.php/admin', desc: '框架路由参数' },
  { name: 'PHP_VALUE', label: 'PHP_VALUE', placeholder: 'display_errors=1', desc: 'php.ini 覆盖' },
  { name: 'PHP_ADMIN_VALUE', label: 'PHP_ADMIN_VALUE', placeholder: 'error_log=/tmp/php.log', desc: 'php.ini 管理项' },
  { name: 'PHP_IDE_CONFIG', label: 'PHP_IDE_CONFIG', placeholder: 'serverName=localhost', desc: 'Xdebug 用' },
  { name: 'REQUEST_TIME_FLOAT', label: 'REQUEST_TIME_FLOAT', placeholder: '{{ 时间戳 }}', desc: '' },
  { name: 'CUSTOM', label: '自定义参数名…' }
]

const PRESET_MAP = Object.fromEntries(FCGI_PRESETS.map((p) => [p.name, p]))
const knownKeys = new Set(FCGI_PRESETS.filter((p) => p.name !== 'CUSTOM').map((p) => p.name))

const fcgiRows = ref([])

function rowsFromOpts() {
  return Object.entries(props.opts.fcgi_params || {}).map(([key, value]) => ({
    name: knownKeys.has(key) ? key : 'CUSTOM',
    key,
    value: String(value ?? ''),
    custom: !knownKeys.has(key)
  }))
}

function syncFcgi() {
  const out = {}
  for (const row of fcgiRows.value) {
    const name = String((row.custom ? row.key : row.name) || '').trim().toUpperCase()
    if (!name) continue
    out[name] = String(row.value ?? '')
  }
  props.opts.fcgi_params = out
}

const FCGI_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/

function badName(row) {
  if (!row.custom) return false
  const name = String(row.key || '').trim()
  return !name || !FCGI_NAME_RE.test(name)
}

function valueOptions(row) {
  return (PRESET_MAP[row.custom ? 'CUSTOM' : row.name]?.options) || []
}

function valueHint(row) {
  return PRESET_MAP[row.custom ? 'CUSTOM' : row.name]?.placeholder || '值'
}

function onFcgiName(row) {
  row.custom = row.name === 'CUSTOM'
  const preset = PRESET_MAP[row.name]
  if (preset?.options?.length && !preset.options.includes(row.value)) row.value = preset.options[0]
  if (row.custom && !row.key) row.key = ''
  syncFcgi()
}

function addFcgi() {
  fcgiRows.value.push({ name: 'HTTPS', key: '', value: 'on', custom: false })
  syncFcgi()
}

function removeFcgi(index) {
  fcgiRows.value.splice(index, 1)
  syncFcgi()
}

const FCGI_PRESET_SETS = {
  basic: [
    ['HTTPS', 'on'],
    ['APP_ENV', 'production']
  ],
  php: [
    ['PHP_VALUE', 'display_errors=1'],
    ['PHP_ADMIN_VALUE', 'error_reporting=E_ALL'],
    ['PHP_IDE_CONFIG', 'serverName=localhost']
  ],
  laravel: [
    ['APP_ENV', 'production'],
    ['APP_DEBUG', '0'],
    ['PATH_INFO', '']
  ]
}

function presetFcgi(kind) {
  const exist = new Set(fcgiRows.value.map((r) => (r.custom ? r.key : r.name).toUpperCase()))
  for (const [name, value] of FCGI_PRESET_SETS[kind] || []) {
    if (exist.has(name)) continue
    fcgiRows.value.push({
      name: knownKeys.has(name) ? name : 'CUSTOM',
      key: name,
      value,
      custom: !knownKeys.has(name)
    })
  }
  syncFcgi()
}

// 这批参数只对走 HTTP 的类型有意义；TCP/UDP/邮件/跳转的页面里不展示
const httpLike = computed(() => ['http', 'static', 'spa', 'fastcgi'].includes(props.kind))

// ---------------- gzip（gzip on / types / min_length / level） ----------------
const gzipTypesText = computed({
  get: () => (props.opts.gzip_types || []).join(', '),
  set: (v) => {
    props.opts.gzip_types = splitLines(v)
  }
})

// ---------------- 基本认证（auth_basic） ----------------
// 库里存的是 {SHA} 哈希，口令框永远是空的：填了就换新口令，留空表示沿用原来的
const authRows = ref([])

function rowsFromAuth() {
  return Object.entries(props.opts.basic_auth_users || {}).map(([user, stored]) => ({
    user,
    secret: '',
    stored
  }))
}

function syncAuth() {
  const out = {}
  for (const row of authRows.value) {
    const user = String(row.user || '').trim()
    if (!user) continue
    const secret = String(row.secret || '').trim()
    if (secret) out[user] = secret
    else if (row.stored) out[user] = row.stored
  }
  props.opts.basic_auth_users = out
}

function addAuth() {
  authRows.value.push({ user: '', secret: '', stored: '' })
}

function removeAuth(index) {
  authRows.value.splice(index, 1)
  syncAuth()
}

// ---------------- 方法白名单（limit_except 的反向用法） ----------------
const METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']

function hasMethod(name) {
  return (props.opts.allow_methods || []).includes(name)
}

function toggleMethod(name) {
  const current = new Set(props.opts.allow_methods || [])
  if (current.has(name)) current.delete(name)
  else current.add(name)
  props.opts.allow_methods = METHODS.filter((m) => current.has(m))
}

// 放在 fcgiRows / authRows 都声明之后再建 watcher：immediate 会立刻跑一遍，
// 早于 ref 声明会踩到 TDZ，认证用户列表就会是空的
watch(
  () => [props.kind, props.opts],
  () => {
    ensureDefaults()
    fcgiRows.value = rowsFromOpts()
    authRows.value = rowsFromAuth()
  },
  { immediate: true }
)

// 新类型字段的兜底默认值：切换类型或换站点时补齐，避免输入框空 undefined
function ensureDefaults() {
  const o = props.opts
  if (!o) return
  if (props.kind === 'redirect') {
    if (o.redirect_to == null) o.redirect_to = ''
    if (!o.redirect_code) o.redirect_code = 301
    if (o.keep_path == null) o.keep_path = true
  }
  if (props.kind === 'fastcgi') {
    if (o.target == null) o.target = ''
    if (!o.fcgi_index) o.fcgi_index = 'index.php'
    if (o.fcgi_params == null) o.fcgi_params = {}
  }
  if (props.kind === 'udp' || props.kind === 'mail') {
    if (o.target == null) o.target = ''
  }
  if (['http', 'static', 'spa', 'fastcgi'].includes(props.kind)) {
    if (o.gzip == null) o.gzip = false
    if (o.gzip_min_length == null) o.gzip_min_length = 1024
    if (o.gzip_level == null) o.gzip_level = 5
    if (o.gzip_types == null) o.gzip_types = []
    if (o.allow_methods == null) o.allow_methods = []
    if (o.rate_limit_rps == null) o.rate_limit_rps = 0
    if (o.rate_limit_burst == null) o.rate_limit_burst = 0
    if (o.rate_limit_status == null) o.rate_limit_status = 503
    if (o.conn_limit == null) o.conn_limit = 0
    if (o.basic_auth_users == null) o.basic_auth_users = {}
    if (o.basic_auth_realm == null) o.basic_auth_realm = 'nginx-view'
  }
}

const MB = 1048576

const sizeMB = computed({
  get: () => (props.opts.client_max_body_size ? props.opts.client_max_body_size / MB : 0),
  set: (v) => {
    const n = Math.max(0, Number(v) || 0)
    props.opts.client_max_body_size = Math.round(n * MB)
  }
})

const allowText = computed({
  get: () => (props.opts.allow_ips || []).join('\n'),
  set: (v) => {
    props.opts.allow_ips = splitLines(v)
  }
})

const denyText = computed({
  get: () => (props.opts.deny_ips || []).join('\n'),
  set: (v) => {
    props.opts.deny_ips = splitLines(v)
  }
})

function splitLines(text) {
  return String(text)
    .split(/[\s,，]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

const reqHeaders = computed({
  get: () => props.opts.request_headers || {},
  set: (v) => {
    props.opts.request_headers = v
  }
})

const respHeaders = computed({
  get: () => props.opts.response_headers || {},
  set: (v) => {
    props.opts.response_headers = v
  }
})

const indexText = computed({
  get: () => (props.opts.index_files || []).join(', '),
  set: (v) => {
    props.opts.index_files = splitLines(v)
  }
})
</script>

<template>
  <div>
    <!-- 跳转站点 -->
    <template v-if="kind === 'redirect'">
      <div class="sec-title">跳转规则</div>
      <p class="tip" style="margin: -2px 0 12px">
        整站跳转，不查上游：官方语义对应 nginx 的 <code>return 301 https://$host$request_uri</code>。
      </p>
      <div class="row">
        <div class="field">
          <label>跳转到（redirect_to）</label>
          <input v-model="opts.redirect_to" class="input mono" placeholder="https://example.com 或 /new" />
        </div>
        <div class="field" style="flex: 0 0 150px">
          <label>状态码</label>
          <select v-model.number="opts.redirect_code" class="select">
            <option :value="301">301 永久</option>
            <option :value="302">302 临时</option>
            <option :value="303">303 见其他</option>
            <option :value="307">307 临时（保留方法）</option>
            <option :value="308">308 永久（保留方法）</option>
          </select>
          <span class="tip">改域名用 301，临时切换用 302；POST 要保留方法用 307/308。</span>
        </div>
      </div>
      <label class="check">
        <input v-model="opts.keep_path" type="checkbox" />
        保留原路径与查询串（/a/b?x=1 → 目标/a/b?x=1）
      </label>
    </template>

    <!-- FastCGI / PHP -->
    <template v-if="kind === 'fastcgi'">
      <div class="sec-title">PHP / FastCGI</div>
      <div class="row">
        <div class="field">
          <label>FastCGI 后端（target）</label>
          <input v-model="opts.target" class="input mono" placeholder="127.0.0.1:9000 或 unix:/run/php/php8.2-fpm.sock" />
          <span class="tip">PHP-FPM 的监听地址；unix socket 写 <code>unix:</code> + 绝对路径。</span>
        </div>
        <div class="field" style="flex: 0 0 150px">
          <label>默认脚本</label>
          <input v-model="opts.fcgi_index" class="input mono" placeholder="index.php" />
          <span class="tip">请求目录时补这个文件。</span>
        </div>
      </div>
      <div class="field">
        <label>项目根目录（root）</label>
        <input v-model="opts.root" class="input mono" placeholder="/var/www/html 或 {home}/php" />
        <span class="tip">SCRIPT_FILENAME = 这个目录 + 请求路径，PHP-FPM 必须能读到该文件。</span>
      </div>

      <div class="field">
        <label>FastCGI 参数（fastcgi_param）</label>
        <div class="fcgi-list">
          <div
            v-for="(row, i) in fcgiRows"
            :key="i"
            class="fcgi-row"
            :class="{ custom: row.custom, bad: badName(row) }"
          >
            <select v-model="row.name" class="select mono" @change="onFcgiName(row)">
              <option v-for="p in FCGI_PRESETS" :key="p.name" :value="p.name">
                {{ p.label || p.name }}{{ p.desc ? ' — ' + p.desc : '' }}
              </option>
            </select>
            <input
              v-if="row.custom"
              v-model="row.key"
              class="input mono"
              placeholder="参数名，如 APP_KEY"
              @input="syncFcgi"
            />
            <select
              v-if="valueOptions(row).length"
              v-model="row.value"
              class="select mono fcgi-value"
              @change="syncFcgi"
            >
              <option v-for="v in valueOptions(row)" :key="v" :value="v">{{ v }}</option>
            </select>
            <input
              v-else
              v-model="row.value"
              class="input mono fcgi-value"
              :placeholder="valueHint(row)"
              @input="syncFcgi"
            />
            <button class="hdr-del" type="button" title="删除这一条" @click="removeFcgi(i)">×</button>
          </div>
          <div v-if="!fcgiRows.length" class="hdr-empty">还没有自定义参数，代理已自动带上脚本路径、请求方法、查询串等标准参数</div>
          <div v-else-if="fcgiRows.some((r) => badName(r))" class="fcgi-bad">
            参数名要填，且只能用字母、数字、下划线（不能以数字开头），否则保存会被拒绝
          </div>
        </div>
        <div class="hdr-actions" style="margin-top: 8px">
          <button class="btn sm" type="button" @click="addFcgi">＋ 添加一条</button>
          <button class="btn sm" type="button" @click="presetFcgi('basic')">HTTPS + 运行环境</button>
          <button class="btn sm" type="button" @click="presetFcgi('php')">PHP 调试参数</button>
          <button class="btn sm" type="button" @click="presetFcgi('laravel')">Laravel / ThinkPHP</button>
          <span class="hdr-count">{{ fcgiRows.length }} 条</span>
        </div>
        <span class="tip">
          名字统一大写；<code>SCRIPT_FILENAME</code>、<code>QUERY_STRING</code>、<code>REQUEST_METHOD</code> 这类标准参数由代理按请求自动生成，
          只有要改它们的值（比如直接写死 <code>HTTPS=on</code>）才需要在这里再写一遍。改完点右下角「保存修改」才生效。
        </span>
      </div>
    </template>

    <!-- UDP / 邮件 -->
    <template v-if="kind === 'udp' || kind === 'mail'">
      <div class="sec-title">{{ kind === 'udp' ? 'UDP 后端' : '邮件服务器' }}</div>
      <div class="field">
        <label>转发目标（target）</label>
        <input
          v-model="opts.target"
          class="input mono"
          :placeholder="kind === 'udp' ? '127.0.0.1:53' : '127.0.0.1:25'"
        />
        <span class="tip">
          <template v-if="kind === 'udp'">host:port；每条客户端地址维护一条上游会话，读超时回收。</template>
          <template v-else>host:port；四层透传，STARTTLS 由两端自行协商。</template>
        </span>
      </div>
    </template>

    <!-- 静态 / SPA 专有 -->
    <template v-if="kind === 'static' || kind === 'spa'">
      <div class="sec-title">文件来源</div>
      <p class="tip" style="margin: -2px 0 12px">
        这类站点直接拿本机目录出内容，<b>没有上游</b>，也不用配路由；下面填的目录就是全部数据来源。
      </p>
      <div class="field">
        <label>本地目录（root）</label>
        <input v-model="opts.root" class="input mono" placeholder="D:\site\dist 或 /var/www/html 或 {home}/web/dist" />
        <span class="tip">
          绝对路径最直接；迁移机器时用 <code>{home}</code>（项目根，start 脚本所在目录）或相对启动目录的路径，换机器不用改。
          目录不存在时请求返回 404，站点列表会标「目录不存在」。
        </span>
      </div>
      <div class="row">
        <div class="field">
          <label>首页文件（逗号分隔）</label>
          <input v-model="indexText" class="input mono" placeholder="index.html, index.htm" />
          <span class="tip">按顺序尝试；都没有且没开目录列表时返回 403。</span>
        </div>
        <div class="field" style="flex: 0 0 200px">
          <label>目录列表</label>
          <label class="check" style="height: 34px">
            <input v-model="opts.autoindex" type="checkbox" />
            允许 autoindex
          </label>
        </div>
      </div>
      <div class="row" style="margin-bottom: 6px">
        <label class="check" style="flex: 1">
          <input v-model="opts.hide_dotfiles" type="checkbox" />
          拒绝访问以 . 开头的文件（.env / .git）
        </label>
        <label v-if="kind === 'spa'" class="check" style="flex: 1">
          <input v-model="opts.spa_fallback" type="checkbox" />
          未命中路由回退到首页（history 模式）
        </label>
      </div>
    </template>

    <!-- TCP 专有 -->
    <template v-if="kind === 'tcp'">
      <div class="sec-title">转发目标</div>
      <div class="field">
        <label>目标地址（host:port）</label>
        <input v-model="opts.target" class="input mono" placeholder="127.0.0.1:3306" />
        <span class="tip">四层透传，不解析协议。MySQL 3306、PostgreSQL 5432、Redis 6379 都走这里。</span>
      </div>
    </template>

    <!-- 超时 -->
    <template v-if="kind === 'http' || kind === 'tcp' || kind === 'udp' || kind === 'mail' || kind === 'fastcgi'">
      <div class="sec-title">超时与体积</div>
      <div class="row">
        <div v-if="kind === 'http'" class="field">
          <label>请求体上限（MB，0 不限）</label>
          <input v-model.number="sizeMB" type="number" min="0" step="1" class="input" placeholder="10" />
          <span class="tip">超限直接 413，流式拦截不落盘。</span>
        </div>
        <div v-if="kind !== 'redirect'" class="field">
          <label>连接超时（秒）</label>
          <input v-model.number="opts.connect_timeout" type="number" min="0.1" step="0.5" class="input" placeholder="5" />
          <span class="tip">连不上目标回 502。</span>
        </div>
        <div v-if="kind !== 'redirect'" class="field">
          <label>读超时（秒）</label>
          <input v-model.number="opts.read_timeout" type="number" min="0.1" step="1" class="input" placeholder="60" />
          <span class="tip">目标迟迟不返回回 504；TCP / UDP 会话空闲超过它即断开。</span>
        </div>
      </div>
    </template>

    <!-- 访问控制 -->
    <div class="sec-title">访问控制</div>
    <div class="row">
      <div class="field">
        <label>只允许这些来源（留空不限制）</label>
        <textarea v-model="allowText" class="input" style="min-height: 64px" placeholder="例：10.0.0.0/8&#10;127.0.0.1"></textarea>
      </div>
      <div class="field">
        <label>拒绝这些来源</label>
        <textarea v-model="denyText" class="input" style="min-height: 64px" placeholder="例：192.168.1.66"></textarea>
      </div>
    </div>
    <span class="tip" style="display: block; margin: -4px 0 14px">支持单个 IP 与 CIDR；deny 优先，allow 为空表示不限。</span>

    <!-- 方法白名单 -->
    <template v-if="httpLike">
      <div class="sec-title">允许的请求方法</div>
      <div class="row" style="flex-wrap: wrap; gap: 6px 14px; margin-bottom: 6px">
        <label v-for="m in METHODS" :key="m" class="check" style="flex: 0 0 auto">
          <input type="checkbox" :checked="hasMethod(m)" @change="toggleMethod(m)" />
          {{ m }}
        </label>
      </div>
      <span class="tip" style="display: block; margin: -2px 0 14px">
        全不选 = 不限制；勾了就只放行勾中的方法，其它方法回 405（响应里带 Allow 头）。
      </span>
    </template>

    <!-- 基本认证 -->
    <template v-if="httpLike">
      <div class="sec-title">基本认证（auth_basic）</div>
      <div v-for="(row, i) in authRows" :key="i" class="row" style="margin-bottom: 8px">
        <div class="field" style="flex: 1">
          <input v-model="row.user" class="input mono" placeholder="用户名" @input="syncAuth" />
        </div>
        <div class="field" style="flex: 1">
          <input
            v-model="row.secret"
            type="password"
            class="input mono"
            :placeholder="row.stored ? '已设置，留空不改' : '口令'"
            @input="syncAuth"
          />
        </div>
        <div class="field" style="flex: 0 0 auto">
          <button class="btn sm" type="button" @click="removeAuth(i)">删除</button>
        </div>
      </div>
      <div v-if="!authRows.length" class="hdr-empty">没有用户 = 不校验；加一个用户名口令，访问就要输入</div>
      <div class="row" style="margin-top: 8px">
        <div class="field" style="flex: 0 0 auto">
          <button class="btn sm" type="button" @click="addAuth">＋ 添加用户</button>
        </div>
        <div class="field" style="flex: 1">
          <input v-model="opts.basic_auth_realm" class="input mono" placeholder="nginx-view" />
          <span class="tip">提示语（realm），浏览器弹框里显示的名字。</span>
        </div>
      </div>
      <span class="tip" style="display: block; margin-bottom: 14px">
        口令不落明文：保存时算成 htpasswd 的 <code>{SHA}</code> 再入库。没带凭据返回 401 + <code>WWW-Authenticate</code>。
      </span>
    </template>

    <!-- 压缩 -->
    <template v-if="httpLike">
      <div class="sec-title">压缩（gzip）</div>
      <label class="check" style="margin-bottom: 10px">
        <input v-model="opts.gzip" type="checkbox" />
        对匹配的响应做 gzip 压缩
      </label>
      <template v-if="opts.gzip">
        <div class="row">
          <div class="field" style="flex: 0 0 150px">
            <label>最小字节</label>
            <input v-model.number="opts.gzip_min_length" type="number" min="0" step="128" class="input" />
            <span class="tip">小于这个长度不压。</span>
          </div>
          <div class="field" style="flex: 0 0 130px">
            <label>压缩级别</label>
            <input v-model.number="opts.gzip_level" type="number" min="1" max="9" class="input" />
            <span class="tip">1 最快，9 最小。</span>
          </div>
          <div class="field">
            <label>压缩哪些类型（逗号分隔）</label>
            <input
              v-model="gzipTypesText"
              class="input mono"
              placeholder="text/css, application/json, image/svg+xml"
            />
            <span class="tip">留空用默认清单；<code>text/html</code> 永远会压，不用写。</span>
          </div>
        </div>
      </template>
      <span v-if="!opts.gzip" class="tip" style="display: block; margin: -2px 0 14px">
        关着的时候响应原样透传；打开后按 <code>Accept-Encoding</code> 协商，压过的响应带 <code>Vary</code>。
      </span>
    </template>

    <!-- 限流限连 -->
    <template v-if="httpLike">
      <div class="sec-title">限流 / 限连</div>
      <div class="row">
        <div class="field">
          <label>每秒请求数（0 不限）</label>
          <input v-model.number="opts.rate_limit_rps" type="number" min="0" step="1" class="input" />
          <span class="tip">按「站点 + 客户端 IP」计数。</span>
        </div>
        <div class="field" style="flex: 0 0 130px">
          <label>突发量</label>
          <input v-model.number="opts.rate_limit_burst" type="number" min="0" step="1" class="input" />
          <span class="tip">允许多攒几个不看速率。</span>
        </div>
        <div class="field" style="flex: 0 0 140px">
          <label>超限状态码</label>
          <select v-model.number="opts.rate_limit_status" class="select">
            <option :value="503">503（nginx 默认）</option>
            <option :value="429">429 太多请求</option>
          </select>
        </div>
        <div class="field" style="flex: 0 0 140px">
          <label>单 IP 并发上限</label>
          <input v-model.number="opts.conn_limit" type="number" min="0" step="1" class="input" />
          <span class="tip">0 不限，对齐 limit_conn。</span>
        </div>
      </div>
    </template>

    <!-- 头 -->
    <template v-if="kind !== 'tcp'">
      <div class="sec-title">请求 / 响应头</div>
      <div class="field" v-if="kind === 'http'">
        <label>追加给上游的请求头</label>
        <HeadersEditor v-model="reqHeaders" direction="request" />
        <span class="tip">
          从常用头里选，值有固定选项的直接下拉，没有的自己填；要加清单里没有的头，选「自定义头名」。
          X-Forwarded-For / -Proto / -Host 由代理自动追加，Connection 等逐跳头会被丢弃，不用手写。
        </span>
      </div>
      <div class="field">
        <label>追加给客户端的响应头</label>
        <HeadersEditor v-model="respHeaders" direction="response" />
        <span class="tip">
          同名头会覆盖上游返回的值；「安全头三件套」「CORS 全放行」「禁止缓存」可一键铺开。
        </span>
      </div>
    </template>

    <label class="check">
      <input v-model="opts.access_log" type="checkbox" />
      记录访问日志（关掉只影响日志，指标照常统计）
    </label>
  </div>
</template>
