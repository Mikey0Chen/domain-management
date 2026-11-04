# 域名资产管理系统

第六阶段候选版本 `1.0.0-rc.2`：Vue 3 + TypeScript、Django 5.2 LTS + Django REST Framework、PostgreSQL 17、Docker Compose v2。

当前支持：用户名和密码登录、角色与项目授权、账号停用、审计、模拟台账，以及阿里云与腾讯云只读分页同步、云端台账、同步状态与记录，以及资产归属编辑、批量维护、CSV 导出、续费审批／执行登记／云侧核验，以及到期扫描、我的待办、升级提醒与邮件通知（渠道未配置或开关关闭时记录为已抑制），以及生产 Compose 部署、发布与回退、备份与恢复、运行监控告警和集中审计转存。**公司仓库、内部依赖源、正式证书、公司 SMTP、集中日志平台与密钥管理设施尚未接入；生产环境真实云接入、邮件送达与集中转存均未联调（阿里云只读同步已在开发预览以公司测试账号联调；腾讯云以假凭据验证了线上请求与签名格式，真实密钥联调按需进行）。生产启动自检会拒绝不安全配置，但候选版本仍不能直接用于生产。** 模拟域名限定为 `.example`，与云端资产分别保存和展示。

本次服务器预览入口：**https://47.94.123.202:8088**。账号领取、首次登录与证书核对见 [预览访问说明](docs/PREVIEW_ACCESS.md)。

## 快速启动开发演示

环境要求：Linux、Docker Engine、Compose v2、Python 3.6+（仅运行部署脚本）、OpenSSL 1.1.1+。应用运行时由镜像提供，不使用宿主机 Python。首次构建需要访问镜像与依赖源；内部源及离线安装在部署阶段接入。

```sh
git clone <公司仓库地址> domain-management
cd domain-management
git checkout <已审核的提交或版本>
sh scripts/dev_up.sh
python3 scripts/bootstrap_access.py
```

当前公司仓库地址尚未配置；本地项目已存在时，进入项目目录启动即可。初始化账号脚本仅用于首次安装且账号集为空时；不会重置已有账号，日常重启无需重复执行。

脚本生成本地配置、随机密钥和 30 天自签名证书，构建镜像、启动 PostgreSQL、执行迁移、等待服务健康，再写入 8 条演示资产。重复执行不会覆盖密钥、证书或已有演示记录。默认访问 **https://127.0.0.1:8088**。如端口冲突，在 `.env` 中调整 `WEB_PORT`。

新安装默认仅监听本机，可通过经授权的 SSH 转发访问。本次服务器依照用户要求开放 HTTPS 8088，其他环境的公网配置步骤见访问说明。证书指纹确认后，仅信任该开发证书或添加对应站点例外；正式使用应更换公司认可的可信证书。

初始账号 `domain-admin`、`security-admin` 的随机密码只写入 `.secrets/initial_access.json`，权限 `0600`。各自使用者首次登录须设置至少 12 字符的个人密码；初始文件按公司凭据交付要求保管和清理，不放入 Git、聊天或工单正文。

```sh
docker compose ps
docker compose logs --tail=100 api worker
docker compose stop
docker compose start
```

`stop` 保留数据库卷。重建应用容器或镜像不会删除资产数据。`.env`、`.secrets/`、数据库卷、备份与日志均不入库；不要用删除数据卷的方式升级应用。

## 开发服务

| 服务 | 职责 | 宿主机端口 |
| --- | --- | --- |
| web | Nginx + Vue、HTTPS、同源 API 代理 | 默认 127.0.0.1:8088，本次预览 0.0.0.0:8088 |
| api | Django/Gunicorn 认证、授权、演示台账与审计 | 不映射 |
| worker | 心跳、过期会话清理、显式启用后的只读同步与重试、到期扫描与通知发送 | 不映射 |
| migrate | 一次性迁移任务，失败则阻止后续服务启动 | 不映射 |
| db | 开发 PostgreSQL，命名卷持久化 | 不映射 |

