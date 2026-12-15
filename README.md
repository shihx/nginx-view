# nginx-view

用 Python 复刻 nginx 常用的反向代理能力，但**不写 nginx.conf**：所有站点、路由、上游、证书、超时、限流、请求/响应头都在浏览器里配，保存即热生效，不用 reload、不重启、不断连。

- 控制面：FastAPI + Vue3 单页控制台（概览 / 站点 / 证书 / 日志 / 设置）
- 数据面：aiohttp 自研代理内核，同进程内监听多个端口，HTTP / 静态目录 / SPA / TCP 四类站
- 存储：标准库 sqlite3（WAL），配置与访问日志都在一个库里
- Windows 与 Linux 通用，打包后是单个可执行文件

## 快速开始

> 详细架构、功能与部署说明见 [PROJECT.md](PROJECT.md)。

### 0) 拷来就能跑（推荐，依赖库在项目里）

项目自带 `vendor/`（第三方库按「平台 + Python 小版本」分目录），目标机只要有一个 Python 3.11 / 3.12 / 3.13 就不需要 `pip install`：

```bat
start.bat                              :: Windows，默认 127.0.0.1:8000
start.bat --host 0.0.0.0 --port 8000
```
```bash
chmod +x start.sh && ./start.sh --host 0.0.0.0 --port 8000   # Linux / macOS
```

启动器会自己挑版本对得上的 Python（机器上 3.11/3.12/3.13 哪个有配套 vendor 就用哪个），并把 `src` 与 `vendor` 挂到 `sys.path`。启动时直接告诉你用的哪份依赖和控制台地址：

```text
[i] 依赖来源 项目内置 vendor/win-cp311-x64
[i] 控制台 http://127.0.0.1:8000  —— 首次启动要编译依赖，等 10 秒左右
```

换机器/换 Python 版本后重新生成依赖：

```bash
python scripts/vendor.py --platform current     # 只做当前平台
python scripts/vendor.py --platform all         # win-amd64 + linux-x86_64 都做
python scripts/boot.py --doctor                 # 环境诊断：版本、vendor、前端、端口
```

### 0.1) 启动 / 停止 / 重载（对着 nginx 的用法）

| 想做的事 | Windows | Linux / macOS | 等价 nginx |
| --- | --- | --- | --- |
| 启动 | `start.bat` | `./start.sh` | `nginx` |
| 停止 | `stop.bat` | `./stop.sh` | `nginx -s stop` |
| 重载配置 | `reload.bat` | `./reload.sh` | `nginx -s reload` |
| 看状态 | `python scripts\ctl.py status` | `python3 scripts/ctl.py status` | `nginx -s status`（官方是 stub） |

```text
> python scripts\ctl.py status
[ok] 运行中  pid 34248  http://127.0.0.1:8000  v0  5 个站点  代理端口 80,8080,8082,8085,13306
[ok] 配置已重载：v3，5 个站点生效
> python scripts\ctl.py start
[!] 已经在运行了：pid 34248，控制台 http://127.0.0.1:8000
    重载配置：reload.bat
    停止服务：stop.bat
```

几个要点：

- Linux 上第一次用先给执行权限：`chmod +x start.sh stop.sh reload.sh`（文件是 LF 换行，可直接用）。
- `start` 会先探 `/api/health`。已经在跑就直接告诉你去 `reload` / `stop`，不会再抛 `[Errno 10048]`；端口被别的程序占了会说清是谁占的、怎么换端口。
- `reload` 只重建配置快照（重读 SQLite、重载证书、换快照），**不重启进程、不断开在途连接**。控制台改站本来就是写库即生效，`reload` 用于「别人改了库 / 手工改库 / 想确认快照和库一致」。
- `stop` 走 `POST /api/shutdown` 让 uvicorn 优雅退出（12 秒不退再强杀进程），pid 文件是 `data/nginxview.pid`。
- 这两个运维接口**只认本机回环地址**，不信 `X-Forwarded-For`；从别的机器调会得到 403。

