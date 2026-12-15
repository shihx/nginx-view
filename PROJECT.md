# nginx-view 项目说明（架构 · 功能 · 部署）

一个用 Python 写的反向代理：代理规则全部在网页上配，改完立刻生效，不需要写 `nginx.conf`、不需要 reload、不需要重启进程。
Windows 和 Linux 同一套代码，依赖库放在项目里，拷走目录就能跑。

---

## 1. 这套东西解决什么问题

| nginx 的做法 | 这里的做法 |
|---|---|
| 手写 `server` / `location`，改完 `nginx -t && nginx -s reload` | 网页上点几下，写库即重建快照，热生效，进程 PID 不变 |
| 装 nginx，不同发行版配置路径各不相同 | 一个进程、一个 SQLite 文件、一个数据目录 |
| 证书、日志、指标各配各的 | 控制台里统一看证书、日志、QPS、P95、上游健康 |
| 配错了要自己看 error.log 猜 | 保存时校验并给中文报错（端口冲突、路径不存在、超时越界） |

---

## 2. 快速上手

```text
项目根
├─ start.bat / start.sh     启动器（自动挑 Python、自动挂项目内置依赖）
├─ stop.bat / stop.sh       停止
├─ reload.bat / reload.sh   重载配置（不重启进程）
├─ vendor\                  项目自带的第三方库
│                            win-cp311-x64 / win-cp312-x64 / win-cp313-x64 / linux-cp313-x64
├─ src\nginxview\           Python 后端
├─ web\                     前端源码 + 构建产物 dist\
├─ data\                    运行时生成：SQLite、证书、nginxview.pid
├─ scripts\                 启动引导、生命周期控制、依赖打包、冒烟、演示上游、重置密码
└─ packaging\               打包成 exe、systemd、Docker
```

**Windows**

```bat
start.bat                          :: 默认 127.0.0.1:8000
start.bat --host 0.0.0.0 --port 8000
```

**Linux / macOS**

```bash
chmod +x start.sh && ./start.sh --host 0.0.0.0 --port 8000
```

打开 `http://127.0.0.1:8000`，第一次会要求创建管理员（用户名 + 至少 8 位密码），之后就靠这个账号登录。

三条启动路径（任选，互不依赖）：

| 方式 | 前提 | 适合 |
|---|---|---|
| `start.bat` / `start.sh` | 有 Python 3.11+ | 日常用、迁移到新机器 |
| `dist\nginx-view.exe` | 无（自带解释器） | Windows 交给别人跑 |
| `docker compose up -d` | 有 Docker | Linux 服务器 |

### 2.1 生命周期：start / stop / reload / status

对齐 nginx 的运维习惯，四个动作一套实现（`scripts/ctl.py`，Windows 与 Linux 同一份代码）：

| 动作 | Windows | Linux / macOS | 等价 nginx | 说明 |
|---|---|---|---|---|
| 启动 | `start.bat` | `./start.sh` | `nginx` | 前台跑，日志就在窗口里；Ctrl+C 停 |
| 停止 | `stop.bat` | `./stop.sh` | `nginx -s stop` | 先 `POST /api/shutdown` 优雅退出，12 秒不退再强杀 |
| 重载 | `reload.bat` | `./reload.sh` | `nginx -s reload` | 重读库 + 重载证书 + 原子换快照，不重启、不断流 |
| 状态 | `python scripts\ctl.py status` | `python3 scripts/ctl.py status` | `nginx -s status` | pid、地址、版本、站点数、生效端口 |

```text
> python scripts\ctl.py status
[ok] 运行中  pid 34248  http://127.0.0.1:8000  v0  5 个站点  代理端口 80,8080,8082,8085,13306

> python scripts\ctl.py start
[!] 已经在运行了：pid 34248，控制台 http://127.0.0.1:8000
    重载配置：reload.bat
    停止服务：stop.bat
```

为什么要有这层：双击两次 `start.bat` 会撞端口，原来的表现是一屏 uvicorn 的
`[Errno 10048] error while attempting to bind on address`，看不出该怎么办。现在 `start` 先探 `/api/health`：
在跑就提示去 `reload`/`stop`；端口被别的程序占就说清是「别的程序」并给出换端口与查占用的命令。

实现要点：

