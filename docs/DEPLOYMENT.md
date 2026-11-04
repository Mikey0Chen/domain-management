# 部署与运维手册

适用版本：`1.0.0-rc.2` 候选版本及其后续小版本。本文覆盖生产 Compose 的首次部署、发布与回退、备份恢复、监控告警、集中审计转存与密钥注入，以及常见故障处置。开发与预览环境的启动方式见 [README](../README.md) 与 [预览访问说明](PREVIEW_ACCESS.md)。

**当前边界**：公司仓库、内部依赖源、正式 SMTP、集中日志平台与密钥管理设施尚未接入；本文标注了这些接入点。按现阶段要求，生产配置缺失关键项时应用会**拒绝启动**并给出中文原因，而不是降级运行。

## 1. 部署形态

`deploy/compose.prod.yaml` 描述单台内部服务器上的生产编排：

| 服务 | 职责 | 网络 | 说明 |
| --- | --- | --- | --- |
| `web` | Nginx + 前端静态资源、HTTPS 入口、`/api` 反向代理 | `edge`（发布端口）、`app` | 容器内监听 8443，不需要特权端口 |
| `api` | Django/Gunicorn 接口 | `app`（仅内部） | 只读根文件系统，cap_drop ALL |
| `worker` | 心跳、同步、提醒、审计转存、告警检查 | `app` + `egress` | 唯一访问外部服务的组件 |
| `db` | PostgreSQL 17（自托管时） | `app` | 数据卷持久化，不发布端口 |
| `db-init` / `db-finalize` | 一次性任务：创建角色、迁移后重授权限 | `app` | 失败即阻止发布 |
| `migrate` | 一次性迁移任务 | `app` | 失败即阻止发布 |

应用镜像在构建机上产出、按 **digest** 拉取，应用服务器不做构建。数据库、密钥、凭据、证书都在仓库之外的 `/etc/domain-management`。

## 2. 主机前置条件

- Linux 主机，Docker Engine 与 Compose v2，`docker compose` 在 root 的 PATH 中（cron 需要绝对路径）。
- 仓库放到固定位置，例如 `/opt/domain-management`，只读部署权限。
- 目录（属主 root，仓库之外）：

```sh
install -d -m 0700 /etc/domain-management /etc/domain-management/credentials
install -d -m 0700 /etc/domain-management/secrets /etc/domain-management/tls
# 以目录挂载给 worker 的凭据目录需对容器内低权限用户可读；外层 0700 已限制宿主机访问
install -d -m 0755 /etc/domain-management/credentials/cloud_accounts
install -d -m 0755 /etc/domain-management/credentials/notify_channels
install -d -m 0755 /etc/domain-management/credentials/audit
install -d -m 0755 /var/lib/domain-management/state
install -d -m 0700 /var/lib/domain-management/backups
```

权限模型：容器以低权限用户运行（api／worker 为 uid 10001，web 为 uid 101），挂载进容器的文件与目录必须对其可读；宿主机上的隔离由外层 `0700` 目录（`/etc/domain-management`、`credentials`、`secrets`、`tls`）保证。凭据与证书文件一律 `0444`，不留写位或执行位；备份归档 `0600`，只供宿主机上的 root 使用。

- 密钥文件（每个文件只含一行内容，**不要**有写位或执行位；目录权限才是真正的隔离）：

```sh
umask 077
head -c 64 /dev/urandom | base64 > /etc/domain-management/secrets/django_secret_key
head -c 32 /dev/urandom | base64 > /etc/domain-management/secrets/db_owner_password
head -c 32 /dev/urandom | base64 > /etc/domain-management/secrets/db_migrate_password
head -c 32 /dev/urandom | base64 > /etc/domain-management/secrets/db_app_password
chmod 0444 /etc/domain-management/secrets/*
```

  生产启动会校验这两个必需密钥文件（`DJANGO_SECRET_KEY`、`DB_PASSWORD`）：必须是绝对路径的普通文件、不是符号链接、不超过 4096 字节、且**不含写位或执行位**（`0444`／`0440`／`0400` 通过，`0644` 会被拒绝）。