### 1) 源码跑（开发用，venv）

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate        Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

cd web && npm install && npm run build && cd ..   # 只第一次需要，产物在 web/dist
nginx-view --port 8000                            # 或 python -m nginxview.main --port 8000
```

打开 <http://127.0.0.1:8000>。数据落在 `./data/nginxview.db`。

### 2) 单文件 exe（Windows）

```powershell
& .\packaging\build.ps1            # 会先 npm run build，再 PyInstaller onefile
.\dist\nginx-view.exe --port 8000
```

产物约 21 MB，前端页面已经打进 exe。把它拷到任意空目录双击/命令行启动即可，首次运行会在旁边建 `data\`（SQLite + 证书）。

### 3) Linux 二进制 + systemd

```bash
bash packaging/build.sh                      # 产出 dist/nginx-view
sudo bash packaging/install-linux.sh dist/nginx-view
```

脚本会建 `nginxview` 系统用户、`/var/lib/nginx-view` 数据目录、`/etc/nginx-view/nginx-view.env` 配置，并 `enable --now` 服务。默认 `CAP_NET_BIND_SERVICE`，所以非 root 也能监听 80/443。

### 4) Docker

```bash
docker compose up -d --build
# 或
docker build -t nginx-view:0.1.0 .
docker run -d --name nginx-view -p 127.0.0.1:8000:8000 -p 8080:8080 -v $PWD/data:/data nginx-view:0.1.0
```

容器内数据目录是 `/data`；需要「本地文件夹」类站点时把宿主目录挂进容器，站点里填容器内路径（如 `/srv/www`）。

## 命令行参数

```text
nginx-view [--host 127.0.0.1] [--port 8000] [--bind 0.0.0.0]
           [--home <数据目录>] [--db <sqlite 路径>] [--version]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 控制台监听地址。**当前没有登录鉴权**，对外暴露请自己加反代 + 认证 |
| `--port` | `8000` | 控制台端口 |
| `--bind` | `0.0.0.0` | 数据面（站点代理端口）绑定地址 |
| `--home` | exe 同级 / 项目根 | 数据目录，存放 `data/nginxview.db` 与证书 |
| `--db` | `<home>/data/nginxview.db` | 单独指定库文件 |

等价环境变量：`NGINXVIEW_ADMIN_HOST`、`NGINXVIEW_ADMIN_PORT`、`NGINXVIEW_BIND`、`NGINXVIEW_HOME`、`NGINXVIEW_DB`、`NGINXVIEW_WEB`（自定义前端 dist 目录，Docker 里用它）。

## 站点类型

| 类型 | API 值 | 干什么 | 关键参数 |
|---|---|---|---|
| HTTP 端口代理 | `http` | 按域名 + 路径转发到上游，可多台上游负载均衡 | 上游、策略、剥离前缀、健康检查 |
| 本地文件夹 | `static` | 把目录原样发布（图片、下载、文档），可开目录列表 | `root`、`index_files`、`autoindex`、`hide_dotfiles` |
| Web 服务 | `spa` | 把本机目录当网站发布（前端 dist、文档站），默认回 `index.html`，前端路由刷新不 404 | `root`、`spa_fallback`、`index_files` |
| 跳转站点 | `redirect` | 整站跳转：80→443、老域名→新域名、站点下线兜底 | `redirect_to`、`redirect_code`、`keep_path` |
| FastCGI / PHP | `fastcgi` | 把请求交给 PHP-FPM（等价 `fastcgi_pass`） | `target`（`host:port` 或 `unix:/path`）、`root`、`fcgi_index`、`fcgi_params` |
| TCP / 数据库 | `tcp` | 四层透传（MySQL 13306 → 3306 这类） | `target`、`allow_ips`/`deny_ips`、空闲超时 |
| UDP 转发 | `udp` | DNS / NTP / Syslog 等 UDP 服务转发，按客户端地址维护上游会话 | `target`、`read_timeout`、`allow_ips`/`deny_ips` |
| 邮件代理 | `mail` | SMTP / IMAP / POP3 四层透传，STARTTLS 由客户端与上游直接协商 | `target`、空闲超时、`allow_ips`/`deny_ips` |