- 主进程（`main.py`）不再用 `uvicorn.run`，改成 `uvicorn.Config` + `uvicorn.Server`，把 server 句柄挂到 `app.state.server`，`/api/shutdown` 置 `should_exit` 即可优雅收尾（`Application shutdown complete` 后正常退出，不截断在途请求）。
- 启动时写 `data/nginxview.pid`（pid / host / port / started_at），退出时只删自己写的那个。
- `/api/reload`、`/api/shutdown` 免登录，但只认**真实对端地址**为 `127.0.0.1`/`::1`，不读 `X-Forwarded-For`，从其它机器调用一律 403；`start` 用 `data/nginxview.pid` + `/api/health` 双判活，pid 文件丢了也能靠健康检查识别。
- 控制台改配置本来就是「写库即生效」，`reload` 的用途是：手工改了 SQLite、外部脚本批量写库、或想确认内核快照与库一致。

---

## 3. 架构

### 3.1 一个进程，两层职责

```text
                    ┌──────────────── 同一个进程（asyncio 事件循环）────────────────┐
   浏览器 ──────────►│ 控制面 FastAPI  /api/*   改配置 → SQLite → 重建快照 → 原子替换  │
                    │        │                                                   │
                    │        ▼                                                   │
                    │   Snapshot（不可变配置快照）                                │
                    │        │                                                   │
   业务流量 ────────►│ 数据面 aiohttp 监听端口池 → 站点匹配 → 路由匹配 → 负载均衡 ──┼──► 上游服务
                    │        │            （超时 / 头注入 / IP 过滤 / 静态文件 / TCP）│
                    │        ▼                                                   │
                    └──── 日志队列 → 批量落库    指标 → 内存聚合 ───────────────────┘
```

- **数据面**只用 aiohttp 的 server + client，请求体流式转发（64KB 一块），不会把大文件读进内存。
- **控制面**是 FastAPI，只碰 SQLite 和快照，不参与转发。
- 两者解耦的接口就是 `Snapshot`：引擎只认快照，控制面只管「写库 + 让引擎重建快照」。所以将来要把数据面拆成独立进程是改装配代码，不是重写。

### 3.2 一次请求经过什么

```text
客户端
  │  TCP
  ▼
端口池（engine 里每个 listen 端口一个 aiohttp server，增删端口不重启）
  │
  ▼ 按 Host 头匹配站点（支持 *.example.com 通配）
站点 site: kind = http / static / spa / redirect / fastcgi / tcp / udp / mail
  │
  ├─ http     → 取路由（最长前缀优先），选上游（round_robin / weighted / ip_hash）
  │              → 熔断检查（连续失败 max_fails 次摘除 fail_timeout 秒）
  │              → 建/复用连接，注入请求头，流式转发
  │
  ├─ static   → 本地目录（index 顺序、autoindex、点文件屏蔽）
  ├─ spa      → 目录 + history 回退（找不到的路径回 index.html，缺静态资源仍 404）
  ├─ redirect → 整站跳转（301/302/303/307/308，可保留原路径与查询串）
  ├─ fastcgi  → 交给 PHP-FPM（CGI 参数编解码，响应头/正文解析回来）
  ├─ tcp      → 四层透传（数据库端口转发，不做 TLS 卸载）
  ├─ udp      → UDP 报文转发（每个客户端地址一条上游会话，空闲回收）
  └─ mail     → SMTP / IMAP / POP3 四层透传（STARTTLS 由两端自行协商）
  │
  ▼
响应回写（响应头注入、Content-Length 修正）→ 记一条日志 + 打点 → 客户端
```

TCP / UDP / 邮件站不在 HTTP 端口池里，由 `TcpProxy` / `UdpProxy` 单独监听；HTTP 与它们端口互斥但 UDP 与 TCP 命名空间独立。

### 3.3 配置怎么生效

```text
网页表单 → PATCH /api/sites/{id} → 校验（parse_options）
        → 写 sites/routes 表
        → store 触发 reload → 重建 Snapshot（纯函数，读全部站点/路由/证书）
        → engine 原子替换当前快照
        → 下一个请求就走新配置（在途请求仍走旧快照，不会被打断）
```

### 3.4 模块清单

