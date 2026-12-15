# nginx-view 开发计划

目标：不依赖 nginx.conf 的反向代理服务，配置全部经由 Web 管理端在线下发生效。

## 技术决策（已定）

| 层 | 选型 | 理由 |
|---|---|---|
| 代理内核 | aiohttp（server + client 同一套） | 一个库搞定双端，连接池复用不跨库 |
| 管理 API | FastAPI | 自带 OpenAPI，前端可直连生成类型 |
| 存储 | stdlib `sqlite3`（WAL） | 不引 ORM，短事务，`asyncio.to_thread` 隔离 |
| 进程模型 | 单进程起步，引擎与 API 解耦 | 引擎只依赖「快照 + reload」，后续可无痛拆进程 |
| 前端 | Vue3 + Vite（不引 UI 库、不引图表库） | 手写 SVG 图表与深色主题，构建产物 ~106KB，挂 StaticFiles 单端口交付 |
| 打包 | Nuitka --onefile | 比 PyInstaller 快且误报少 |

红线：代理路径必须流式，禁止 `await request.read()` 全量缓冲。

## 阶段划分与验收

### 阶段 0 · 地基
- venv、依赖安装、目录骨架、pytest 可跑
- 验收：`pytest` 全绿（含一个占位用例）

### 阶段 1 · 代理内核（无 UI，纯配置对象）
- 路由快照：host + path 前缀匹配
- 流式转发、hop-by-hop 头清理、`X-Forwarded-*` 注入
- 动态端口池（增删监听端口不重启进程）
- 热更新：原子替换快照，在途请求走旧快照
- 验收：
  1. mock 上游 → 代理 → 响应体/状态码/头一致
  2. 10MB body 上传，进程内存不随体积增长
  3. 改快照后新请求立刻走新上游，进程 PID 不变

### 阶段 2 · 配置持久化 + 管理 API
- SQLite 表：sites / routes / upstreams / certificates / access_logs
- FastAPI CRUD，写库后立即推送内核 reload
- 验收：curl 建站 → 代理生效 → 删站 → 404，全程无重启

### 阶段 3 · 负载均衡 + 健康检查
- 策略：round-robin / weighted / ip_hash
- 被动熔断（连续 5xx）+ 主动探测
- 验收：kill 掉一个上游，10s 内自动摘除，流量不失败

### 阶段 4 · TLS
- SNI 回调按域名切 SSLContext，单端口多证书
- 证书上传/删除即时生效
- 可选：Let's Encrypt HTTP-01 自动签发
- 验收：两个域名各自证书正确，加域名不重启

### 阶段 5 · 访问日志 + 指标
- 日志异步队列批量落库，不阻塞转发
- 指标：QPS、状态码分布、上游耗时 P95
- 验收：压测中 UI 曲线实时更新

### 阶段 6 · 前端管理台
- 五页：概览（QPS 曲线 / 状态码 / 上游健康）、站点（含路由与上游编辑）、证书、日志、设置
- 单页 + 侧栏切换，`#hash` 记录当前页，刷新不丢
- 验收：浏览器里从零添加一个站点 → 加路由 → 真实请求打到上游 → 日志里看到这条记录

### 阶段 7 · 交付
- 单文件打包：PyInstaller onefile（Windows `packaging\build.ps1` / Linux `packaging\build.sh`），Nuitka 作为可选后端（`BACKEND=nuitka`，需要本机有 MSVC 或 gcc）
- 冻结感知入口：`main.py` 自动识别 exe 目录为数据目录、前端按 `_MEIPASS` → 包目录 → `$NGINXVIEW_WEB` → 数据目录顺序探测；新增 CLI（`--host/--port/--bind/--home/--db/--version`）与 `nginx-view` 命令
- systemd：`packaging/nginx-view.service`（非 root + `CAP_NET_BIND_SERVICE` + `ProtectSystem=strict`）、`nginx-view.env`、`install-linux.sh`
- Docker：多阶段 `Dockerfile`（node 构建前端 → python-slim 运行）、`docker-compose.yml`、`.dockerignore`、容器内 `/data` 卷与 HEALTHCHECK
- README：快速开始四条路径、环境变量、站点类型与 nginx 参数对照、API 清单、目录结构、已知限制、故障排查
- 验收：空目录里只放 `nginx-view.exe` 就能起控制台（health ok、页面 200、`data/` 自动创建），并在 exe 实例上实测建站 → 转发上游 → 静态目录 → 日志落库