`api` 与 `worker` 使用同一后端镜像。worker 在显式配置只读连接并开启 `ENABLE_CLOUD_SYNC=true` 后执行云厂商查询（按连接登记的厂商选择客户端与凭据键名，见 [腾讯云只读接入](docs/TENCENT_CONNECT.md)）；到期扫描默认执行并生成系统内待办，邮件发送需 `ENABLE_NOTIFICATIONS=true` 且在 worker 上配置 SMTP，否则通知任务记录为已抑制、不外发。演示资产 API 拒绝写请求，`ENABLE_DEMO=false` 可关闭演示资产接口。`APP_ENV=production` 仍拒绝启动。

云凭据与 SMTP 凭据仅挂载给 worker，不由网页接收或回显。接入前请阅读 [阿里云只读接入说明](docs/ALIYUN_CONNECT.md) 与 [邮件通知配置说明](docs/NOTIFY_SMTP.md)，按官方接口核对的 RAM 权限配置专用测试身份；不使用主账号凭据，SMTP 使用公司邮件账号或授权码。

域名管理员只能访问明确获授范围；业务负责人可维护授权项目内用途／备注并申请续费，单独授权的审批人可审批他人的申请。安全管理员管理普通角色账号但不能读资产、删审计或修改自身及其他系统／安全管理员。审计员仅能查询审计。详见 [权限及会话设计](docs/ARCHITECTURE.md)。

开发 PostgreSQL 的初始化用户具有测试数据库管理能力，只限演示。生产须分离迁移身份与最小权限运行身份，接入正式密钥和集中审计服务，并验证 TLS、公司认可的认证强度、数据范围权限等要求。

## 生产部署与运维

生产编排在 `deploy/compose.prod.yaml`：镜像按 digest 拉取、api／db／worker 不发布端口、worker 独占出站网络、数据库分离迁移与运行身份、密钥与凭据只从仓库外的文件挂载。完整步骤见 [部署与运维手册](docs/DEPLOYMENT.md)。

- 发布与回退：`scripts/release_build.sh --version <版本> [--registry <仓库>] [--push]` 产出 `dist/release-<版本>.json`，把其中的 digest 写进部署环境文件的 `API_IMAGE`／`WEB_IMAGE`；回退即指回上一版本 digest 后 `docker compose up -d`。
- 备份与恢复：`scripts/backup.sh` 以数据库属主身份（自托管库的引导超级用户，仅运维工具使用）在 db 容器内执行 `pg_dump`，校验归档、可选 GPG 加密、按份数保留，并写 `last_backup.json` 供告警与运行状态页读取；`scripts/restore_backup.sh` 在单事务内恢复并重授权限，失败不改动现有数据。
- 集中审计：配置 `AUDIT_SINK=http|syslog` 后，每条审计事件在同一事务写入转存队列，worker 退避重试，失败可用 `retry_auditforward` 重排；滞后与失败进入运行告警。投递至少一次，载荷带事件 ID 供日志平台去重。
- 监控告警：worker 每分钟检查备份过期、同步连续失败、通知失败、审计转存滞后与到期扫描停止，按 `ALERT_SILENCE_MINUTES` 静默重复提醒，条件恢复后发恢复通知；运行状态见 `GET /api/v1/ops/status` 与「通知规则」页。
- 生产启动自检：`APP_ENV=production` 时校验 HTTPS、允许主机与 CSRF 来源、演示开关、告警收件人、审计目标以及密钥文件类型与权限，任一不合规即拒绝启动并打印中文原因。
- 内部依赖源：构建时用 `PYTHON_IMAGE`／`NODE_IMAGE`／`NGINX_IMAGE`／`PIP_INDEX_URL`／`PIP_TRUSTED_HOST`／`NPM_REGISTRY` 指向公司镜像与包源，依赖仍由锁文件与哈希固定。

## 接口与数据