- TLS 证书：把公司证书放成 `tls/tls.crt`、`tls/tls.key`，两者均为 `0444`（nginx 以 uid 101 读取；`tls` 目录本身 `0700`）。开发自签证书**不能**用于生产。
- 环境文件：把 `deploy/env.prod.example` 复制为 `/etc/domain-management/env`，逐项填写；该文件只放**路径**，不放密钥内容。`ALERT_RECIPIENTS` 必填（生产会校验邮箱格式）。
- 云凭据、SMTP 凭据按 [阿里云只读接入说明](ALIYUN_CONNECT.md) 与 [邮件通知配置说明](NOTIFY_SMTP.md) 生成到对应凭据目录。凭据目录必须**先存在**：Compose 配置了 `create_host_path: false`，缺目录时会直接报错而不是静默创建空目录。

## 3. 发布制品与内部依赖源

构建机（可访问内部构建源）上执行：

```sh
sh scripts/release_build.sh --version 1.0.0-rc.2 \
  --registry registry.example.internal/domains --push --save-dir /srv/release
```

- 脚本拒绝脏工作区（可用 `--allow-dirty` 显式覆盖并记入清单），把版本、提交、镜像 id 与 digest 写入 `dist/release-<version>.json`；`--push` 后清单里的 digest 就是 `env` 文件要固定引用的值；`--save-dir` 为内网隔离线传输生成 `docker save` 归档，并同时写入 `SHA256SUMS`（到达后先 `sha256sum -c SHA256SUMS`）与 `RELEASE.txt`（版本、提交、镜像 id 与装载固定步骤），便于随包交付与核对。
- **内部依赖源**通过环境变量传入，Dockerfile 已支持：

| 变量 | 作用 |
| --- | --- |
| `PYTHON_IMAGE` / `NODE_IMAGE` / `NGINX_IMAGE` | 改用内部镜像仓库的等价基础镜像 |
| `PIP_INDEX_URL` / `PIP_TRUSTED_HOST` | 内部 PyPI 镜像与其主机名（requirements.lock 仍强制哈希校验） |
| `NPM_REGISTRY` | 内部 npm 源 |

未设置时保持公共默认源；依赖版本仍由锁文件与哈希固定。内部源接入前，构建需要出网。

## 4. 首次部署

1. 填好 `/etc/domain-management/env`：至少设置 `API_IMAGE`、`WEB_IMAGE`（release 清单里的 digest 形式）、`DJANGO_ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS`、`ALERT_RECIPIENTS`、`HTTPS_ENABLED=true`、`ENABLE_DEMO=false`。
2. 在仓库目录启动：

```sh
docker compose -f deploy/compose.prod.yaml --env-file /etc/domain-management/env up -d --wait
```

启动顺序由依赖约束保证：`db` 健康 → `db-init`（创建 `domain_owner`／`domain_migrate`／`domain_app` 与默认权限）→ `migrate` → `db-finalize`（对已存在表授权、回收审计表写权限之外的全部权限）→ `api`／`worker`／`web`。

3. 初始化账号（仅首次、账号集为空时执行一次）：

```sh
# 容器根文件系统只读，凭据文件先写到容器内 tmpfs，再取回宿主机
docker compose -f deploy/compose.prod.yaml exec -T api \
  python manage.py bootstrap_access --output /tmp/initial_access.json
docker compose -f deploy/compose.prod.yaml exec -T api cat /tmp/initial_access.json \
  > /root/initial_access.json
chmod 600 /root/initial_access.json
docker compose -f deploy/compose.prod.yaml exec -T api rm -f /tmp/initial_access.json
```

命令拒绝在已有账号时重复执行，也不会覆盖已存在的输出文件。初始密码只写入上面取回的 `0600` 文件，交付后按公司凭据要求保管与清理；首次登录强制改密。