### 阶段 8 · 站点类型 + server 级参数（第二轮迭代）
- 站点分类：`http` 端口代理 / `static` 本地文件夹 / `spa` Web 服务（原名「前端打包产物」，用途更广故改名，键名保持 `spa`）/ `tcp` 数据库·四层转发
- server 级参数（在线下发，不写配置文本）：请求体上限、连接/读超时、IP 白/黑名单、请求头与响应头注入、访问日志开关、静态目录与首页顺序、目录列表、history 回退、点文件屏蔽、TCP 目标
- 校验与落库：`parse_options()` 统一范围校验（中文报错）→ `options` JSON 全量落库 → 写库即热更新
- 验收：静态站 200/autoindex、SPA 深链 200 + 缺资源 404、11MB 上传 413、TCP 端口转发落到日志表、IP 黑名单 403

### 阶段 9 · 可观测性与运行期设置
- 概览页扩展：累计量/RPS/P95/P99/错误率、出口流量、TCP 活跃连接、日志规模、运行时长、请求与错误趋势、状态码与具体 code 分布、方法分布、延迟直方图、热门域名、站点类型构成、端口与 TLS、上游健康、日志管道、运行时、最近 5xx
- 新增 `GET /api/overview`（3 秒轮询一次取全，避免多请求拼接）
- 设置项扩展：日志开关/采样/保留/批量/刷盘间隔、健康检查开关/间隔/超时、新站点默认参数（体积上限、连接/读超时、是否记日志）、数据库规模与清空日志
- 指标层新增 host / method / route 计数与延迟直方图；TCP 层新增活跃连接、累计连接、双向字节
- 业务表单补齐参数提示：域名/端口/路径前缀/超时/体积/头写法/目录与首页
- 验收：概览所有卡片有真实数据，设置改动即时生效（`/api/kinds` 默认值随之变化）

### 阶段 10 · 请求/响应头结构化编辑器
- 新增 `web/src/components/HeadersEditor.vue`：替掉原来的「一行一个 Name: value」textarea
- 头名下拉按用途分组（请求：转发与原站 / 环境标识 / 鉴权与身份 / 内容协商；响应：安全头 / CORS / 缓存 / 其他），共 13 + 15 条常用头
- 值有固定取值的给下拉（如 `X-Frame-Options`、`Cache-Control`），没有固定结构的给输入框（如 `X-Request-Id`），两者都能落到「自定义值」
- 清单外的头选「自定义头名」现填；「开发环境标识」「上游鉴权」「安全头三件套」「CORS 全放行」「禁止缓存」可一键铺开
- 同名头（大小写不敏感）红框标出并提示「只保留最后一条」，避免静默覆盖
- 验收：浏览器实测 `X-Env` 选 staging → 保存；切「自定义值」填 `uat-1` → 保存，两次都落库并原样送到上游（`/echo` 回显可见）