| 文件 | 行数 | 干什么 |
|---|---|---|
| `config.py` | ~460 | `Site` / `Route` / `Upstream` / `Snapshot` 数据结构与匹配逻辑、server 参数校验（含 `fcgi_params` 参数名规范化与合法字符校验、自动参数名单 `FCGI_AUTO_PARAMS`、basic auth 口令转 `{SHA}`） |
| `engine.py` | ~545 | 代理内核：端口池、快照热替换、流式转发与流式 gzip、超时、头注入、方法/鉴权/限流限连前置检查、WebSocket 分流 |
| `static.py` | ~150 | 本地目录与 SPA 回退、目录列表、点文件拦截、`{home}` 根目录解析、静态文件流式压缩 |
| `compress.py` | ~60 | gzip 判定（`gzip` / `gzip_types` / `gzip_min_length`）与流式压缩器 |
| `limits.py` | ~50 | `limit_req` 漏桶（`rate_limit_rps` / `rate_limit_burst`）与 `limit_conn` 并发计数 |
| `access.py` | ~60 | `auth_basic` 校验（401 + `WWW-Authenticate`）与 `allow_methods`（405 + `Allow`） |
| `wsproxy.py` | ~120 | WebSocket 升级透传：双向帧桥接、子协议协商、上游握手失败回 502 |
| `fastcgi.py` | ~190 | FastCGI RESPONDER 客户端：参数/记录编解码、CGI 头解析、`unix:` 套接字 |
| `tcpproxy.py` | ~210 | 四层 TCP 转发、活跃连接统计 |
| `udpproxy.py` | ~215 | UDP 转发：按客户端地址建会话、空闲回收、端口重绑指纹 |
| `balancer.py` | ~155 | 三种调度策略、被动熔断、主动健康探测 |
| `certs.py` | ~215 | 证书导入（PEM/PFX）、SNI 单端口多证书、自签兜底 |
| `logs.py` | ~140 | 访问日志队列 + 批量落库 + 采样 |
| `metrics.py` | ~160 | 累计量、RPS、P95/P99、状态码/方法/域名/延迟直方图 |
| `store.py` | ~575 | SQLite（WAL）：建表、迁移、CRUD、设置、账号记录 |
| `auth.py` | ~220 | PBKDF2 口令哈希、HMAC 会话、失败限速 |
| `api.py` | ~800 | FastAPI 控制面：站点/路由/证书/日志/指标/设置/鉴权 + 鉴权中间件 + 本机运维口（reload/shutdown） |
| `runtime.py` | ~40 | 跨平台事件循环（Linux 优先 uvloop）、权限提示 |
| `main.py` | ~185 | CLI 入口（`--host/--port/--bind/--home/--db/--version`）、冻结感知、pid 文件与 server 句柄 |
| `__init__.py` | 56 | 自动把 `vendor/<平台>-cp<版本>` 挂到 `sys.path` |

前端 4 个页面组件 + 5 个视图 + 5 个可复用组件（`Chart` 手写 SVG、`Modal`、`OptionsForm`、`HeadersEditor`、`ConfirmModal`），无 UI 库、无图表库，构建产物 ~165KB JS。删除类危险操作统一走 `confirm.js` 的 Promise 化确认框（`await confirmDialog(msg, {title, okText})`），不用浏览器原生 `confirm`，避免阻塞渲染进程。

### 3.5 数据模型（SQLite，WAL）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `sites` | `name`(唯一)、`hosts`、`listen`、`tls`、`enabled`、`kind`、`options` | 一个站点 = 一组监听端口 + 一组域名；`options` 存 server 级参数 JSON |
| `routes` | `site_id`、`path_prefix`、`strip_prefix`、`upstreams`、`strategy`、`health_path`、`max_fails`、`fail_timeout` | 一个站点下多条路由，按前缀长度倒序匹配 |
| `certs` | `domain`、`domains`、`cert_path`、`key_path`、`not_after` | 证书文件落在 `data/certs/`，库里只存路径 |
| `access_logs` | `ts`、`host`、`method`、`path`、`status`、`duration_ms`、`size`、`upstream`、`client_ip`、`route`、`ua` | 明细日志，可配采样与保留天数 |
| `settings` | `k`、`v` | 全局设置；`k='auth'` 存管理员口令哈希与会话密钥（不进设置接口） |

---

## 4. 功能清单

### 4.1 八类站点（在线新增/修改/删除）

