# 第六阶段交付记录

日期：2026-10-29（`1.0.0-rc.1` 部分）、2026-11-04（`1.0.0-rc.2` 部分）。版本：当前候选 `1.0.0-rc.2`；`1.0.0-rc.1` 的交付与演练证据见本文前半部分，其镜像已不再作为部署目标。第六阶段开发与隔离验证已完成；公司仓库、内部依赖源、正式证书、公司 SMTP、集中日志平台与密钥管理设施仍未接入，候选版本不能直接投用。

## 已实现

- **生产编排**（`deploy/compose.prod.yaml`）：应用镜像按 digest 拉取，服务器不构建；数据库分离属主、迁移与运行三个身份（`db-init` 建角色、`migrate` 迁移、`db-finalize` 对既有表重授权限并限制审计表写入），运行时身份不能建库改角色；`api`／`db`／`worker` 不发布端口，`app` 网络 `internal: true`，仅 `worker` 接入 `egress`；容器只读根文件系统、`cap_drop: ALL`、`no-new-privileges`；密钥、凭据、证书从仓库外文件挂载，凭据目录缺失即报错而不是静默创建。
- **生产入口**（`deploy/nginx.prod.conf`）：容器内 8443 提供 TLS（免特权端口），HSTS、CSP、`X-Frame-Options` 等响应头，`/api` 限速 10 r/s 突发 30（限流不再逐条写错误日志），nginx 访问日志只记方法、状态、字节数与耗时，api 侧关闭 gunicorn 访问日志、只留结构化请求记录，查询串与路径都不进日志；8081 只提供容器内健康检查，不发布到宿主机。
- **密钥与启动自检**（`backend/config/secrets.py`、`backend/config/startup.py`）：密钥文件提供方拒绝符号链接、超限文件与写／执行位；未实现的 KMS／Vault 名称被明确拒绝而不是回落文件；`APP_ENV=production` 时校验 HTTPS、允许主机、CSRF 来源、演示开关、告警收件人格式、审计目标配置（含 `AUDIT_REQUIRE_SINK`）与必需密钥文件，任一不合规即拒绝启动并给出中文原因。
- **发布与回退**（`scripts/release_build.sh`）：构建 api／web 镜像并打 OCI 标签，产出 `dist/release-<版本>.json`（版本、提交、是否脏树、镜像 id 与 digest、内部源参数），支持 `--push` 与 `--save-dir`（内网隔离线传输）；Dockerfile 支持 `PYTHON_IMAGE`／`NODE_IMAGE`／`NGINX_IMAGE`／`PIP_INDEX_URL`／`PIP_TRUSTED_HOST`／`NPM_REGISTRY`，依赖仍由锁文件与哈希固定；工作树不干净时拒绝构建。
- **备份与恢复**（`scripts/backup.sh`、`scripts/restore_backup.sh`、`deploy/db/roles.sql`）：在 db 容器内以属主身份 `pg_dump`，口令不出现在宿主机命令行；归档先经 `pg_restore --list` 校验，可选公司 GPG 加密，按份数保留且失败不删旧归档；写 `last_backup.json` 供告警与运行状态页读取；恢复以迁移身份在**单事务**内 `--clean --if-exists --no-owner --exit-on-error`，失败整体回滚且服务保持停止，成功后再重授权限并 `up -d --wait` 应用更新的迁移；两个脚本在动数据库前先确认 Compose 项目里 `db` 服务在运行，项目名不符即以 `PROJECT_NOT_RUNNING` 退出。
- **集中审计转存**（`backend/inventory/auditforward.py`、`inventory_auditforward`）：配置 `AUDIT_SINK` 后每条审计事件在同一事务入队；worker 向 https 目标（可选 `sink.json` Bearer 凭据）或 syslog（RFC 5424 over TCP，facility 13）至少一次投递，载荷带事件 ID 供去重；1／5／15／60／240 分钟退避重试，5 次后进入失败队列并告警，可用 `retry_auditforward` 重排；成功投递不为自己写审计，避免自激。
- **监控告警**（`backend/inventory/monitoring.py`、`inventory_alertstate`）：worker 每分钟检查备份过期／失败、云连接连续两次失败或超过阈值无成功、通知失败队列、审计转存滞后与失败、到期扫描停止；首次出现立即发信，未恢复按 `ALERT_SILENCE_MINUTES` 重复提醒，恢复后发恢复通知；开启、通知、失败、恢复全部写审计；收件人或渠道缺失时仍记录状态与审计。
- **运行状态与界面**：`GET /api/v1/ops/status`（发布版本与提交、worker 心跳、备份新鲜度、审计队列与 sink 类型、告警状态、通知失败数、云连接最近成功时间），前端「通知规则」页新增运行状态卡片。
- **运维材料**：新增 `docs/DEPLOYMENT.md`（主机前置条件、首次部署、升级与回退、备份恢复、监控告警、集中审计与密钥、网络与证书、故障处置、待公司接入事项），并修正只读容器下 `bootstrap_access --output` 的用法；README 与开发计划同步更新。