### 阶段 11 · 控制台登录鉴权
- `auth.py`：PBKDF2-SHA256（240k 轮）口令哈希、HMAC 会话 token（payload 含用户名/版本/签发/过期）、失败限速（5 次/300s → 冷却 300s）
- 存储：账号与密钥放 `settings` 表的 `auth` 键（不进 `/api/settings`，接口不会吐出哈希）；密钥随库持久化，重启不掉线；`session_hours` 默认 12
- 控制面：`/api/*` 中间件统一拦截（`/api/health`、`/api/auth/*` 放行），未登录 401；剩余不足 1/4 自动续期
- 首次初始化：本机可直接建号；监听非回环时需启动日志里的 `setup token`，或用 `NGINXVIEW_ADMIN_PASSWORD`/`NGINXVIEW_ADMIN_USER` 预设
- 会话 Cookie：`nv_session`，HttpOnly + SameSite=Lax + Path=/，HTTPS 下自动 `Secure`（`NGINXVIEW_COOKIE_SECURE` 可强制）
- 改密码：`ver+1` 让所有旧会话立即失效，同时给当前浏览器换新 Cookie；`NGINXVIEW_AUTH=off` 可关鉴权（调试用，启动打警告）
- 前端：新增 `Login.vue`（初始化/登录双模、密码强度与二次确认、远程需要 token 时给输入框），`App.vue` 三态渲染 + 401 自动回登录页 + 侧栏「退出」，设置页新增「安全」卡片（当前账号、鉴权状态、会话时长、改密码）
- 验收：`tests/test_auth.py` 11 例 + 老用例 86 例全绿（`pytest -q` → 97 passed）；浏览器实测 创建管理员 → 退出 → 错密码报错 → 正确密码登录 → 设置页改密码 → 旧密码 401、新密码可登录

### 阶段 12 · 依赖内置与启动脚本（便于迁移）
- `requirements.txt` 锁定 25 个运行期依赖（含传递依赖），作为 vendor 的唯一来源
- `scripts/vendor.py`：按「平台 + CPython 小版本」交叉下载 wheel 并解包到 `vendor/<平台>-cp<ver>-<架构>`；Windows 上一条命令同时产出 `win-cp313-x64` 与 `linux-cp313-x64`（用 `pip download --platform` 交叉抓 manylinux 包）
- `vendor/` 落地：win 22.8 MB / linux 33.3 MB，各 51 个包目录；目标机无需 pip install
- `src/nginxview/__init__.py`：非 venv 环境下自动把匹配的 vendor 目录插到 `sys.path` 最前；venv 里不插（开发环境优先用 venv）
- `scripts/boot.py`：启动引导与诊断。当前解释器没有配套 vendor 时，自动在本机找版本对得上的 Python 并带 `NGINXVIEW_BOOTED=1` 重执行；都没有则退回本机已装包并告警；`--doctor` 打印版本/架构/vendor/前端/数据目录与所有可用解释器
- `start.bat` / `start.sh`：只做「找任意 Python 3.11+ 并转交 boot.py」，bat 保持纯 ASCII（避免代码页把中文提示打花），逻辑全在 Python 侧
- `main.py` 启动日志新增「依赖来源」一行，迁移后一眼确认走的是内置还是本机环境
- 验收：把项目拷成不含 `.venv` 的干净目录，用系统 Python（机器上只有 3.11 的 anaconda + 3.13 的独立解释器）跑 `start.bat --port 8011` → 自动从 3.11 切到 3.13、日志显示「项目内置 vendor/win-cp313-x64」、首页 200、建管理员、建站 8012→9001 转发真实成功
- 文档：新增 `PROJECT.md`（架构图、请求链路、配置生效链路、模块表、数据模型、功能清单、五种部署方式、迁移步骤、环境变量、排障、已知限制），README 补「拷来就能跑」与「迁移」两节

## 当前进度