4. 核对：`https://<允许的域名>/api/health/ready` 返回 `{"status":"ready"}`；用初始账号登录并强制改密；在「通知规则」页确认运行状态卡片。

**启动被拒绝**是预期保护。例如 `HTTPS_ENABLED` 未开、`DJANGO_ALLOWED_HOSTS` 为空或含通配、`CSRF_TRUSTED_ORIGINS` 不是明确 https 来源、开启了 `ENABLE_DEMO`、`AUDIT_REQUIRE_SINK=true` 却没配 `AUDIT_SINK`、`ALERT_RECIPIENTS` 为空或格式错、密钥文件权限过宽等，`migrate`／`api` 会以中文原因退出并阻止后续服务启动。修好配置再 `up -d` 即可，不会留下半启动状态。

## 5. 日常检查

- 服务状态：`docker compose -f deploy/compose.prod.yaml ps`；日志 `docker compose logs --tail=200 api worker`（JSON 结构化；生产编排关闭了 gunicorn 自身的访问日志，请求路径与查询串不进日志，nginx 的访问日志同样只记方法、状态、字节数与耗时）。
- 健康接口：`/api/health/live`（进程存活）、`/api/health/ready`（数据库可查询且已迁移）。
- 运行状态页（域名管理员／系统管理员）：`GET /api/v1/ops/status` 与前端「通知规则」页的运行状态卡片，包含发布版本与提交、worker 心跳、备份新鲜度、审计转存队列、告警状态、通知失败数、各云连接最近成功时间。
- 外部监控探测发布端口上的 `https://<主机>/api/health/ready`（经 nginx 到 api，同时覆盖入口与应用）。`web` 容器内 8081 端口的 `/health` 只供 Docker 健康检查使用，没有发布到宿主机，对外不可达；`https://<主机>/health` 会落到前端页面而不是健康接口，不要用它判断健康。worker 无独立端口，用 `ops/status` 中的心跳或在监控系统里读取容器健康状态（`checkworker` 45 秒内无心跳即不健康）。

## 6. 备份与恢复

备份在应用主机上以 cron 执行（**不要**放进容器）：

```sh
# /etc/cron.d/domain-management-backup
PATH=/usr/local/bin:/usr/bin:/bin
30 2 * * * root ENV_FILE=/etc/domain-management/env sh /opt/domain-management/scripts/backup.sh >> /var/log/domain-management-backup.log 2>&1
```

`scripts/backup.sh` 的行为：

- 以**数据库属主身份**（自托管数据库的引导超级用户，只供运维工具使用，应用从不以此身份连接）在 `db` 容器内执行 `pg_dump --format=custom`；口令从容器内已挂载的 Compose secret 读取，不出现在宿主机命令行。
- 校验归档可被 `pg_restore --list` 读取；`BACKUP_GPG_RECIPIENT` 非空时用公司 GPG 公钥加密（建议填**指纹**）。
- 归档写入 `BACKUP_DIR`（`0600`），保留最新 `BACKUP_KEEP`（默认 14）份，失败时**从不删除**旧归档。
- 写 `STATE_DIR/last_backup.json`（`0644`，只含文件名、大小、摘要与时间，不含任何密钥）；worker 读取它产生新鲜度告警，api 读取同一文件在运行状态页展示，两个服务都以只读方式挂载该目录，目录本身需对容器内低权限用户可读（`0755`）。未配置加密时状态里 `encrypted=false`——**公司密钥设施接入前，生产加密备份尚未满足 S-10 要求**，需按公司要求补齐。

恢复：

```sh
# 只看归档内容
ENV_FILE=/etc/domain-management/env sh scripts/restore_backup.sh --list /var/lib/domain-management/backups/xxx.dump
# 真实恢复（会替换在线数据库，需显式确认）
CONFIRM_RESTORE=yes ENV_FILE=/etc/domain-management/env sh scripts/restore_backup.sh /path/to/xxx.dump
```