## 验证与发布

| 验证 | 结果与边界 |
| --- | --- |
| 后端 | **170 项通过**（`config`、`inventory`、`accounts`、`cloudsync`、`reminders`）。第六阶段新增 `inventory/test_auditforward.py` 20 项与 `inventory/test_monitoring.py` 16 项，覆盖：同事务入队、syslog 帧与 TCP 投递、http 状态码映射与凭据文件校验、退避与五次失败停放、`retry_auditforward` 重排、五类告警条件、静默窗口与恢复通知、运行状态接口权限；`config` 用例扩展到启动自检与密钥文件校验 |
| 部署脚本 | 5 项通过；证书与云凭据安全处理、SMTP 配置校验、基础密钥扫描通过 |
| 静态检查 | Ruff、Bandit、迁移差异检查、前端构建与 Prettier 全部通过；`scripts/check.sh` 新增生产编排接线断言（渲染 `deploy/compose.prod.yaml` 后校验 api 与 worker 都挂载备份状态目录） |
| 发布制品 | `dist/release-1.0.0-rc.1.json`：api `sha256:ce9101b1…`、web `sha256:e0439995…`，提交 `2a37164`、`dirty=false`；同版本离线交付包生成于 `dist/airgap-1.0.0-rc.1/`（两个 `docker save` 归档 + `SHA256SUMS` + `MANIFEST.txt`，`sha256sum -c` 与 `docker load` 均已实测；`dist/` 不入库，包随交付单独传输）。本地构建，未推送；公司仓库接入后补 digest。 |
| 生产演练 | 隔离 Compose 项目 `domain-e2e-prod` 与 `domain-e2e-b`（后者承接恢复），全程使用候选镜像。**启动把关**：环境文件缺项与密钥文件权限过宽两类不安全配置都被拒绝启动并给出中文原因。**首次部署**：`up -d --wait` 通过，发布端口就绪检查 200，`bootstrap_access` 只在空账号集上成功，初始登录要求改密、改密后建立会话；运行状态页字段齐全（版本 `1.0.0-rc.1`、提交、worker 心跳可用、审计 sink、备份与告警）。**集中审计转存**：syslog 收集端实测收到 83 帧，帧内含事件 ID，队列 `failed=0`。**备份与恢复**：备份 104182 字节，`pg_restore --list` 校验通过；以第二套部署恢复后与源库对账一致（账号 2→2、云资产 0→0、审计 73→132）。**告警**：把备份状态改为失败后 `backup_stale` 在 75 秒内开启并记录通知错误码（演练未开通知渠道），重新备份后在 75 秒内恢复。**积压与排空**：sink 停机 150 秒期间帧数不增、队列由 2 涨到 205、最早待投 163 秒、无永久失败；sink 恢复后持续投递（90 秒内 205→88）。演练发现并修复 api 未挂载备份状态目录（见复核）。 |
| 发布与回退 | `release_build.sh --version 1.0.0-rc.2-local --save-dir` 产出镜像与离线归档：api 230803456 字节、web 63959552 字节；`docker load` 成功且镜像 id 与清单一致（api `sha256:5ec1d4a0…`、web `sha256:d20c6eb0…`），api 镜像标签携带清单记录的提交 `2c22b19`。把 `API_IMAGE`／`WEB_IMAGE`／`RELEASE_VERSION` 指向新版本后 `up -d --wait`，`ops` 报 `1.0.0-rc.2-local` 与新提交；再指回旧版本，`ops` 报回 `1.0.0-rc.1` 与 `2a37164f`，两个方向四个服务都 healthy。交付包内除归档外还带 `SHA256SUMS` 与 `RELEASE.txt`（版本、提交、镜像 id 与装载固定步骤），已用一次性版本号复测：`sha256sum -c` 通过、两个归档可 `docker load`、来源信息与清单一致。 |
| 转存重排 | sink 确认停机（`docker inspect` 显示 `Running=false`）后把待投行的 attempts 压到上限，下一次投递失败即进入失败队列：队列 pending 204／failed 144，`audit_backlog` 告警激活（detail `{'failed': 144}`）。恢复 sink 后执行 `retry_auditforward`，输出 `Requeued 144 audit forwarding row(s).`，随后 failed 归零、sink 帧数 4→244；运维视角 `GET /api/v1/ops/status` 报 `failed=0`、`audit_backlog` 已清除、无激活告警。重排把 attempts 归零，恢复后的积压按退避节奏清空，不会立即排空。 |
| 生产入口 | 从探针容器经发布端口实测：ALPN 协商到 HTTP/2；`/` 与 `/api/v1/auth/session` 都带 HSTS（`max-age=31536000`）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Permissions-Policy` 与锁定 `frame-ancestors`／`object-src` 的 CSP；未知路径回落前端壳（200 HTML）、`/.git/config` 403、缺失静态资源 404；60 次连续 `/api` 请求 200=40、429=20，限流以 429 出现在访问日志。日志实测：nginx 访问与错误日志 0 条含路径、0 条含查询串标记；api 日志 0 条含标记、45 条结构化 `request_completed`、0 条 gunicorn 访问行（两处泄露在本轮修复，见复核）。容器内 8081 的 `/health` 返回 `ready`，该端口未发布到宿主机；其余路径按配置 404（演练只核到返回错误状态，未单独记录状态码）。 |
| 浏览器 | **10 项通过，两套环境各跑一遍**（按文件分批执行以适配小内存主机，含第六阶段新增的运行状态卡片断言）。隔离 QA 环境（`domain-management-qa`、独立库 `domain_qa`、8089）：`auth` 2 项 9.5 秒、`business` 1 项 12.9 秒、`cloud` 2 项 4.5 秒、`inventory` 3 项 6.0 秒、`reminders` 2 项 7.3 秒。共享开发库（2026-10-30 清洗后）：`auth` 2 项 21.8 秒、`business` 1 项 60 秒、`cloud` 2 项 25.3 秒、`inventory` 3 项 10.0 秒、`reminders` 2 项 7.1 秒。清洗前开发库上 `business`／`cloud`／`inventory` 曾失败：联调账号 `corp-test` 的 63 条同步资产让云端台账显示 20 行而不是断言的 3 行，演示数据于 2026-10-16 播种后到期窗口漂移（「30 天内到期」只剩 1 行）。清洗后仍余一处：`cloud.spec` 假定「云账号与同步」页只有一个连接，保留的停用账号触发 Playwright 严格模式冲突，已改为把断言限定在夹具自己的行（见复核）。 |
| 数据保留 | QA 库（浏览器运行结束时）：账号 10、项目 7、演示记录 8、云资产 3、续费申请 1、审计 127、待办 2（云资产、续费申请与待办为夹具数据，脚本结束时按前缀删除）。共享开发库经用户同意于 2026-10-30 清洗：先整库 `pg_dump` 备份（`dev-db-before-clean-20261030T090156Z.dump`，存于宿主机演练目录），再 `set_cloud_state corp-test --disable`（保留账号记录与 62 条同步历史），一个事务内删除其 79 条提醒事件、23 条待办、63 条资产，删除 8 条旧演示域名后 `seed_demo` 重播种（8 条，30 天内 3、过期 1）。清洗后运行结束时计数：账号 12、项目 8、演示记录 8、云资产 3、续费申请 1、审计 948、待办 2（后三者同为夹具数据）。开发环境 `ENABLE_CLOUD_SYNC=true`，重新启用 `corp-test` 会把真实资产同步回来。 |

## 1.0.0-rc.2 交付与验证（2026-11-04）

`1.0.0-rc.1` 交付后发现的缺陷与多云接入一并进入候选版本 `1.0.0-rc.2`：生产落地页依赖演示接口、nginx 限流时把完整请求行写入错误日志两处修复，以及腾讯云只读连接（连接记录厂商、按厂商凭据、同名域名「同名待核实」标记）。按用户 2026-11-04 要求，真实腾讯云密钥联调暂不进行，该功能以单元测试、浏览器用例与线上端点探针交付；rc.1 不再作为部署目标（其镜像不含上述内容）。

| 验证 | 结果与边界 |
| --- | --- |
| 发布制品 | `dist/release-1.0.0-rc.2.json`：api `sha256:ae2882de83c6…`、web `sha256:cc82b93c0a51…`，提交 `b3dda1b`、`dirty=false`；离线包 `dist/airgap-1.0.0-rc.2/`（api 230834688 字节、web 63960064 字节，含 `SHA256SUMS` 与 `RELEASE.txt`）。演练实测：两个归档 `docker load` 成功、镜像 id 与清单一致、api 镜像的 `org.opencontainers.image.revision` 标签等于清单提交、`sha256sum -c SHA256SUMS` 两个文件均 OK。本地构建，未推送；公司仓库接入后补 digest。 |
| 升级与回退 | 隔离项目 `domain-e2e-prod`、清空后的演练库：先按 rc.1 启动，`bootstrap_access` 在空账号集上成功、改密后建立会话，`ops` 报 `1.0.0-rc.1`／`2a37164f8fbc`；随后只改部署环境文件中的镜像与版本再 `up -d --wait` 升级到 rc.2，新迁移 `cloudsync/0003_cloudaccount_provider` 应用成功（`makemigrations --check` 无差异，`provider` 列与 `[('aliyun','阿里云'),('tencent','腾讯云')]` 都在库中），`ops` 报 `1.0.0-rc.2`／`b3dda1b33a4b`，四个服务 healthy；再把环境文件指回 rc.1、**数据库保持已迁移状态**，`ops` 报回 rc.1，即该迁移是加法兼容、可只回退应用；最后回到 rc.2，审计转存 82 帧到达 syslog 收集端且 `failed=0`。期间 `backup_stale` 为激活状态：本轮演练未执行备份，状态文件来自上一次演练、已过期，与版本升级无关。 |
| 生产入口 | 在 rc.2 的 web 镜像上重跑边缘探针（已核对容器 `{{.Image}}` 等于清单中的 web 镜像 id）：23 项检查全部通过，含 ALPN 协商到 HTTP/2、TLS 应答 200、静态页与 `/api` 各带六项响应头与锁定 `frame-ancestors`／`object-src` 的 CSP、未知路径回落 SPA 壳、`/.git/config` 403、缺失静态资源 404。限流与日志按正面断言核对：60 次 `/api` 请求中 200=38、429=22；nginx 访问日志 0 条含路径、0 条含查询串，**错误日志 0 条 `limiting requests`**（`limit_req_log_level notice` 生效），被限流的请求仍以 429 出现在访问日志；api 日志 0 条含查询串、121 条结构化 `request_completed`、0 条 gunicorn 访问行。容器内 8081 的 `/health` 返回 `ready`、其余路径 404，渲染编排后 api／db／worker 的发布端口均为 0、仅 web 发布 8443。 |
| 浏览器 | 在开发栈镜像上重跑两套隔离 QA（应用源码与 rc.2 相同，rc.2 之后仅文档变更）。开演示套件 **10 项通过**：`auth` 2 项、`business` 1 项、`cloud` 2 项、`inventory` 3 项、`reminders` 2 项（按文件串行执行以适配 1.8 GB 内存主机，总耗时约 30 秒）；关闭演示数据的 `landing.spec.ts` **1 项通过**，断言无演示项、落地「云端台账」、无「台账暂时无法加载」。QA 库运行结束计数：账号 10、项目 9、演示记录 8、云资产 3、续费申请 1、审计 127、待办 2（云资产、续费申请与待办为夹具数据，按前缀清理）；开发库保持不变（`ENABLE_DEMO=False`、`corp-test` 阿里云连接启用、63 条真实域名、0 条演示域名），预览恢复后 `preview_ready=200`。无演示数据的栈上 `/api/v1/demo/overview` 匿名访问返回 401（未登录不区分端点），登录后的 404 判定由 `DemoOnlyView` 的演示开关决定、由后端用例覆盖。 |

## 代码复核

本次由主会话对照完整 diff 复核。新增接口复用既有角色检查与近期认证；审计转存与告警均以稳定错误码记录，不写凭据、正文或地址；备份与恢复脚本中数据库口令只在容器内读取。

复核与演练中修复的问题：

- `django.utils.timezone.utc` 在 Django 5 已移除，syslog 帧生成改用 `datetime.UTC`（测试直接暴露）。
- 测试辅助方法 `run` 覆盖了 `unittest.TestCase.run`，改为 `record_run`；测试内重复插入信号已入队的转存行导致唯一约束冲突，改为复用信号创建的行。
- 监控的“从未成功同步”条件原本在任意一次失败后就告警，改为连接启用超过阈值才告警，与 PRD“连续两次失败或超过阈值无成功”一致。
- 备份脚本保留策略的路径前缀与单测覆盖；`bootstrap_access` 在只读根文件系统下必须显式 `--output`（已写入运维手册）。
- **审计转存的锁与只读表冲突（隔离演练发现）**：`claim`／`record_outcome` 原用 `select_for_update().select_related("event")`，PostgreSQL 会把 `FOR UPDATE` 施加到 JOIN 的每张表，而 `inventory_auditevent` 按设计已收回 UPDATE 权限，worker 以 `domain_app` 启动即报 `permission denied for table inventory_auditevent` 并反复重启，连带 `compose up --wait` 失败。审计事件不可变，已去掉 JOIN 锁；该问题已由演练复测通过。
- **运行状态页把健康的备份报成不可读（隔离演练发现）**：只有 worker 挂载了备份状态目录，而 `/api/v1/ops/status` 由 api 提供并读取同一路径，于是生产部署下该接口恒报 `backup.state=unreadable`、`healthy=false`，运维会在状态页看到「备份异常」的假象。这也解释了演练中「告警已恢复、状态页仍不可读」的矛盾：worker 侧读取正常，`backup_stale` 告警与恢复都是真实的，只有 api 侧看不到文件。已给 api 增加与 worker 相同的只读挂载，并在 `scripts/check.sh` 增加静态断言（渲染生产编排后校验两个服务都挂载状态目录且 `BACKUP_STATE_FILE` 一致）；修复后复测状态页报 `success`／`healthy=true`／归档字节数与校验位。
- **限流时 nginx 把完整请求行写进错误日志（边缘演练发现）**：`limit_req` 默认以 error 级别逐条记录被限流的请求，含路径、查询串与客户端地址，与「请求日志省略查询串与路径」的设计相悖。改为 `limit_req_log_level notice`（错误日志阈值为 warn，故不再输出），限流仍以 429 出现在精简访问日志。该修复需重建 web 镜像，`1.0.0-rc.1` 的 web 镜像早于修复（见已知问题）。
- **api 容器的 gunicorn 访问日志打印完整 URL（边缘演练发现）**：`--access-logfile -` 会记录含查询串的请求行；应用自身的结构化 `http.access` 日志已按方法、路由、状态、请求 id 与耗时记录每次请求且不含路径。生产编排去掉该参数，复测 api 日志 0 条查询串、45 条结构化记录。编排级修改，`1.0.0-rc.1` 部署即时生效。
- **运维手册对外部监控的指引有误**：原文让外部监控探测 `web` 的 `/health`，但该端点只在容器内 8081、未发布；`https://<主机>/health` 会落到前端页面。改为探测发布端口上的 `/api/health/ready`，并说明 8081 仅供 Docker 健康检查。演练探针曾误打到本机另一个 nginx 的 8081，已改为在 web 容器内核对。
- **备份与恢复脚本会作用于错误项目**：脚本默认项目名取自编排文件，演练项目名不同，脚本会对着未运行的项目执行并给出难以定位的报错。两个脚本改为先确认 `db` 服务在运行，否则以 `PROJECT_NOT_RUNNING` 退出。
- 演练夹具自身的缺陷同步修正，不属于产品缺陷：坏环境文件未指向自身、坏密钥目录缺文件、curl 缺 Origin 与跨网络命名空间不可达、就绪探测窗口过短、转存投递探针在改密后仍用初始口令（被服务端正确拒绝为 401）、演练数据库是宿主机目录挂载因此 `compose down -v` 不会清空。这些缺陷一度掩盖了真实问题的定位，修正后各项断言才反映实际结果。第六至八轮演练又修正两处：脚本用了 `subprocess.run(capture_output=True)`（需 Python 3.7，本机为 3.6）导致离线归档校验少跑一段；探针连续登录触发应用自身的登录限流（`LOGIN=429`），改为直接读库核对队列，并在 HTTP 检查前清理限流窗口。
- **侧边导航的选中态写死在第一个链接上（用户反馈）**：`style.css` 只给 `nav a:first-child` 上底色，导航本身没有"当前页"状态。演示数据开启时它恰好落在首个链接（资产总览）上；生产形态下演示入口被隐藏，第一个链接变成「我的待办」，于是无论点哪个页签，那个底色框都停在「我的待办」。这是纯前端缺陷，也是用户 2026-11-04 报告的现象。修复：`Workspace.vue` 新增 `activeNav`，按当前页绑定 `active` 与 `aria-current="page"`；资产总览与域名台账是同一页的两个锚点，由页内 hash 区分，任何时刻只有一个选中项。浏览器用例同步加两条断言（开演示套件「全站只有一个选中项」、关闭演示套件「点页签选中态跟着移动」），两套 12 项通过。该修复只改前端，见已知问题中的版本说明。
- 浏览器用例补充运行状态卡片断言。
- **`cloud.spec` 假定云连接只有一个**：「云账号与同步」页的「立即同步」「最近记录」按钮用页面级定位，库里一旦有第二个连接（哪怕已停用）就触发 Playwright 严格模式冲突。改为限定在夹具自己的表格行内定位，QA 与清洗后的开发库都复测通过；用例不再要求共享库里只有夹具的连接。
- **生产落地页依赖演示接口（用户反馈后发现）**：登录后默认落到「域名台账」演示页，而生产禁止 `ENABLE_DEMO`、演示接口返回 404，生产用户第一屏会是「台账暂时无法加载」，「资产总览」「域名台账」两个导航项为死链。修复：会话载荷新增 `demo_enabled`（与后端共用 `config/features.py::demo_available` 的判断），演示不可用时隐藏两项并落地「云端台账」；新增只在无演示数据的栈上运行的 `landing.spec.ts`；浏览器夹具改为自带项目，不再依赖 `seed_demo`。开发预览已切为 `ENABLE_DEMO=false`，与生产形态一致。