- [x] 阶段 0 地基（venv 3.13 / aiohttp 3.14.5 / fastapi 0.168）
- [x] 阶段 1 代理内核 —— 9 个用例通过
- [x] 阶段 2 持久化 + 管理 API —— 8 个用例通过，端到端冒烟通过
- [x] 阶段 3 负载均衡 + 健康检查 —— 15 个用例通过，3 上游冒烟 60/20/20 达标
- [x] 阶段 4 TLS —— 10 个用例通过，真实握手 TLSv1.3 冒烟通过
- [x] 阶段 5 访问日志 + 指标 —— 14 个用例通过，120 请求并发冒烟全量入库
- [x] 阶段 6 前端管理台 —— 18 项冒烟通过，浏览器实测建站/建路由/删除并真实转发成功
- [x] 阶段 8 站点类型 + server 参数 —— 86 个用例通过（新增 30），四类站端到端实测通过
- [x] 阶段 9 概览监控 + 设置扩展 —— 86 用例与 18 项冒烟保持全绿，`/api/overview` 实测有数据
- [x] 阶段 10 头编辑器 —— 头名/值下拉 + 自定义 + 冲突提示，浏览器实测两端落库并透传
- [x] 阶段 11 控制台鉴权 —— 97 用例全绿（新增 11），smoke_web 23 项全通（含登录链路），浏览器实测建号/退出/错密码/登录/改密全链路
- [x] 阶段 12 依赖内置 + 启动脚本 —— vendor 双平台 56 MB，干净目录（无 venv）实测 start.bat 自动切解释器、依赖取自 vendor、转发成功；PROJECT.md 交付
- [x] 阶段 12.1 多版本 vendor —— 迁到新机器（只有 Python 3.11 / 3.12）暴露「vendor 只有 cp313」导致 `ModuleNotFoundError: aiohttp`；补 win-cp311-x64、win-cp312-x64，现在 win 3 个版本 + linux 1 个共 101.7 MB；boot.py 增加「缺依赖时的可执行修复提示」与启动地址横幅；cold start 6 秒
- [x] 阶段 13 生命周期（start / stop / reload / status）—— 双击 start.bat 撞端口只抛 `[Errno 10048]` 的问题根治：
  - 后端：`POST /api/reload`（重读库 + 重载证书 + 原子换快照，不断流）、`POST /api/shutdown`（置 uvicorn `should_exit` 优雅退出），两者免登录但只认真实对端为回环，`X-Forwarded-For` 不参与判断，远程一律 403；`/api/health` 增加 pid / version / sites / ports / uptime_s
  - 主进程：`main.py` 由 `uvicorn.run` 换成 `Config` + `Server`，server 句柄挂 `app.state.server`；启动写 `data/nginxview.pid`（pid/host/port/started_at），退出只删自己写的
  - 运维脚本：`scripts/ctl.py` 四命令跨平台；`start` 先探 health（在跑就提示去 reload/stop）、再探端口（被别程序占就说清并给换端口/查占用命令）；`stop` 先接口后 pid 强杀（Windows `taskkill /T /F`、POSIX `SIGTERM`→`SIGKILL`），最多等 12 秒
  - 入口：`start.bat/sh` 改走 `ctl.py start`；新增 `stop.bat/sh`、`reload.bat/sh`（Linux 侧 `chmod +x`）
  - 验证：实测重复 start → 退出码 2 友好提示、status 显示 pid/版本/站点数/端口、reload → `v0, 5 个站点生效`、stop → 12 秒内退出且 pid 文件清理、端口被 http.server 占用 → 退出码 4 并提示换端口；回环/非回环来源限制用 ASGI 双客户端实测（403 / 200）；smoke_web 23 项全通；新增 `tests/test_ctl.py` 5 例（需 pytest-asyncio，本机解释器未装故用等价脚本实测）
- [x] 阶段 13.1 站点类型更名 + 目录型站点去上游化 —— `spa` 的显示名由「前端打包产物」改为「Web 服务」（键名不动，历史数据兼容），因为它托管的是任意本机目录、不只是前端 dist：
  - 结论：`static` / `spa` 都不需要上游。请求直接由 `root` 目录出内容，路由对其无效；控制台本就不渲染路由卡片，本次补上后端守卫：给这两类站建路由返回 400（`请求不经过上游，配了路由也不生效`），避免留下死配置
  - 前端文案：类型卡与详情页写明「不经过上游、不需要配路由」，`OptionsForm` 文件来源区加同义提示；`http` 站的上游请求头仍只对 `http` 显示
  - 迁移痛点：`root` 新增 `{home}` 占位符（项目根，取 `NGINXVIEW_HOME` 或启动目录）与 `~` 展开；`/api/sites` 附带 `root_path`（解析后绝对路径）与 `root_exists`，目录不存在时列表标红「目录不存在」、详情页显示实际路径
  - 实测：把本机 `data/nginxview.db` 里两条迁移遗留的绝对路径（`D:\AI-Projects\...`）改成 `{home}/web/dist`、`{home}/docs` 后，8082 的 `/` 与 `/sites` 均 200（SPA 回退生效）、缺资源 `/assets/nope.js` 404，8085 目录列表 200