对应 nginx 的三大块：`http{}` 由 `http` / `static` / `spa` / `redirect` / `fastcgi` 覆盖，`stream{}` 由 `tcp` / `udp` 覆盖，`mail{}` 由 `mail` 覆盖。

`static` 与 `spa`（界面上叫「本地文件夹」「Web 服务」）**不需要上游、也不配路由**：请求直接落到 `root` 指向的本机目录，命中文件就返回，未命中时 `static` 看有没有 `index`/`autoindex`，`spa` 在开了 `spa_fallback` 且路径没扩展名时回退 `index.html`。`redirect` / `fastcgi` 也不走路由（整站跳转、整站交给 PHP-FPM）。通过 API 给这些站建路由会直接 400。内部键名仍是 `spa`，历史数据不受影响。

端口规则：UDP 与 TCP/HTTP 是两套命名空间，`53/udp` 与 `53/tcp` 可以同时开；同一端口两条 UDP、或 `tcp`/`mail` 与 HTTP 站同端口会拒绝，并提示占用方类型。HTTP 站之间还会区分 TLS 与明文。

`root` 三种写法：绝对路径（`D:\site\dist`、`/var/www/html`）、`{home}/web/dist`（`{home}` = 项目根，start 脚本所在目录）、相对启动目录的路径。迁移机器建议用 `{home}`，换机器不用改配置；目录不存在时站点列表会标红「目录不存在」，请求返回 404。

八类站共用 server 级参数（全部在线可改）：

| 参数 | 对应 nginx | 说明 |
|---|---|---|
| `client_max_body_size` | `client_max_body_size` | 请求体上限，0 = 不限；超限流式拦截返回 413，不落盘 |
| `connect_timeout` | `proxy_connect_timeout` | 连上游超时，回 502 |
| `read_timeout` | `proxy_read_timeout` | 上游响应超时，回 504；TCP / UDP / 邮件站同时是空闲超时 |
| `allow_ips` / `deny_ips` | `allow` / `deny` | 支持单 IP 与 CIDR，deny 优先，allow 为空即不限 |
| `request_headers` | `proxy_set_header` | 追加/覆盖给上游的请求头 |
| `response_headers` | `add_header` | 追加/覆盖给客户端的响应头 |
| `access_log` | `access_log off` | 关掉只跳日志，指标照常统计 |
| `redirect_to` / `redirect_code` / `keep_path` | `return 301 …` | 仅 `redirect`：目标地址、状态码（301/302/303/307/308）、是否保留原路径与查询串 |
| `root` / `fcgi_index` | `root` + `fastcgi_index` | 仅 `fastcgi`：`SCRIPT_FILENAME` = `root` + 请求路径，目录请求补 `fcgi_index` |
| `fcgi_params` | `fastcgi_param` | 仅 `fastcgi`：追加/覆盖下发给 PHP 的 CGI 参数（名字统一大写，只允许字母数字下划线）；`SCRIPT_FILENAME`、`QUERY_STRING`、`REQUEST_METHOD` 等标准参数自动生成，写同名的会覆盖默认值，例如 `HTTPS=on` |
| `allow_methods` | `limit_except` 反向写法 | 方法白名单，空 = 不限；其它方法回 405 + `Allow` |
| `basic_auth_users` / `basic_auth_realm` | `auth_basic` | 站点级账号口令，入库存 htpasswd 同格式的 `{SHA}`，无凭据回 401 + `WWW-Authenticate` |
| `gzip` / `gzip_types` / `gzip_min_length` / `gzip_level` | `gzip` / `gzip_types` / `gzip_min_length` / `gzip_comp_level` | 代理与静态文件都流式压缩；`HEAD`、`Range`、已压过的上游响应跳过 |
| `rate_limit_rps` / `rate_limit_burst` / `rate_limit_status` | `limit_req` | 按「站点 + 客户端 IP」漏桶限速，桶满即拒（`nodelay` 语义），状态码可选 503 / 429 |
| `conn_limit` | `limit_conn` | 单 IP 并发上限，超了回 `rate_limit_status` |