两个脚本按 `deploy/compose.prod.yaml` 中的项目名 `domain-management` 操作；若栈以其他项目名启动，执行前设置 `COMPOSE_PROJECT_NAME`。

恢复流程：停 `api`／`worker` → 以**迁移身份**在单事务中 `pg_restore --clean --if-exists --no-owner` （失败则整体回滚、数据库不变）→ 重跑 `db-finalize` 重授权限与审计表限制 → `up -d --wait` 并应用比备份更新的迁移。加密归档先 `gpg --decrypt`。恢复后核对资产与审计计数、登录一次、在运维记录里留痕。

**演练要求**：上线前与每次发布候选版本时至少完成一次「备份 → 在隔离目标恢复 → 对账」的演练，并把结果记入阶段报告；恢复目标沿用 PRD 的 RPO ≤ 24 小时、RTO ≤ 4 小时（业务数据）。

## 7. 升级与回退

升级（固定 digest 的滚动替换）：

```sh
# 1) 先做一次备份并确认 last_backup.json 为 success
# 2) 修改 /etc/domain-management/env 里的 API_IMAGE / WEB_IMAGE / RELEASE_VERSION / RELEASE_COMMIT
docker compose -f deploy/compose.prod.yaml --env-file /etc/domain-management/env pull
docker compose -f deploy/compose.prod.yaml --env-file /etc/domain-management/env up -d --wait
```

`migrate` 先于 `api`／`worker` 运行；迁移失败会阻止新版本启动，旧容器仍保持上次状态。**数据库迁移不做自动回滚**：回退应用镜像前若迁移含不可逆变更，必须从备份恢复数据库。

回退：把 `API_IMAGE`／`WEB_IMAGE` 指回上一版本 release 清单里的 digest，重复上面的 `pull` + `up -d --wait`。回退后确认 `/api/v1/ops/status` 的 `release.version` 与 `release.commit` 已回到旧版本。

## 8. 监控与告警

worker 每分钟检查五类条件，写成 `AlertState` 状态行，并复用提醒邮件的 SMTP 渠道发给 `ALERT_RECIPIENTS`：

| 条件 | 触发 | 默认阈值 |
| --- | --- | --- |
| `backup_stale` | 备份状态文件缺失／最后一次失败／超过阈值 | `BACKUP_MAX_AGE_HOURS=26` |
| `sync_failing` | 某启用连接连续两次同步失败，或超过阈值无成功 | `SYNC_STALE_HOURS=26` |
| `notify_failures` | 通知失败队列非空 | — |
| `audit_backlog` | 审计转存失败非空，或最久待转存超过阈值 | `AUDIT_LAG_ALERT_SECONDS=300` |
| `scan_stale` | 到期扫描超过阈值无成功 | `SCAN_STALE_HOURS=30` |

- 同一条件首次出现立即发一封告警；未恢复前按 `ALERT_SILENCE_MINUTES`（默认 60）重复提醒；恢复后发一封恢复通知（此前成功发过才发）。
- 收件人为空或渠道未配置时**不外发**，但状态行与审计事件照常记录，运行状态页会显示「邮件未送达：…」。生产启动校验会拦住空收件人，因此该情形主要出现在联调期。
- 告警邮件与提醒邮件共用 `ENABLE_NOTIFICATIONS` 与 worker 的 SMTP 凭据；worker 自身宕机无法自己告警，需由外部监控发现（见第 5 节）。

## 9. 集中审计与密钥

**审计转存**（PRD 8.3）：配置 `AUDIT_SINK` 后，每条审计事件都会在**同一事务**里写入转存队列表 `inventory_auditforward`，worker 按 1／5／15／60／240 分钟退避重试；5 次仍失败的行进入失败队列并触发 `audit_backlog` 告警。投递语义是 at-least-once，载荷携带 `event_id` 供日志平台去重。