- [x] 阶段 7 交付 —— `dist\nginx-view.exe` 21.5 MB，干净目录实测控制台/转发/静态/日志全通；systemd、Dockerfile、README 就位（Docker 镜像本机无 docker，未构建验证）
- [x] 阶段 14 站点类型补齐 + 主题切换 —— 把 nginx 的 `http{}` / `stream{}` / `mail{}` 能力在类型体系里对齐，类型由 4 类扩到 8 类：
  - 新增 `redirect`（整站跳转，`return 301 …` 语义，可选状态码与是否保留路径）、`fastcgi`（对接 PHP-FPM，`new fastcgi.py`：记录编解码、CGI 头解析、`unix:` 套接字、`REDIRECT_STATUS=200`）、`udp`（`new udpproxy.py`：每客户端地址一条上游会话、空闲回收、端口重绑指纹规避 Windows 10048）、`mail`（SMTP/IMAP/POP3 四层透传）
  - `config.py`：`KINDS` 8 项、`KIND_LABELS` 8 项、`KIND_TCP=("tcp","mail")` / `KIND_UDP` / `KIND_TARGET` / `KIND_FILES`；`Site.is_udp`、`Site.needs_route`（只有 http 走路由）；`Snapshot.udp_ports`，`ports` 为三者并集
  - `api.py`：`proto_of()` + 重写 `check_ports()`（UDP 与 TCP 同端口放行、同 udp 互斥、tcp/mail vs http 互斥并提示占用方类型）；status / health 增加 udp 端口
  - 前端：类型卡 8 项、详情页与新建弹窗按 `hasHosts` / `KIND_ROOT` / `KIND_TARGET` 分支渲染（含跳转规则、PHP 后端、UDP/邮件目标）、`OptionsForm` 新增对应参数区、说明卡补齐四类文案、列表目标列展示 `→ target` / `→ redirect_to 码`
  - 主题：`style.css` 变量化中性色（`--input-bg` / `--soft-bg*` / `--overlay-bg` / `--card-bg` / `--sidebar-bg` / `--shadow-lg` / `--login-card-bg`），新增 `html[data-theme="light"]` 整套覆盖；`App.vue` 侧栏底部切换按钮 + `localStorage` 记忆；状态色改走 `--ok/--warn/--err`
  - 顺带修布局：`.row` 允许换行（窄栏不再把输入框压成一条）、`.split` 断点提到 1080px
  - 验收：临时实例（免登录 + 独立库）建 8 类站，数据面实测 302 → `https://example.com/a/b?x=1`、静态 200、SPA 深路径 200、FastCGI 502（无 PHP 时应有的结果）、UDP 创建后端口已监听；浏览器实测八类类型卡、详情页参数、浅色/暗色两套主题在概览/站点/日志/设置页均正常；`pytest -q` → 20 passed / 82 skipped（本机缺 pytest-asyncio，异步用例照旧跳过）