| 类型 | 用途 | 关键参数 |
|---|---|---|
| HTTP 端口代理 | 普通反向代理 | 路由前缀、上游列表、调度策略、健康探测路径 |
| 本地文件夹 | 把目录原样挂成 HTTP 服务 | `root`、`index_files`、`autoindex`、`hide_dotfiles` |
| Web 服务（键名 `spa`） | 把目录当网站发布：前端 dist、文档站、任意静态文件 | 上面全部 + `spa_fallback`（未命中回 `index.html`） |
| 跳转站点 | 80→443、老域名→新域名、站点下线兜底 | `redirect_to`、`redirect_code`（301/302/303/307/308）、`keep_path` |
| FastCGI / PHP | 老 PHP 站点直挂 PHP-FPM | `target`（`host:port` 或 `unix:/path`）、`root`、`fcgi_index`、`fcgi_params` |
| TCP 转发 | 数据库、Redis 等四层端口 | `target`（host:port） |
| UDP 转发 | DNS / NTP / Syslog | `target`、`read_timeout`（空闲回收） |
| 邮件代理 | SMTP / IMAP / POP3 | `target`、空闲超时、IP 白名单 |

对应 nginx：`http{}` → `http` / `static` / `spa` / `redirect` / `fastcgi`；`stream{}` → `tcp` / `udp`；`mail{}` → `mail`。

后两类「目录型」站点（`static` / `spa`）**没有上游概念**：请求直接走 `root` 指向的本机目录，默认尝试 `index.html`；`spa` 在路径没有扩展名且开了 `spa_fallback` 时回退首页，前端 history 路由刷新不会 404。`redirect` 与 `fastcgi` 同样不查路由（整站跳转、整站交给 PHP-FPM）。控制台不为这些类型渲染路由卡片，通过 API 硬建路由会返回 400（避免留下永远不生效的配置）。

端口互斥：UDP 与 TCP/HTTP 命名空间独立（`53/udp` 与 `53/tcp` 可并存）；同一端口两条 UDP、`tcp`/`mail` 与 HTTP 站同端口会拒绝并提示占用方类型；HTTP 站之间还区分 TLS 与明文。

`root` 支持 `{home}` 占位符（项目根，优先取 `NGINXVIEW_HOME`，否则取启动目录）与 `~`；每次读站点列表都会解析成绝对路径并判断目录是否存在（`root_path` / `root_exists` 两个字段），不存在时前端标红提示，避免迁机器后出现「配置看着对、请求全 404」。

### 4.2 server 级参数（参考 nginx 语义，保存时校验）

| 参数 | 对应 nginx | 说明 |
|---|---|---|
| `client_max_body_size` | `client_max_body_size` | 请求体上限，0 = 不限，超限回 413 |
| `connect_timeout` / `read_timeout` | `proxy_connect_timeout` / `proxy_read_timeout` | 连上游、等响应的超时秒数 |
| `allow_ips` / `deny_ips` | `allow` / `deny` | 先黑后白，命中 deny 直接 403 |
| `request_headers` | `proxy_set_header` | 追加/覆盖给上游的请求头 |
| `response_headers` | `add_header` | 追加给客户端的响应头 |
| `access_log` | `access_log off` | 该站是否记明细日志（指标仍统计） |
| `root` / `index_files` / `autoindex` | `root` / `index` / `autoindex` | 静态站 |
| `spa_fallback` / `hide_dotfiles` | `try_files ... /index.html` 等 | SPA 站 |
| `target` | `proxy_pass`（stream）/ `fastcgi_pass` | TCP / UDP / 邮件 / FastCGI 站 |
| `redirect_to` / `redirect_code` / `keep_path` | `return 301 …` | 跳转站 |
| `root` / `fcgi_index` / `fcgi_params` | `root` / `fastcgi_index` / `fastcgi_param` | FastCGI 站（`SCRIPT_FILENAME` = `root` + 请求路径，自动带 `REDIRECT_STATUS=200`） |
| `allow_methods` | `limit_except` 的反向写法 | 方法白名单，空 = 不限；不在名单里回 405 并带 `Allow` 头 |
| `basic_auth_users` / `basic_auth_realm` | `auth_basic` / `auth_basic_user_file` | 站点级账号口令；口令入库存 `{SHA}`（htpasswd 同格式），不落明文 |
| `gzip` / `gzip_types` / `gzip_min_length` / `gzip_level` | `gzip` / `gzip_types` / `gzip_min_length` / `gzip_comp_level` | 响应压缩，代理与静态文件都支持流式压；`text/html` 永远算在内 |
| `rate_limit_rps` / `rate_limit_burst` / `rate_limit_status` | `limit_req` | 按「站点 + 客户端 IP」的漏桶限速，桶满即拒（等价 `nodelay`） |
| `conn_limit` | `limit_conn` | 单 IP 并发上限，超了回 `rate_limit_status`（默认 503） |