除健康检查和登录流程外，接口均要求完成密码登录及必要的初始改密；所有 POST/PATCH 要求 CSRF。资产列表、统计、搜索和详情使用相同的项目权限过滤。

- `GET /api/v1/auth/session`：当前用户及 CSRF token。
- `POST /api/v1/auth/login`、`/api/v1/auth/password/initial`、`/api/v1/auth/logout`：密码登录、首次改密和退出；旧 MFA 接口已移除。
- `GET/POST /api/v1/accounts`、`PATCH /api/v1/accounts/<ID>`、`GET/POST /api/v1/projects`：安全管理员专用；账号列表暂取前 200 个。
- `GET /api/v1/audit`：审计员查询最近 100 条。
- `GET /api/v1/cloud/assets?q=&risk=all&page=1`、`/api/v1/cloud/assets/<UUID>`：项目授权范围内的云端资产；日期未知及最近观察状态明确展示。
- `PATCH /api/v1/cloud/assets/<UUID>/business`：带版本号的业务字段修改。
- `GET /api/v1/cloud/options`、`POST /api/v1/cloud/assets/batch`、`POST /api/v1/cloud/assets/export`：授权项目／人员选项、最多 100 项批量维护、当前筛选最多 5000 条 CSV 导出。
- `POST /api/v1/cloud/assets/<UUID>/renewals`、`GET /api/v1/renewals`、`GET/POST /api/v1/renewals/<UUID>`：提交申请、查询、审批／退回／执行登记／撤销。只读同步负责核验，没有人工强制“已核验”接口。
- `GET /api/v1/cloud/accounts`、`GET/POST /api/v1/cloud/accounts/<UUID>/runs`：全项目域名管理员或系统管理员查看连接、查询最近 20 次任务及提交只读同步。
- `GET /api/v1/reminders?status=&q=&page=`、`GET /api/v1/reminders/<UUID>`、`POST /api/v1/reminders/<UUID>`：项目授权范围内的到期待办、详情与“确认已知悉”（带版本号，审批人只读）。
- `GET/PATCH /api/v1/notify/rules`、`GET /api/v1/notify/status`、`POST /api/v1/notify/scan`、`POST /api/v1/notify/test`、`POST /api/v1/notify/tasks/<UUID>/retry`：全项目域名管理员或系统管理员配置提醒规则与收件人、查看渠道状态、触发只读扫描与测试邮件、重试失败发送。
- `GET /api/v1/ops/status`：全项目域名管理员或系统管理员查看发布版本与提交、worker 心跳、备份新鲜度、审计转存队列、运行告警、通知失败数与云连接最近成功时间。

- `GET /api/health/live`：进程存活。
- `GET /api/health/ready`：数据库可查询且基础表已迁移；失败返回 503，不泄露连接信息。
- `GET /api/v1/demo/overview`：演示资产统计及 worker 心跳状态。
- `GET /api/v1/demo/domains?q=&risk=all&page=1`：每页 20 条，支持 `due`、`unassigned`、`expired` 筛选。
- `GET /api/v1/demo/domains/<UUID>`：读取详情并保存访问审计。

30 天内到期包含今天及第 30 天，不包含已过期资产；自动续费为未知时保留 `null`。日期基于北京时间计算。演示数据初始化日期固定保存，重启不会不断延长到期日。

所有 API 响应包含服务端生成的 `X-Request-ID`，禁止缓存。权限变更与审计原子提交；审计持久化失败时不返回成功业务响应。登录、拒绝访问、授权变更和资产读取均有审计。当前数据库审计表**不具备独立防篡改留存能力，也不代表已经满足等保要求**。

## 本地开发和检查

前端需要 Node.js 22.12+（容器使用 Node 24）；宿主机后端工具需要 Python 3.11+ 和 uv。不要用旧版系统 Python 运行 Django。

```sh
uv venv --python 3.12 .venv
uv pip sync --python .venv/bin/python --require-hashes backend/requirements-dev.lock
cd frontend
npm ci --ignore-scripts
cd ..
sh scripts/check.sh
```