- [x] 阶段 14.1 站点级 fastcgi_params 面板 —— `fcgi_params` 字段此前能存但控制台无从下手，补成和头编辑器同级的交互：
  - `config.py`：新增 `_FCGI_NAME` 正则与 `_as_fcgi_params()`，参数名 `strip().upper()`、空名跳过、不匹配 `^[A-Za-z_][A-Za-z0-9_]*$` 抛 `ConfigError`、重名去重；`FCGI_AUTO_PARAMS` 列出代理自动生成的标准参数（`SCRIPT_FILENAME` / `QUERY_STRING` / `REQUEST_METHOD` / `REDIRECT_STATUS` 上下文等）
  - `OptionsForm.vue`：10 个预设（HTTPS、APP_ENV、APP_DEBUG、REDIRECT_STATUS、PATH_INFO、PHP_VALUE、PHP_ADMIN_VALUE、PHP_IDE_CONFIG、REQUEST_TIME_FLOAT、自定义）+ 行模型（预设名下拉 / 自定义名输入 / 值按有无枚举切换下拉与输入）+ 三个一键组合（HTTPS+运行环境、PHP 调试、Laravel/ThinkPHP，已存在键跳过）+ 非法名即时红框与行内提示
  - 数据面实测：独立库 + 假 FastCGI 后端（解析 PARAMS 记录回显），`HTTPS=on` / `APP_ENV=production` / 自定义 `FOO=bar` 均落到 PHP 侧，`SCRIPT_FILENAME` 指向 `root` 下脚本，7 项断言全过；`app_debug` 自动大写为 `APP_DEBUG`；`BAD NAME` 被后端拒绝
  - 控制台实测（临时免登录实例）：详情页回读已有 3 条参数、点「添加」「HTTPS+运行环境」「Laravel/ThinkPHP」正确新增且跳过重复键、保存后 `/api/sites` 落库 `APP_ENV/HTTPS/FOO/APP_DEBUG/PATH_INFO`、非法名红框 + 提示、删行保存后键消失；浅色/暗色截图布局正常（三列 / 自定义四列不挤压）

- [x] 阶段 15 全量回归（单测 + e2e + 控制台交互）—— 不由新功能驱动，纯粹"整个功能测一遍，有问题就改"，最终 102 单测全过、83 项 e2e 全绿、控制台交互逐项实操通过，共修 5 处：
  - **UDP 与 TCP 同端口被误判冲突**（`api.py::check_ports`）：原判断只覆盖"两边都是 udp"，漏了"我方 udp / 对方 tcp"，导致合法的 UDP+TCP 同号端口被 409 拦掉。改成任一方是 udp 时只在协议相同时互斥，实测同端口两种协议各自收发正常
  - **静态站点响应字节数恒为 0**：`web.FileResponse.content_length` 要到 prepare 阶段才有值，日志"大小"列与概览"出口流量"因此长期少算。改为在 `static.py::_file()` 里取 `path.stat().st_size` 挂到 `resp._nv_size`，`engine.py` 静态分支优先用它
  - **新站点不吃「设置 → 新站点默认参数」**：`create_site` 原来直接 `parse_options(body.kind, body.options)`，把设置里的 `default_client_max_body_size / default_connect_timeout / default_read_timeout / default_access_log` 全绕过了。改为以设置值为基底、表单里非 None 的字段覆盖上去
  - **浅色主题下折线图几乎不可见**：图表色硬编码霓虹色（`#35e0c4` / `#4d9bff` / `#ff5c74`）。`Chart.vue` 把 `:stroke` / `:stop-color` 改为走 `:style`（SVG 里 CSS 变量必须走 style 而非呈现属性），默认色改 `var(--accent)`；概览三张图、状态码配色、热门域名条、日志慢请求色、设置滑杆全部变量化
  - **浏览器原生 `confirm()` 卡死页面**：删除站点/路由/证书、清空日志共 5 处用 `window.confirm`，原生模态会阻塞渲染进程，自动化与用户体验都差。新增 `web/src/confirm.js`（Promise 化全局确认框）+ `components/ConfirmModal.vue`（复用 `Modal`，危险操作按钮走 `btn danger`），5 处调用改为 `await confirmDialog(...)`，并带标题与定制按钮文案
  - 顺带修产品文案：概览「错误与耗时」在无 5xx 时显示「最近 30 分钟没有 5xx」，有 4xx 时补一行灰色说明"4xx 只计入错误率、不进这张图"；`PROJECT.md` §4.3 修正失败语义为"连不上/断开 → 502、超时 → 504、全部上游熔断 → 503"
  - 验收方式：3.11 测试 venv 跑 `pytest -q`（102 passed，异步用例全部真跑）；独立临时实例上跑 83 项 e2e（含 TLS 自签、FastCGI 假后端、UDP 收发、限速冷却、优雅退出）；控制台逐项实操：八类站点新建（含本地文件夹目录校验）、详情修改保存、停用/启用、删除站点（端口随之释放）、路由新增/编辑/删除、日志按域名+路径+状态过滤、设置保存、证书导入（PEM 文本）→ TLS 站握手读到该证书 → 删证书后自动退回自签 `CN=localhost`、改密码后旧密码立即失效、鉴权实例上的"首次初始化 → 退出 → 错密码 → 登录"全链路