`http` 站同时透传 WebSocket：识别 `Upgrade: websocket` 后双向桥接帧，子协议透传，日志记 `101`。

`X-Forwarded-For / -Proto / -Host`、`X-Real-IP`、`Server` 由代理自动处理，`Connection` 等逐跳头会被丢弃。

## 控制台

- **概览**：累计量、RPS、P95/P99、错误率、出口流量、TCP 活跃连接、请求/错误趋势、状态码与方法分布、延迟直方图、热门域名、站点类型构成、上游健康、日志管道、运行时信息、最近 5xx
- **站点**：建站/改站/删站，路由与上游在线编辑，八类站按类型露出对应参数，改完立即热更新；FastCGI 站带站点级 `fastcgi_param` 面板（预设参数下拉 + 自定义名、一键铺 HTTPS / 运行环境 / PHP 调试 / Laravel 组合，名字即时校验）
- **证书**：上传 PEM / PFX，SNI 单端口多证书，未命中走自签兜底
- **日志**：按域名/状态码/路径筛选，可清空
- **设置**：日志开关与采样/保留/批量/刷盘、健康检查间隔与超时、新站点默认参数、**安全（会话时长、改密码）**
- **主题**：侧栏底部一键切换浅色 / 暗色，选择记在浏览器 localStorage

## 登录与鉴权

控制台默认开启鉴权，所有 `/api/*` 都要先登录（`/api/health` 与 `/api/auth/*` 除外）。

**首次打开**：页面会让你「创建管理员」。默认只允许本机（`127.0.0.1`）初始化；如果监听在对外地址，需要启动日志里打印的 `setup token` 才能建号，也可以直接用环境变量预设：

```bash
NGINXVIEW_ADMIN_USER=admin NGINXVIEW_ADMIN_PASSWORD='强密码至少8位' ./nginx-view
```

**会话**：登录后写 Cookie `nv_session`（HttpOnly、SameSite=Lax、Path=/；HTTPS 下自动加 `Secure`）。默认 12 小时，可在「设置 → 安全 → 会话时长」改（0.02~720 小时），剩余不足 1/4 时自动续期。

**改密码**：设置页填原密码 + 新密码两次。改完当前浏览器换成新会话，其它设备/浏览器上的旧会话（包括别人偷到的 Cookie）立即失效。

**限速**：同一来源 IP 5 次密码错误（5 分钟窗口）后冷却 300 秒，期间正确密码也返回 429。

**忘记密码 / 应急**：

| 场景 | 做法 |
|---|---|
| 忘了密码，还有 shell | 在服务所在机器上跑 `python scripts/reset_password.py 新密码`（不用原密码，改完所有会话失效）；exe 版用 `nginx-view.exe` 同目录的源码脚本或直接 `DELETE FROM settings WHERE k='auth';` 重启后重新建号 |
| 只是自己内网调试 | `NGINXVIEW_AUTH=off` 启动（会打警告），关掉鉴权 |
| 前面已有带认证的反代 | 保持控制台绑 `127.0.0.1`，由反代终止认证即可 |

> 鉴权只能保护控制台 API；代理站点的流量本身不受影响。


## HTTP API（前端用的就是这套，可脚本化）