这是开发中的自查复核，不能替代公司独立人工代码审计或第三方等保测评。

## 环境限制与说明

- 演练主机总内存 1.8 GB：并发构建与多栈同时运行会触发内核 OOM（本轮曾导致镜像构建超时、容器 DNS 解析失败与浏览器进程被 OOM 杀死）。验证改为串行执行、演练栈下调内存上限，并在浏览器检查期间暂停预览的 worker。
- 本机 shell 与 Docker 守护进程不在同一网络命名空间：容器发布的回环端口只能从守护进程视角访问，因此所有 HTTP 断言都在共享宿主网络命名空间的探针容器内执行；本机命名空间直连返回 `000`，不是部署缺陷。
- 证书文件权限：`0600`／`0400` 会让 web 容器以 uid 101 读不到证书而反复重启（nginx 报 `cannot load certificate ... Permission denied`），必须 `0444`；该现象已写入运维手册。
- 演练数据库位于宿主机目录挂载，`compose down -v` 不会清空；重跑演练前须清空该目录，否则 `bootstrap_access` 因账号已存在而拒绝。

## 已知问题

- **`1.0.0-rc.1` 镜像早于两处修复与多云功能**：web 镜像在被限流时仍会把请求行（含路径与查询串）写入错误日志；api 与 web 镜像也早于演示页落地修复，生产登录后的首屏仍是「台账暂时无法加载」；rc.1 同样不含腾讯云连接与按厂商凭据。以上内容都已进入 `1.0.0-rc.2`（见「1.0.0-rc.2 交付与验证」），**rc.1 不再作为部署目标**；gunicorn 访问日志的修复在编排层，rc.1 部署即时生效。
- **候选版本不能直接投用**：公司仓库与内部依赖源、正式可信证书、公司 SMTP、独立管理的集中日志平台、公司 KMS／Vault 与备份公钥均未接入；邮件送达、集中转存送达与加密备份没有外部联调。阿里云只读同步已在开发环境以公司测试账号 `corp-test` 联调（2026-10-15 起 62 次同步全部成功、63 个域名），生产环境的接入待上述条件具备后进行。
- **审计转存恢复不立即清空积压**：投递失败按 1／5／15／60／240 分钟退避，sink 长时间中断后已多次失败的记录要等退避到点才会重投。演练实测 205 条积压 90 秒排空到 88 条，其余按退避节奏继续；`failed` 只在 5 次失败后出现（演练全程为 0）。运维需知悉该行为，紧急时可先修 sink 再用 `retry_auditforward` 重排。
- **运行状态页依赖 worker 与 api 各自能看到状态目录**：本轮已修复 api 缺挂载的问题，并在 `scripts/check.sh` 增加静态断言（渲染生产编排后校验 api 与 worker 都挂载状态目录），避免同类接线问题再次静默出现。
- **告警邮件在演练环境无法送达**（未配置公司 SMTP，`ENABLE_NOTIFICATIONS=false`）：告警状态、开启／恢复事件与通知错误码都已落库与写审计，但"收到邮件"本身未验证。
- **`1.0.0-rc.2` 的镜像早于侧边导航高亮修复**：该缺陷由用户 2026-11-04 反馈（见复核），只影响前端，rc.2 的离线包仍可部署，只是页签选中态停在「我的待办」；下一次候选构建时带上（与腾讯云真实密钥联调一并切版，或按用户要求随时切）。开发预览已重建并运行含该修复的镜像。
- 主机资源受限（1.8 GB 内存）导致浏览器用例只能按文件分批执行，见环境限制一节。