头配置不是文本框：头名按用途分组下拉，值有固定取值的给下拉、没固定结构的给输入框，也能选「自定义」现填；同名头大小写不敏感判重并红框提示。

`fcgi_params` 走同一套交互：参数名从预设下拉选（HTTPS / APP_ENV / APP_DEBUG / REDIRECT_STATUS / PATH_INFO / PHP_VALUE / PHP_ADMIN_VALUE / PHP_IDE_CONFIG / REQUEST_TIME_FLOAT + 自定义），值有枚举的给下拉、没枚举的给输入框；「HTTPS + 运行环境」「PHP 调试参数」「Laravel / ThinkPHP」三个按钮一键铺一组（已存在的键跳过，不覆盖手填值）。保存时后端把名字统一大写、只允许字母数字下划线，重名后者覆盖前者；自动生成的标准参数（`SCRIPT_FILENAME`、`QUERY_STRING`、`REQUEST_METHOD` 等）可以被同名条目覆盖，所以写死 `HTTPS=on` 这种是可行的。前端对名字即时校验，非法名红框 + 行内提示，后端同时兜底拒绝（避免绕过前端）。

### 4.3 负载均衡与容错

- 策略：`round_robin`（默认）/ `weighted` / `ip_hash`。
- 被动熔断：某个上游连续失败 `max_fails` 次 → 摘除 `fail_timeout` 秒，再半开重试。
- 主动探测：按设置的间隔探 `health_path`，概览页「上游健康」表实时显示。
- 失败语义：连不上上游 / 上游断开 → 502；上游超时 → 504；所有上游都被熔断 → 503（`no healthy upstream`）。日志里的 `upstream` 列会标出是哪台失败。

### 4.4 TLS

- 上传 PEM（证书 + 私钥）或 PFX，自动解析域名与到期时间。
- 单端口多证书：SNI 回调按域名挑 `SSLContext`，没匹配到用自签兜底/直接拒绝由你配。
- 加域名、换证书即时生效，不用重启。

### 4.5 日志与指标

- 日志异步队列 + 批量事务落库（默认 200 条或 1 秒），采样率可调，压测下 `dropped=0`。
- 指标：累计请求、RPS、P95/P99、错误率、出入流量、TCP 活跃连接、状态码分布、方法分布、延迟直方图、热门域名、站点类型构成、最近 5xx。
- 概览页一次 `/api/overview` 拿全，3 秒轮询，不拼多个请求。

### 4.6 控制台鉴权

- 首次访问创建管理员；本机直连可直接建，监听对外地址时需启动日志里的 setup token 或 `NGINXVIEW_ADMIN_PASSWORD`。
- 会话 Cookie `nv_session`：HttpOnly、SameSite=Lax、HTTPS 下自动 `Secure`；默认 12 小时，可调，快过期自动续期。
- 改密码 → `ver+1`，所有旧会话（含其它设备）立即失效。
- 同 IP 5 次密码错误冷却 300 秒。

### 4.7 全局设置

日志开关/采样/保留天数/批量大小/刷盘间隔、健康检查开关/间隔/超时、新站点默认参数（体积上限、连接与读超时、是否记日志）、会话时长、数据库规模与清空日志、改密码。

### 4.8 主题

侧栏底部一个按钮在浅色 / 暗色之间切换，选择写进 `localStorage`（`nginxview-theme`），刷新与重新登录都保持。实现方式是 `<html data-theme="light">` 整组覆盖 `style.css` 里的 CSS 变量（背景、面板、边框、文字、状态色、阴影、输入框底色），组件里不再写死颜色；图表保留固定配色，浅色下同样可辨。