```text
GET    /api/health                    健康检查（免登录；含 pid/版本/站点数/生效端口）
GET    /api/status                    版本、端口、站点数、上游健康、运行时长
GET    /api/overview?minutes=30       概览页一次性聚合
GET    /api/sites                     站点列表（含路由）
POST   /api/sites                     建站
GET    /api/sites/{id}
PATCH  /api/sites/{id}                改站（含 options，写库即 reload）
DELETE /api/sites/{id}
POST   /api/sites/{id}/routes         加路由
PATCH  /api/routes/{id}
DELETE /api/routes/{id}
GET    /api/certs   POST /api/certs   DELETE /api/certs/{id}
GET    /api/logs?limit=&host=&status=  DELETE /api/logs
GET    /api/metrics   GET /api/metrics/series?minutes=
GET    /api/settings  PATCH /api/settings
GET    /api/auth/me                   当前会话与初始化状态（免登录）
POST   /api/auth/login                登录 → 写 nv_session Cookie
POST   /api/auth/setup                首次创建管理员并自动登录
POST   /api/auth/logout               退出（清 Cookie）
POST   /api/auth/password             改密码（旧会话全部失效）
POST   /api/reload                    重载配置快照（仅本机回环可调；免登录）
POST   /api/shutdown                  优雅停止进程（仅本机回环可调；免登录）
```

除 `/api/health`、`/api/reload`、`/api/shutdown` 与 `/api/auth/me|login|setup|logout` 外，其它接口都要带登录 Cookie，否则 401。`reload`/`shutdown` 不走会话，而是查请求的真实对端地址必须是 `127.0.0.1`/`::1`，从别的机器来的一律 403。

建一个站 + 一条路由（把 8080 转到本机 9001）：

```bash
# 先登录，Cookie 落到 cookie.jar
curl -c cookie.jar -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"你的密码"}'

curl -b cookie.jar -X POST http://127.0.0.1:8000/api/sites \
  -H 'Content-Type: application/json' \
  -d '{"name":"demo","hosts":["demo.local","*"],"listen":[8080],"kind":"http"}'

curl -b cookie.jar -X POST http://127.0.0.1:8000/api/sites/1/routes \
  -H 'Content-Type: application/json' \
  -d '{"path_prefix":"/","upstreams":[{"url":"http://127.0.0.1:9001","weight":1}],"strategy":"round_robin"}'
```

## 目录结构

```text
start.bat / start.sh     启动器：找 Python → 交给 scripts/ctl.py start
stop.bat / stop.sh       停止（优雅 → 超时强杀）
reload.bat / reload.sh   重载配置（不重启进程）
vendor/                  内置第三方库：win-cp311 / win-cp312 / win-cp313 / linux-cp313
requirements.txt         锁定版本的依赖清单（vendor 就是按它生成的）
src/nginxview/
  __init__.py    自动把 vendor/<平台>-cp<版本> 挂进 sys.path
  engine.py      代理内核：端口池、热更新、流式转发、超时、限流、头注入
  static.py      静态目录与 SPA 回退
  fastcgi.py     FastCGI / PHP-FPM 客户端（编解码 + CGI 头解析）
  tcpproxy.py    四层 TCP 转发
  udpproxy.py    UDP 转发（按客户端地址维护上游会话）
  balancer.py    轮询 / 加权 / ip_hash + 被动熔断 + 主动探测
  certs.py       TLS 证书与 SNI
  logs.py        访问日志批量落库
  metrics.py     指标与延迟直方图
  store.py       SQLite 持久化与迁移
  auth.py        口令哈希、HMAC 会话、失败限速
  api.py         FastAPI 控制面（含鉴权中间件）
  main.py        CLI 入口（打包用）
web/             Vue3 控制台（Vite 构建，含 Login.vue）
packaging/       打包与部署（build.ps1 / build.sh / systemd / env）
tests/           102 个用例
scripts/         boot.py（启动引导/环境诊断）· ctl.py（start/stop/reload/status）
                 vendor.py（打依赖）· reset_password.py（忘记密码）· smoke*.py · demo_upstream.py
PROJECT.md       架构 / 功能 / 部署详细说明
```

## 迁移到另一台机器

目标机只需要一个 Python 3.11+，第三方库都在 `vendor/`：