`check.sh` 检查格式、类型、Python 静态安全规则、基础密钥规则、证书生成回归、迁移差异，并在开发 PostgreSQL 中创建独立测试数据库运行后端测试。第六阶段起还执行生产配置与密钥校验、审计转存、监控告警的运行状态接口测试（`backend/config/tests.py`、`backend/inventory/test_*.py`），并可用 `scripts/release_build.sh`、`scripts/backup.sh`、`scripts/restore_backup.sh` 完成发布与备份演练。证书测试严格检查扩展、访问地址、签名及公私钥匹配，避免宿主机默认配置生成浏览器无法解析的证书。完整检查依赖运行中的 Compose 环境。基础密钥规则只是早期检查，后续接入公司正式扫描服务和 Git 历史检查。

```sh
.venv/bin/pip-audit --disable-pip --no-deps --cache-dir /tmp/domain-pip-audit -r backend/requirements.lock
cd frontend
npm audit
npx playwright install chromium
cd ..
python3 scripts/browser_check.py
```

浏览器脚本只允许实际绑定回环地址的隔离预览，自动创建随机临时账号并在结束后清理账号、会话和凭据；公网开放后请在独立开发实例测试。它验证完整首次登录、授权管理、搜索、筛选、详情、错误重试和移动布局，截图放入 `artifacts/`。仅对该回环测试实例允许自签名证书；为避免记录认证秘密，Playwright trace 关闭。测试期间不要重建 API 容器。全新 Linux 系统可能需要安装浏览器系统依赖。

本次隔离验收使用独立 Compose 项目 `domain-management-qa`、独立数据库 `domain_qa` 和本机 8089 端口。设置 `COMPOSE_FILE=compose.yaml:deploy/compose.qa.yaml COMPOSE_PROJECT_NAME=domain-management-qa WEB_BIND=127.0.0.1 WEB_PORT=8089 DB_NAME=domain_qa ENABLE_CLOUD_SYNC=false` 后，依次执行启动、`seed_demo`、`scripts/check.sh` 和 `scripts/browser_check.py`，不要与镜像构建同时运行。QA 覆盖配置使用单个 API worker，后台 worker 按需启用 `qa-worker` profile；业务 worker 行为由后端用例验证。小内存服务器上两套环境及浏览器会带来明显资源竞争，完成后移除临时 QA 环境。生产容量验证另行进行。

## 项目结构与进度

- `backend/`：API、演示模型、迁移、worker 命令、后端测试及带哈希依赖锁。
- `frontend/`：页面、类型定义、浏览器测试及 npm 锁文件。
- `deploy/`、`compose.yaml`、`scripts/`：开发部署与验证工具。
- [产品文档](docs/PRD.md)、[开发计划](docs/DEVELOPMENT_PLAN.md)、[架构与安全边界](docs/ARCHITECTURE.md)。
- [界面规范](DESIGN.md)、[第一阶段交付记录](docs/PHASE_1_REPORT.md)、[第二阶段交付记录](docs/PHASE_2_REPORT.md)。
- [第四阶段交付记录](docs/PHASE_4_REPORT.md)、[业务操作说明](docs/BUSINESS_WORKFLOW.md)。
- [第三阶段交付记录](docs/PHASE_3_REPORT.md)、[阿里云只读接入及联调](docs/ALIYUN_CONNECT.md)。
- [第五阶段交付记录](docs/PHASE_5_REPORT.md)、[邮件通知接入及联调](docs/NOTIFY_SMTP.md)。
- [第六阶段交付记录](docs/PHASE_6_REPORT.md)、[生产部署与运维](docs/DEPLOYMENT.md)。
- [腾讯云只读接入及联调](docs/TENCENT_CONNECT.md)：多云连接按厂商选择客户端与凭据，资产、提醒、续费流程不区分厂商。

此目录是独立仓库边界，不要上传父目录 `.codex`。代码已推送到私有仓库备份；公司远程地址、正式版本发布与生产投用仍未进行。