- `AUDIT_SINK=http`：`AUDIT_SINK_URL` 必须为 https；可选 `AUDIT_CREDENTIALS_DIR/sink.json`（`{"token": "..."}`）作为 Bearer 凭据，2xx 视为成功，408／425／429／5xx 重试，其余 4xx 视为永久拒绝。
- `AUDIT_SINK=syslog`：`AUDIT_SINK_ADDRESS` 为 `主机:端口`，RFC 5424 over TCP（facility 13，换行分帧），传输层加密依赖日志平台的受控网络或前置转发。
- `AUDIT_REQUIRE_SINK=true` 时生产启动要求 `AUDIT_SINK` 不能为 `none`。
- 人工重排失败行：`docker compose ... exec -T worker python manage.py retry_auditforward [--id <uuid>] [--limit N]`。
- 数据库侧 `domain_app` 对 `inventory_auditevent` 只有 `SELECT`／`INSERT`（不能 UPDATE／DELETE／TRUNCATE），转存队列表允许增删改。

**密钥**：当前只实现文件提供方（`SECRET_PROVIDER=file`）。设成 `kms`／`vault` 等未实现的名字会被**明确拒绝**而不是静默回落到文件，避免降级。公司 KMS/Vault 接入后按同一接口实现提供方即可；轮换时按第 4 节的权限要求替换密钥文件并重启相关服务（`django_secret_key` 轮换会使现有会话失效，属预期）。

## 10. 网络边界与证书

- 只发布 `web` 的 `${WEB_PORT}`（默认 443）。`api`／`db`／`worker` 不发布端口；`app` 网络 `internal: true`，只有 `worker` 额外接入 `egress` 访问阿里云、SMTP 与日志平台。
- 证书文件必须是 `0444`：web 容器以 uid 101 运行，`0600`／`0400` 会让 nginx 以 `cannot load certificate ... Permission denied` 退出并反复重启（健康检查失败，入口不可用）。更换证书：替换 `tls/tls.crt`、`tls/tls.key`（保持 `0444`）后 `docker compose ... restart web`。
- Nginx 已启用 HSTS、CSP、`X-Frame-Options: DENY` 等响应头，并对 `/api` 限速（10 r/s，突发 30），请求日志省略查询串与路径。

## 11. 常见故障

| 现象 | 处置 |
| --- | --- |
| `migrate`／`api` 退出并打印「生产配置不合规：…」 | 按提示修 `/etc/domain-management/env` 或密钥文件权限，再 `up -d` |
| `worker` 不健康 | 看 `docker compose logs worker`；`checkworker` 依赖 45 秒内的心跳，先确认数据库可达 |
| `db-init`／`db-finalize` 失败 | 检查 `SECRETS_DIR` 下三个口令文件可读且 `psql` 变量齐全；一次性任务失败会阻止后续服务 |
| 备份告警 | 看 `/var/log/domain-management-backup.log` 与 `last_backup.json` 的 `error`；确认 `db` 容器在运行 |
| 审计积压告警 | `ops/status` 看 `audit.pending`／`failed`；修网络或凭据后用 `retry_auditforward` 重排 |
| 通知失败告警 | 到「通知规则」页查看失败任务并重试；确认 SMTP 凭据与 `ENABLE_NOTIFICATIONS` |
| 登录失败／会话异常 | 确认 `DJANGO_ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS` 与实际访问地址一致 |

## 12. 尚需公司接入的事项

- 公司私有仓库与内部依赖／镜像源（当前用公共源构建，`release_build.sh` 已留参数）。
- 公司认可的可信证书与正式内网域名。
- 公司邮件账号或授权码（SMTP 凭据）。
- 独立管理的集中日志平台（WORM／追加写与留存策略）与日志管理凭据隔离。
- 公司 KMS／Vault 密钥设施（含备份加密用公钥）。
- 等保定级、正式测评与独立人工代码审计；本文与阶段报告中的自检结论不能替代上述结论。