### 4.9 压缩 / 限流限连 / 站点鉴权 / WebSocket

这四块是「对着 nginx 常用指令补的」，都在站点面板里配，保存即生效：

- **gzip**：代理响应边转发边压（`zlib` 流式，不把响应攒进内存），静态文件边读边压。判定顺序对齐 nginx：先看客户端 `Accept-Encoding`，再看状态码（1xx/204/304 跳过）、`HEAD` 跳过、上游已带 `Content-Encoding` 跳过、`Range` 请求跳过、类型不在 `gzip_types` 跳过、长度小于 `gzip_min_length` 跳过。压过的响应去掉 `Content-Length`（改 chunked）并补 `Vary: Accept-Encoding`。
- **limit_req**：按「站点 + 客户端 IP」的漏桶，`rate_limit_rps` 是每秒令牌数、`rate_limit_burst` 是桶容量；桶满立刻拒（等价 nginx 的 `nodelay`），返回 `rate_limit_status`（503 或 429），带 `Retry-After`。计数表超过 8192 条时顺手清理 60 秒没动的 key。
- **limit_conn**：同一来源并发超过 `conn_limit` 直接拒，连接结束自动释放；WebSocket 这类长连接也占名额。
- **auth_basic**：站点级账号，口令保存时算成 htpasswd 的 `{SHA}`，库里没有明文；没带凭据回 401 + `WWW-Authenticate: Basic realm="…"`，多个用户任一对即可。前端口令框永远是空的，「已设置，留空不改」。
- **allow_methods**：勾选即白名单，其它方法回 405 并带 `Allow` 头；一个都不勾表示不限制。
- **WebSocket**：`http` 站识别 `Upgrade: websocket` 后不再走普通转发，而是先连上游、再和客户端握手，然后双向桥接文本/二进制帧，子协议透传，ping/pong 由两侧 aiohttp 各自接管。上游握手失败回 502，访问日志记 `101`、路由列标 `(ws)`。

---

## 5. 部署

### 5.1 方式对比

| 方式 | 体积 | 需要什么 | 启动 | 适用 |
|---|---|---|---|---|
| 源码 + 内置 vendor | 项目 ~160MB（vendor 101.7MB：win 3 个版本 + linux 1 个） | Python 3.11 / 3.12 / 3.13（Windows）或 3.13（Linux） | `start.bat` / `./start.sh` | 迁移、内网自助部署 |
| 单文件 exe | 21.7MB | 无 | `nginx-view.exe --port 8000` | Windows 分发 |
| Linux 单文件 | ~25MB | 无（glibc 2.17+） | `./nginx-view --port 8000` | 无 Python 的 Linux |
| systemd 服务 | 同上 | 同上 | `systemctl start nginx-view` | 长期后台 |
| Docker | 镜像 ~120MB | Docker | `docker compose up -d` | 容器化环境 |

### 5.2 迁移到另一台机器（不依赖本地环境）

目标机只需要**一个 Python 3.11+ 解释器**，第三方库全部在项目里。

```text
1. 整个目录拷过去（不要拷 .venv、node_modules、data\ 看你是否要带配置）
2. 确认目标机的 Python 版本：python -V
3. vendor\ 里已带 win-cp311 / win-cp312 / win-cp313（Windows）和 linux-cp313（Linux glibc）：
   目标机是这几个版本之一就不用再装任何东西；
   是别的版本（比如 Linux 上的 3.11）就补一份，需要联网：
     python scripts/vendor.py --platform current --python 311
4. 启动：start.bat  /  ./start.sh
5. 想确认环境对不对：python scripts/boot.py --doctor
```

`start.bat` / `start.sh` 做的事：

1. 找本机任意一个 Python 3.11+；
2. 转给 `scripts/ctl.py start`：先探 `/api/health` 看有没有实例在跑、端口是否被别的程序占用；
3. 交给 `scripts/boot.py`：如果当前解释器没有配套 `vendor` 目录，会**自动换到有配套目录的另一个 Python**（例如机器上只有 3.11 和 3.13，vendor 是 cp313，就自动用 3.13）；
4. 都没有配套目录时，退回用本机已装的包并打印警告；
5. 挂 `src` + `vendor/...` 到 `sys.path`，启动服务。

启动日志开头会写依赖来源，一眼能看出用的是项目内置还是本机环境：