```text
1. 整个目录拷过去（别拷 .venv、node_modules；data/ 按需带）
2. python -V 看版本；vendor 里没有对应目录就先跑：
     python scripts/vendor.py --platform current --python 313
3. start.bat（Windows）/ ./start.sh（Linux）
4. 检查：python scripts/boot.py --doctor
```

## 测试与冒烟

不用先 `pip install`：下面这些用系统 `python` 直接跑就行，脚本会自己把 `src` 和 `vendor/` 挂进 `PYTHONPATH`。

```bash
python scripts\verify_sites.py   # 139 项：8 类站点 + gzip/基本认证/限流限连/WebSocket/参数校验/运维口
python scripts\verify_auth.py    # 控制台鉴权 29 项：初始化/登录/限流/改密/退出
python scripts\smoke_web.py      # 控制台页面依赖的接口 23 项（含登录链路）
python scripts\smoke.py          # 基础转发
python scripts\smoke_lb.py       # 负载均衡与故障摘除
python scripts\smoke_tls.py      # 证书上传与 TLS 握手
python scripts\smoke_logs.py     # 日志落库与指标
```

`verify_*` 会起独立实例（独立 `NGINXVIEW_HOME`、独立端口、脚本自带假上游），不碰 `data/nginxview.db`；`smoke*` 各自独占 `data/smoke*.db`，每次从空库开始跑。

仓库里带 `tests/` 时，也可以用 `.venv\Scripts\python.exe -m pytest -q` 跑那批回归用例（需要 `pytest-asyncio`）。

## 已知限制

- 控制台鉴权是**单管理员**模型，没有多用户/权限分级；对外暴露请配 HTTPS（Cookie 才会带 `Secure`）
- 不支持 nginx 的 `rewrite` 规则、`if`、`map`、变量插值（`$host` 之类），头配置里请写字面量
- TCP 站只做四层透传，不做 TLS 卸载
- 暂不支持 HTTP/2；协议升级只做了 WebSocket（`h2c` 等不处理）
- 没有 `proxy_cache`、`brotli`、`gzip_static`；`limit_req` 是 `nodelay` 语义（超限即拒，不排队）
- 单进程；热点场景请按端口/域名拆成多个实例（配置可共用同一个 SQLite）

## 故障排查

| 现象 | 先看 |
|---|---|
| 页面打不开 | `journalctl -u nginx-view -f`，或 exe 窗口里的报错；确认 `--port` 没被占 |
| `[Errno 10048]` / `address already in use` | 已经有一个实例在跑（或端口被别的程序占）：`python scripts\ctl.py status` 看是谁；重载用 `reload.bat`，停掉用 `stop.bat` |
| `stop.bat` 说「未运行」但端口还在 | pid 文件丢了或进程是别的方式起的：`netstat -ano | findstr :8000` 找到 pid 后 `taskkill /PID <pid> /F` |
| `reload` 没变化 | 看返回的 `version` 有没有涨；控制台改站本来就即时生效，`reload` 只重读数据库 |
| 站点 502 | 上游没起或 `connect_timeout` 太小；概览页「上游健康」表 |
| 站点 504 | 上游太慢，调大 `read_timeout`（默认 60s） |
| 上传 413 | 调大 `client_max_body_size`（0 = 不限） |
| 403 | 命中 `deny_ips`，或静态站访问了点文件 |
| 端口改不了 | 端口被别的进程占用，或低于 1024 且没有绑定特权端口权限（Linux 用 `CAP_NET_BIND_SERVICE`） |
| 登录页 429 | 密码错太多次冷却中，等 5 分钟，或重启服务清冷却；也可以按上文「忘记密码」重置 |
| 页面一直跳回登录 | Cookie 被浏览器拦截（无痕/隐私模式、跨站嵌入）；确认访问的是同一地址，HTTPS 反代要透传 `Cookie` 与 `X-Forwarded-For` |
