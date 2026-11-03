# 阿里云只读接入与联调

更新：2026-11-03。已实现官方 SDK 适配、完整分页校验、后台任务、项目范围和页面；公司测试账号 `corp-test` 自 2026-10-15 起在开发预览持续只读同步（63 个域名，每 6 小时一次），生产环境接入待公司条件具备。多云接入后本文件只覆盖阿里云，腾讯云见 [腾讯云只读接入](TENCENT_CONNECT.md)。

## 接口依据

本阶段只调用域名注册服务 `QueryDomainList`，API 版本 `2018-01-29`，中国站端点固定为 `domain.aliyuncs.com`，使用官方 Python SDK `alibabacloud-domain20180129==5.1.1`。不接受浏览器传入端点、凭据或任意 API 名称，不查询或修改 DNS，也不执行续费或设置自动续费。

- [阿里云 QueryDomainList 官方说明](https://help.aliyun.com/zh/dws/developer-reference/api-domain-2018-01-29-querydomainlist)：分页参数、响应字段及 RAM 授权信息。
- [阿里云官方 Python SDK 源码](https://github.com/aliyun/alibabacloud-python-sdk/tree/master/domain-20180129)：请求固定为 HTTPS / QueryDomainList，使用 SDK 签名。
- [PyPI 官方 SDK 发行记录](https://pypi.org/project/alibabacloud-domain20180129/5.1.1/)：本次使用版本；完整传递依赖及哈希在锁文件中。

官方权限表列出的操作为 **`domain:QueryCommonInfo`**、访问级别 `get`、资源范围 `*`。它和接口名称不是一一同名关系。管理员可创建专用 RAM 测试身份，并配置下列策略；还应核对该身份的其他策略和角色继承，确保整体没有额外写权限。

```json
{
  "Version": "1",
  "Statement": [
    {"Effect": "Allow", "Action": ["domain:QueryCommonInfo"], "Resource": ["*"]}
  ]
}
```

该接口按账号列举域名，此操作的资源级授权能力受云端接口限制。本系统再以项目授权控制业务人员可见范围。联调时核对实际账号归属及返回范围，不能仅凭策略文件声称已通过云侧权限验证。不要使用主账号凭据。

## 配置一个测试连接

在服务器项目目录执行；云凭据只在受控终端输入，不作为命令参数、Git 文件、聊天或工单内容传递。

```sh
python3 scripts/init_dev.py
python3 scripts/configure_cloud_credentials.py corp-test
docker compose exec -T api python manage.py register_cloud corp-test --name 公司测试账号 --project 阿里云待认领
```

配置脚本对 AccessKey ID、Secret 和可选 STS SecurityToken 均不回显。它创建 `.secrets/cloud_accounts/corp-test.json`；外层 `.secrets` 权限为 `0700`，挂载目录 `0755`、文件 `0444`，以便容器中非 root worker 读取。API、web 和 migrate 不挂载这个目录。Compose 本地文件挂载本身不提供加密密钥托管。

已有文件不会被默认覆盖；轮换时显式运行 `python3 scripts/configure_cloud_credentials.py corp-test --replace`。worker 每次任务重新读文件。临时 STS 过期后由运维更换，当前未实现自动 AssumeRole、ECS 实例角色或 KMS 集成。

连接默认停用。核对测试身份和网络后，在仓库外 `.env` 设置 `ENABLE_CLOUD_SYNC=true`，再执行：

```sh
docker compose up -d --wait
docker compose exec -T api python manage.py set_cloud_state corp-test --enable
```

以 `domain-admin` 登录，在“云账号与同步”查看连接及首次任务。也可以点击“立即同步”；任务由 worker 执行，按钮返回排队状态不代表云端已经成功。点击“刷新状态”查看结果，进入“云端台账”核对资产。普通项目负责人看不到云账号全局状态或其他项目资产。

新资产归入指定的默认项目，已有资产的负责人、用途、项目不会被同步覆盖。安全管理员通过现有项目授权页面授予业务人员该项目访问权。精细资产认领及归属调整是下一阶段功能。

增加账号时使用不同连接名重复上述步骤。当前支持中国站域名注册账号；国际站端点需另行验证后接入。

## 同步规则与验收

| 场景 | 当前行为 |
| --- | --- |
| 正常同步 | 默认每 6 小时；每页请求 50 条，最多接收 10000 条；完整读取并校验后原子更新 |
| 限流／网络故障 | 单页最多 3 次尝试，间隔 1、2 秒；连接超时 5 秒、读取超时 10 秒；单次采集预算 240 秒 |
| 失败 | 保留上次成功资产及成功时间，任务记为失败，15 分钟后重新安排；只记录允许的错误类别，不复制 SDK 原始错误 |
| 重复提交／多 worker | 数据库约束每账号仅一个排队或执行任务，事务及行锁防重复领取；手工新任务至少间隔 60 秒 |
| 进程中断 | 5 分钟租约到期后记录中断并重领；旧任务提交时检查租约和状态，不能覆盖新任务 |
| 中途分页重复、总数变化或截断 | 本批失败，不更新资产；若分页期间同时有云端变更，同数量替换仍可能无法检测，正式联调需人工对账 |
| 域名不再返回 | 完整成功批次中未出现的资产仅标记“本次未见／待核查”，保留记录；重新出现时清除标记 |
| 数据未知／过期 | 不支持或缺失的字段保持未知；最后观察超过 24 小时显示过期提示，不伪造正常状态 |

到期和注册日期优先且仅从官方 `ExpirationDateLong`、`RegistrationDateLong` 毫秒时间戳转换为北京时间日期。字符串日期未声明时区时不擅自补出时间；缺失时间戳保持未知。`AutoRenewEnabled` 缺失保持 `null`；开启自动续费不等于续费成功。云请求 ID 随每次任务保存，最多展示最近 20 次任务。

真实联调至少核验：云控制台与系统域名总数／样本日期／自动续费状态一致；超过一页的数据无遗漏；RAM 权限不足、凭据过期、限流及网络中断能准确显示失败并保留旧数据；限定项目账号无法查询其他项目；修改授权后旧会话失效。授权应以公司实际 RAM 策略和执行结果为准。

## 停用和运行边界

```sh
docker compose exec -T api python manage.py set_cloud_state corp-test --disable
```

停用会阻止新的领取及尚未提交任务的资产写入；已经发出的只读请求可能完成。需要停止所有出站请求时先 `docker compose stop worker`，将 `.env` 的 `ENABLE_CLOUD_SYNC=false`，再重建 worker；不删除业务数据。停用不会自动删除凭据，应按公司规则另行吊销及清理。

此版本仍限制为开发／测试环境。真实测试身份只能在获准范围内接入；生产前仍需公司可信 TLS、身份联调、密钥设施、数据库身份隔离、独立审计留存、备份恢复及独立代码审计。当前测试结果不能替代等保测评。