```text
[i] 依赖来源 项目内置 vendor/win-cp311-x64
[i] 控制台 http://127.0.0.1:8000  —— 首次启动要编译依赖，等 10 秒左右
```

依赖目录不匹配时的提示（不会再只抛一个 `ModuleNotFoundError` 就完事）：

```text
[x] 当前 Python 3.11 缺依赖：aiohttp
    vendor/ 里没有 win-cp311-x64，只有：linux-cp313-x64, win-cp312-x64, win-cp313-x64
    1) 给这个版本补一份依赖：python scripts/vendor.py --platform current --python 311
    2) 换一个已有配套 vendor 的 Python 启动
```

### 5.3 Windows 交给别人跑

```text
dist\nginx-view.exe 放进任意空目录 → 双击或命令行 --port 8000 → 自动生成 data\
```

### 5.4 Linux 装成服务

```bash
bash packaging/build.sh            # 产出 dist/nginx-view（需要本机有 Python 3.11+）
sudo bash packaging/install-linux.sh
# 配置文件：/etc/nginx-view/nginx-view.env
# 数据目录：/var/lib/nginx-view
systemctl status nginx-view
journalctl -u nginx-view -f
```

装成 systemd 服务后，启停用 `systemctl start|stop|restart nginx-view`；只想重载配置不必重启，在本机执行
`./reload.sh` 或 `python3 scripts/ctl.py reload` 即可（等同 `nginx -s reload`）。
用手工方式（`./start.sh`）跑的时候，`data/nginxview.pid` 会记录进程号，`./stop.sh` 靠它优雅收尾。

要在 80/443 上监听，`packaging/nginx-view.service` 已给 `CAP_NET_BIND_SERVICE`，用非 root 用户也能绑低端口。

### 5.5 Docker

```bash
export NGINXVIEW_ADMIN_PASSWORD='换成你的强密码'
docker compose up -d
```

`./data` 挂到容器 `/data`；站点端口要在 `docker-compose.yml` 的 `ports` 里逐个映射；「本地文件夹」类站点需把宿主目录挂进容器，站点里填容器内路径。

### 5.6 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `NGINXVIEW_ADMIN_HOST` / `--host` | `127.0.0.1` | 控制台监听地址 |
| `NGINXVIEW_ADMIN_PORT` / `--port` | `8000` | 控制台端口 |
| `NGINXVIEW_BIND` / `--bind` | `0.0.0.0` | 代理端口（数据面）绑定地址 |
| `NGINXVIEW_HOME` / `--home` | exe 同级 / 项目根 | 数据目录，SQLite 与证书都在这 |
| `NGINXVIEW_DB` / `--db` | `<home>/data/nginxview.db` | 单独指定库文件 |
| `NGINXVIEW_ADMIN_USER` / `_PASSWORD` | 空 | 首次启动自动建管理员 |
| `NGINXVIEW_COOKIE_SECURE` | 自动 | 强制会话 Cookie 带 `Secure`（前面挂 HTTPS 但本进程是 http 时用） |
| `NGINXVIEW_AUTH` | `on` | `off` 关闭控制台鉴权，仅调试/内网 |
| `NGINXVIEW_WEB` | 自动探测 | 指定前端产物目录 |

### 5.7 生产建议

- 控制台别直接裸奔公网：前面挂一层 HTTPS（Nginx/Caddy/云 LB），本服务绑 `127.0.0.1`，反代要透传 `Cookie` 和 `X-Forwarded-For`（登录限速按这个头算来源）。
- 数据备份只要拷 `data/`（SQLite 用 WAL，拷之前 `VACUUM INTO` 或停服务更稳）。
- 单进程模型：热点场景按端口/域名拆多实例，配置可以共用同一个 SQLite（注意端口不能重复监听）。

---

## 6. 排障