## 当前边界与下一步

- 公司条件未具备：私有仓库与内部依赖源、正式可信证书、公司 SMTP、独立管理的集中日志平台（WORM／留存策略）、公司 KMS／Vault 与备份公钥。因此邮件送达、集中转存送达、加密备份均未完成外部联调；阿里云只读同步已在开发环境以公司测试账号验证，生产环境尚未接入。
- 生产启动自检已能拒绝不安全配置，但**候选版本仍不能直接用于生产**；独立人工代码审计、等保测评与正式投用条件另行验收。
- 下一步（第八周）：内网受控试运行、资产对账、用户验收、运维交接与发布包准备；外部条件具备后补充真实凭据联调。
- 多云接入（2026-11-03 开工）：连接记录云厂商（`CloudAccount.provider`）、同步层统一分页结构、腾讯云只读客户端（标准库实现 TC3 签名，以官方 SDK 算法的逐字转写作为测试基准）、按厂商的凭据键名与配置脚本、连接页与台账的厂商标识、同名域名"同名待核实"标记均已实现并有单元测试与浏览器用例覆盖。2026-11-04 用一次性假凭据向线上 `domain.tencentcloudapi.com` 发真实签名请求，服务端返回 `AuthFailure.SecretIdNotFound`，说明线上服务已解析并接受本系统的请求格式与 TC3 授权头（详见 [腾讯云只读接入](TENCENT_CONNECT.md) 的联调证据）。**按用户 2026-11-04 要求，真实腾讯云密钥联调暂不进行**：多云同步功能以代码、单元测试、浏览器用例与线上探针交付，密钥到位后按同文档配置即可、无需改码。该功能已随 `1.0.0-rc.2` 交付，验收证据见「1.0.0-rc.2 交付与验证」。
