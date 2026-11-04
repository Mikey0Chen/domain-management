# 腾讯云只读接入与联调

更新：2026-11-04。腾讯云客户端、字段映射、按厂商的凭据与命令已实现，有单元测试与浏览器用例覆盖，并以假凭据对腾讯云线上端点验证过请求格式与签名（见「联调证据」）。**真实只读密钥联调按需进行**：按用户 2026-11-04 要求暂不需要，功能本身已交付；密钥到位后按本文配置即可，不涉及代码改动。本文件只覆盖腾讯云，阿里云见 [阿里云只读接入](ALIYUN_CONNECT.md)。

## 接口依据

只调用域名注册产品的 `DescribeDomainNameList`，API 版本 `2018-08-08`，端点固定为 `domain.tencentcloudapi.com`，HTTPS POST，签名为 TC3-HMAC-SHA256。签名由标准库实现（`backend/cloudsync/provider.py::tc3_authorization`），算法与官方 Python SDK `tencentcloud.common.sign.Sign.sign_tc3` 及 `abstract_client._get_tc3_signature` 一致，并以逐字转写的 SDK 算法作为单元测试基准；不引入第三方依赖。不接受浏览器传入端点、凭据或任意接口名，不查询或修改 DNSPod 解析，不执行续费或设置自动续费。

- [DescribeDomainNameList 官方说明](https://cloud.tencent.com/document/api/242/48941)：分页参数 `Offset`／`Limit`（上限 100）、响应字段与错误码。
- [签名方法 v3（TC3-HMAC-SHA256）](https://cloud.tencent.com/document/api/213/30654)：规范请求、凭证范围与派生签名密钥。
- [官方 Python SDK 源码](https://github.com/TencentCloud/tencentcloud-sdk-python)：`tencentcloud/domain/v20180808/models.py` 的 `DomainList` 定义了本系统映射的字段。

该接口按账号列举域名，无法按资源收窄；本系统再以项目授权控制业务人员可见范围。为专用子账号配置最小只读策略：

```json
{
  "version": "2.0",
  "statement": [
    {"effect": "allow", "action": ["domain:DescribeDomainNameList"], "resource": "*"}
  ]
}
```

本系统只调用这一个接口，策略不必放开其他读接口。不要使用主账号密钥；核对该子账号没有其他策略或角色带来的写权限。

## 字段映射

| 腾讯云字段 | 本系统字段 | 规则 |
| --- | --- | --- |
| `DomainName` | 域名 | 与阿里云相同的 IDNA 转码与标签校验，非法域名使整页作废 |
| `DomainId` | 实例 id | 字符串，≤128 |
| `ExpirationDate`／`CreationDate` | 到期日／注册日 | `YYYY-MM-DD HH:mm:ss`（北京时间）取日期；空值记为未知 |
| `AutoRenew` | 自动续费 | `1` 为开启；`0`（未设置）与 `2`（设置后关闭）为关闭；缺失为未知 |
| `BuyStatus` | 云侧状态 | 原文保留（`ok`、`AboutToExpire`、`RenewPending`、`TransferPending` 等），≤40 字符 |
| `TotalCount` | 总数 | 各页必须一致；`Offset + 本页条数 < TotalCount` 判断是否还有下一页 |

## 配置一个连接

在服务器项目目录执行；云密钥只在受控终端输入，不作为命令参数、Git 文件、聊天或工单内容传递。

```sh
python3 scripts/configure_cloud_credentials.py tencent-main --provider tencent
docker compose exec -T api python manage.py register_cloud tencent-main --provider tencent --name 公司腾讯云账号 --project 腾讯云待认领
```

配置脚本提示输入 SecretId、SecretKey 与可选的临时凭据 Token，均不回显，写入 `.secrets/cloud_accounts/tencent-main.json`（键为 `secret_id`／`secret_key`／`token`），权限模型与阿里云相同（外层 `0700`、挂载目录 `0755`、文件 `0444`，仅 worker 挂载）。worker 读取时按连接登记的厂商校验键名，阿里云键名的文件不能用于腾讯云连接，反之亦然。

连接默认停用。核对子账号与网络后：

```sh
docker compose exec -T api python manage.py set_cloud_state tencent-main --enable
```

worker 在 15 秒内领取首次同步。「云账号与同步」页的连接行显示厂商标识；资产进入「云端台账」，归入指定默认项目，已有资产的负责人、用途、项目不会被同步覆盖。

## 同步规则与验收

| 场景 | 当前行为 |
| --- | --- |
| 正常同步 | 与阿里云一致：默认每 6 小时；每页 50 条，最多接收 10000 条；全部读取并校验后原子更新 |
| 限流／网络故障 | HTTP 429／5xx、超时与连接失败按临时故障处理，单页最多 3 次尝试、间隔 1、2 秒；`RequestLimitExceeded`／`InternalError` 错误码同样重试 |
| 认证失败 | `AuthFailure.*`／`UnauthorizedOperation*` 记为"云厂商拒绝认证或授权"，不重试 |
| 其他拒绝 | 其余错误码与非 JSON 的 4xx 响应记为"云厂商拒绝请求"，任务失败、15 分钟后重排 |
| 响应异常 | 总数非整数、分页矛盾、字段类型或日期格式不符 → 整次同步作废，保留上次成功数据 |
| 同名域名 | 同一域名在阿里云与腾讯云都出现时两行都显示，台账标"同名待核实"，不自动合并；到期待办按资产各自生成 |

## 联调证据

| 项目 | 结果 |
| --- | --- |
| 单元测试 | `backend/cloudsync/test_tencent.py`：TC3 签名以官方 Python SDK 算法的逐字转写为测试基准；分页、限流重试、错误码映射、字段映射、按厂商凭据校验、厂商选择与同名标记均有用例 |
| 线上端点探针 | 2026-11-04 用一次性假凭据（非任何真实账号）向 `domain.tencentcloudapi.com` 发送真实 HTTPS POST（`DescribeDomainNameList`），服务端返回 `AuthFailure.SecretIdNotFound`。请求结构或 TC3 授权头不符合要求时，服务端返回的是参数／签名类错误；该响应说明线上服务已解析并接受本系统的请求与签名头，只是 SecretId 不存在。探针只读取响应，未调用任何写接口 |
| 真实账号联调 | 未进行，按用户要求暂不需要。密钥到位后按「配置一个连接」执行配置、注册与启用即可，不需要改动代码 |

临时假凭据文件用后即删，不进入仓库、日志或本文件。

## 范围与边界

- 只读：不改 DNS、不续费、不设置自动续费、不产生扣费。
- 只到域名注册与到期信息，不管理 DNSPod 解析记录。
- 真实联调（按需，当前暂缓）：需要时由公司在受控终端配置只读子账号密钥、注册并启用连接，核对首次同步的域名数量、到期日与 `ops/status` 连接状态，记入阶段记录。此项不阻塞功能交付。