| 现象 | 先看什么 |
|---|---|
| 页面打不开 | 端口是否被占；`start.bat` 的报错；`python scripts/boot.py --doctor` |
| `[Errno 10048]` / `address already in use` | 已有实例在跑或端口被别程序占：`python scripts\ctl.py status`；重载用 `reload.bat`，停用 `stop.bat` |
| `stop.bat` 说未运行但端口仍被占 | pid 文件丢失（进程不是标准方式起的）：`netstat -ano \| findstr :8000` 查 pid 后 `taskkill /PID <pid> /F` |
| `reload` 后没变化 | 看返回值里的 `version` 是否增长；控制台改站本来就即时生效，`reload` 只负责重读库 |
| 启动报缺包 / 版本不对 | `vendor/` 里有没有当前平台+版本的目录；重跑 `scripts/vendor.py` |
| 站点 502 | 上游没起、`connect_timeout` 太小；概览页「上游健康」 |
| 站点 504 | 上游慢，调大 `read_timeout`（默认 60s） |
| 上传 413 | 调大 `client_max_body_size`（0=不限） |
| 403 | 命中 `deny_ips`，或静态站访问了点文件 |
| 登录 429 | 密码错太多次，等 5 分钟；或重启服务清冷却 |
| 忘了密码 | `python scripts/reset_password.py 新密码`（不需要原密码，等于有 shell 就有权限） |
| 端口改不了 | 被别的进程占用；低于 1024 需要 root 或 `CAP_NET_BIND_SERVICE` |

---

## 7. 已知限制

- 不做 `rewrite`、`if`、`map`、变量插值（头里只能写字面量，没有 `$host` 这类变量）。
- TCP 站只透传四层，不卸载 TLS。
- 不支持 HTTP/2；协议升级只做了 WebSocket（`Upgrade: h2c` 之类不处理）。
- 没有 `proxy_cache`（不经本进程做响应缓存，缓存交给前端/上游 `Cache-Control`）。
- `limit_req` 是 `nodelay` 语义（超限立刻拒），不做排队等待；计数在进程内存里，重启归零。
- `gzip` 不支持 `brotli` 与 `gzip_static`（预先压好的 `.gz` 不会被优先使用），也不返回 304 的条件压缩协商。
- 单管理员模型，无多用户与权限分级；站点级 `auth_basic` 的账号与「控制台管理员」是两套。
- 单进程；没有集群/端口漂移。

---

## 8. 开发与验证

```bash
# 端到端验证（自己起临时实例、独立数据目录，不碰 data/nginxview.db）
python scripts\verify_sites.py       # 139 项：8 类站点 + gzip/鉴权/限流限连/WebSocket/校验/运维口
python scripts\verify_auth.py        # 29 项：控制台鉴权与优雅退出
python scripts\verify_sites.py -k 扩展   # 只跑 HTTP 扩展那组

# 生命周期自测（对着正在跑的实例，不需要 pytest）
python scripts\ctl.py status
python scripts\ctl.py reload
python scripts\ctl.py stop
```

# 冒烟：每个脚本自己起临时端口，不碰正在跑的实例
python scripts\smoke.py            # 基础转发
python scripts\smoke_lb.py         # 负载均衡
python scripts\smoke_tls.py        # TLS 握手
python scripts\smoke_logs.py       # 日志与指标
python scripts\smoke_web.py        # 控制台 23 项（含登录链路）

# 前端
cd web && npm install && npm run dev     # 5173，/api 代理到 8000
cd web && npm run build                  # 产物给后端挂载

# 依赖重新打包（换版本/换平台时）
python scripts\vendor.py --platform all

# 打包
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
bash packaging/build.sh
```

---

## 9. 目录速查

```text
nginx-view/
├─ start.bat / start.sh          启动器
├─ stop.bat / stop.sh            停止
├─ reload.bat / reload.sh        重载配置
├─ requirements.txt              锁定的依赖清单
├─ vendor/                       内置依赖（win-cp311/312/313-x64、linux-cp313-x64）
├─ src/nginxview/                后端（模块见 3.4）
├─ web/                          Vue3 前端（src 源码 + dist 产物）
├─ tests/                        pytest 用例（97 + 5 个运维口用例）
├─ scripts/                      boot.py（启动引导/诊断）· ctl.py（start/stop/reload/status）
│                                vendor.py（打依赖）· reset_password.py · smoke*.py · demo_upstream.py
├─ packaging/                    build.ps1 / build.sh / systemd / install-linux.sh
├─ docs/screens/                 控制台截图（本机用，已写进 .gitignore，不进仓库）
├─ Dockerfile / docker-compose.yml
├─ README.md                     安装与参数速查
└─ data/                         运行时生成：nginxview.db、certs/、nginxview.pid
```