## 性能现状（本机 Windows，单进程三合一压测）

| 场景 | 结果 |
|---|---|
| 顺序请求（上游 1ms） | 直连 1.08ms / 过代理 1.68ms，开销 0.6ms |
| 1000 并发，直连 aiohttp 上游 | 569 req/s（环境基线） |
| 1000 并发，过代理 | 432 req/s（约基线的 76%） |
| 开/关访问日志 | 437 vs 423 req/s，差异在噪声内 |

结论：日志管道对转发零影响；绝对吞吐受限于 Windows ProactorEventLoop + 客户端/代理/上游挤在同一个循环里。放到 Linux + uvloop、进程分离后另测。

## 跨平台约定（Windows / Linux 通用）

| 差异点 | 处理方式 |
|---|---|
| 事件循环 | POSIX 优先 uvloop，Windows 用自带 ProactorEventLoop，缺失即回退 |
| 私钥权限 | POSIX 才 chmod 600，Windows 依赖 ACL，不做额外动作 |
| 路径 | 全项目 pathlib，无字符串拼接分隔符 |
| 端口重绑 | 两端都开 SO_REUSEADDR；Windows 上可避开 TIME_WAIT 抢占 |
| 证书格式 | PEM，cryptography 库两端均可装 wheel |

唯一需要人工留意的：Windows 首次监听端口会弹防火墙授权，Linux 需在 systemd unit 里放开 `LimitNOFILE`。

## 站点参数（Options，对应 nginx server / location 指令）

| 字段 | 等价 nginx | 默认 | 说明 |
|---|---|---|---|
| `client_max_body_size` | `client_max_body_size` | 0（不限） | 字节数，超限返回 413（流式拦截，不落内存） |
| `connect_timeout` | `proxy_connect_timeout` | 5s | 连上游超时，0.1~300 |
| `read_timeout` | `proxy_read_timeout` | 60s | 读上游超时，0.1~3600，超时返回 504 |
| `allow_ips` / `deny_ips` | `allow` / `deny` | 空 | 支持单 IP 与 CIDR，deny 优先，allow 为空即放行，拦截返回 403 |
| `request_headers` | `proxy_set_header` | {} | 追加/覆盖发给上游的请求头 |
| `response_headers` | `add_header` | {} | 追加给客户端的响应头 |
| `access_log` | `access_log off` | true | 关掉只跳日志，指标与状态码统计照常 |
| `root` | `root` | 必填（static/spa） | 本地目录，支持相对路径（按启动目录解析） |
| `index_files` | `index` | index.html, index.htm | 依次尝试 |
| `autoindex` | `autoindex on` | false | 目录列表（深色 HTML） |
| `spa_fallback` | `try_files $uri /index.html` | true（spa） | 末段无扩展名才回退首页，缺资源仍 404 |
| `hide_dotfiles` | `location ~ /\.` deny | true | `.env`、`.git` 之类返回 404 |
| `target` | `proxy_pass`（stream）/ `fastcgi_pass` | 必填（tcp / udp / mail / fastcgi） | `host:port`（FastCGI 还可 `unix:/path`）；tcp / mail / udp 四层透传不做协议解析 |

- 跳转站：`redirect_to`（完整 URL 或 `/` 开头路径）、`redirect_code`（301/302/303/307/308）、`keep_path`（保留原路径与查询串）
- FastCGI 站：`root` + `fcgi_index` 组装 `SCRIPT_FILENAME`，自动带 `REDIRECT_STATUS=200`（PHP-FPM 必需），`HTTP_*` 由请求头映射；`fcgi_params`（默认空）追加/覆盖下发的 CGI 参数，名字保存时统一大写并只允许字母数字下划线，控制台用预设下拉 + 自定义名，支持一键铺 HTTPS / 运行环境 / PHP 调试 / Laravel 组合
- UDP 与 TCP/HTTP 端口命名空间独立，可同号共存；`tcp` / `mail` 与 HTTP 站同端口互斥

## 目录

```
src/nginxview/
  config.py   不可变快照模型（Upstream/Route/Site/Snapshot）+ Options 校验（parse_options / ip_allowed）
  balancer.py 三种策略 + 被动熔断 + 主动探测状态
  certs.py    证书校验、SNI 选证、自签兜底
  engine.py   数据面：按 kind 分流（HTTP 代理 / 静态 / SPA / 跳转 / FastCGI / TCP），流式转发、动态端口、原子热更新、健康检查、TLS 监听
  static.py   本地文件夹与 SPA：index 顺序、autoindex、点文件屏蔽、路径逃逸拦截、history 回退
  fastcgi.py  FastCGI / PHP-FPM 客户端：记录编解码、CGI 参数与响应头解析
  tcpproxy.py 四层端口转发：双向 pipe、连接/读超时、IP 白名单、字节计数
  udpproxy.py UDP 转发：按客户端地址维护上游会话、空闲回收、端口重绑指纹
  metrics.py  内存指标：QPS 滑窗、延迟分桶、上游成败
  logs.py     访问日志管道：队列 + 批量落库 + 采样
  store.py    SQLite 持久化（sites / routes / certs / access_logs / settings）
  api.py      FastAPI 控制面，写库后立即 reload
  runtime.py  跨平台适配（事件循环 / 权限）
  main.py     CLI 入口（--host/--port/--bind/--home/--db），冻结感知数据目录与前端目录
tests/        pytest，102 个用例
scripts/      smoke.py / smoke_lb.py / smoke_tls.py / smoke_logs.py / smoke_web.py
              demo_upstream.py（演示上游，含 /echo 头回显）/ seed_demo.py（造演示流量）
packaging/    打包与部署
  entry.py            打包入口（PyInstaller / Nuitka 共用）
  build.ps1           Windows onefile（PyInstaller）
  build.sh            Linux onefile（默认 PyInstaller，BACKEND=nuitka 可换）
  nginx-view.service  systemd unit（非 root + CAP_NET_BIND_SERVICE）
  nginx-view.env      EnvironmentFile 样例
  install-linux.sh    装成 systemd 服务
Dockerfile / docker-compose.yml / .dockerignore   容器部署（多阶段，node 构建前端）
README.md     安装、参数、API、部署与排查
web/          Vue3 + Vite 前端
  index.html
  vite.config.js     dev 5173，/api 代理到 8000
  src/main.js
  src/api.js         全部 REST 封装，非 2xx 统一抛 Error
  src/style.css      深色/浅色两套 CSS 变量（换肤只改这里）
  src/App.vue        侧栏 + 顶栏状态轮询（3s），hash 记页，主题切换
  src/components/    Chart.vue（手写 SVG 面积图）/ Modal.vue / OptionsForm.vue（server 参数面板，按 kind 分区）
  src/views/         Overview / Sites（八类站点 + 参数 + 路由）/ Certs / Logs / Settings
  dist/              构建产物，main.py 自动挂载
docs/screens/      八个页面截图（含 sites / sites-spa / sites-tcp / sites-new）
```

