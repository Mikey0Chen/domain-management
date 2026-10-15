# Design

## Source of truth
- Status: Active — 第五阶段：到期扫描、待办确认与邮件通知；真实 SMTP 联调待配置。
- Last refreshed: 2026-10-13
- Primary product surfaces: 密码登录、模拟台账、云端台账、我的待办、业务编辑、批量导出、续费工作台、通知规则、同步状态、账号授权和审计。
- Evidence reviewed: `docs/PRD.md`、`docs/DEVELOPMENT_PLAN.md`、现有 Vue/CSS；复核登录与续费移动截图 `artifacts/login-mobile.png`、`artifacts/phase4-renewal-390.png`。暂无公司品牌素材。

## Brand
- Personality: 清晰、克制、适合日常运维。
- Trust signals: 显示数据来源、更新时间及未知状态；模拟数据始终明确标识。
- Avoid: 装饰性图表、伪造实时数据、不可点击的操作按钮、将模拟同步标为真实完成。

## Product goals
- Goals: 快速找到域名、看清归属和到期风险。
- Non-goals: 不实现云端写操作或真正通知；公司 SSO 与生产合规仍待后续集成。
- Success signals: 页面从 API 获取数据库数据；检索、筛选、详情、空态与失败重试可用。

## Personas and jobs
- Primary personas: 域名管理员、业务负责人、审计人员。
- User jobs: 看待办、查域名用途、找负责人、核对到期时间。
- Key contexts of use: 内网桌面浏览器，兼顾手机临时查看。

## Information architecture
- Primary navigation: 按角色显示资产总览／台账、账号与授权或审计；未实现模块不做假入口。
- Cloud navigation: 资产角色可在模拟台账与云端台账切换；全项目域名管理员及系统管理员可查看云账号同步状态并触发只读同步。连接注册与凭据交付通过受控运维配置，页面不接收或回显云密钥。
- Core routes/screens: 首期单页面，锚点导航及详情对话框。
- Business workflows: 云端详情内维护归属、用途、重要程度和标签；独立“续费工作台”展示申请、审批、执行登记、证据和历史。申请人不能自审，审批人单独授权。默认一级审批，具体公司人员规则待联调。
- Content hierarchy: 演示环境说明 → 总览指标 → 检索与风险筛选 → 资产列表 → 详情。

## Design principles
- 先显示需要处理的信息，指标与列表使用同一数据源和口径。
- 未知不显示为正常，空结果不显示为系统故障。
- Tradeoffs: 初期以表格可读性和简单交互为主，不引入额外图表或 UI 组件体系。

## Visual language
- Color: 米白背景、深蓝文字、墨绿主色；风险用文字配合琥珀／红色。
- Typography: 系统中文无衬线字体，域名使用等宽字体；不加载远程字体。
- Spacing/layout rhythm: 4px 基础间距，主要区块间隔 24px，最大内容宽度 1480px。
- Shape/radius/elevation: 8～12px 圆角、浅边框，少量阴影。
- Motion: 短过渡，不使用循环装饰动画。
- Imagery/iconography: CSS 与文本符号，无外部位图需求。

## Components
- Existing components to reuse: Workspace、原生表格、筛选工具栏、详情 dialog、分页和 CSS 变量。
- New/changed components: 总览卡、风险筛选、搜索框、数据表、状态标签、详情对话框、待办工作台、通知规则页。
- Variants and states: 选中、聚焦、加载、空、失败、未知、正常与临期。
- Token/component ownership: `frontend/src/style.css` 保存颜色、间距等 CSS 变量。

## Accessibility
- Target standard: 以 WCAG 2.2 AA 为实现目标，后续检查验证，不声称已认证。
- Keyboard/focus behavior: 使用原生按钮、表单、表格和 dialog；对话框支持 Escape、焦点约束及返回触发按钮。
- Contrast/readability: 正文对比度目标至少 4.5:1；状态始终包含文字。
- Screen-reader semantics: 主导航有名称、输入有 label、表格有 caption、异步状态使用 aria-live。
- Reduced motion and sensory considerations: 响应 prefers-reduced-motion，避免闪烁。

## Responsive behavior
- Supported breakpoints/devices: 桌面 ≥1024px、平板 ≥640px、手机 ≥360px。
- Layout adaptations: 侧栏在窄屏变成顶部导航，卡片折为两列／一列；表格保留可横向滚动区域。
- Mobile navigation: 品牌与导航分两行，导航项保持完整词组并按需换行，增加云端入口后不挤压品牌文字。
- Touch/hover differences: 主要交互目标至少 44px；信息不依赖 hover。

## Interaction states
- Loading: 明确加载提示，避免旧响应覆盖新搜索。
- Empty: 展示无匹配项与清除筛选操作。
- Error: 说明获取失败并提供重试，不能回退到硬编码假数据。
- Success: 使用后端数据，演示标记不随成功请求消失。
- Cloud states: 未配置账号显示准备接入说明；无同步数据、排队、同步中、成功、失败及超过 24 小时未刷新明确区分。同步失败仍可查看上次快照。日期／自动续费未知显示“未知”，本次未见显示“待核查”，不推断已删除。
- Editing: 编辑明确区分内部业务字段与云侧只读字段；并发冲突要求刷新后重试。批量提交先显示数量与变更摘要，逐项报告失败；切换筛选清除勾选。CSV 导出当前授权筛选范围，不生成公开下载链接。
- Reminders: 待处理、已知悉、已升级、已过期、申请处理中采用文字状态；确认知悉需填写说明并带版本检查；补发与升级在历史中单独记录。通知发送成功不代表已处理；失败发送显示原因并可重试；渠道未配置或开关关闭时任务显示为已抑制。
- Renewal: 待审批、已退回、待执行、待核验、已核验、待到期观察和已撤销采用文字状态。执行登记必须填写控制台操作说明，只有登记后的完整同步观察到到期日延长才能核验。放弃且自动续费开启显示冲突；核验不等于财务扣款核对。历史意见保留，按钮按角色及当前状态显示。
- Authentication: 按用户 2026-10-10 指示，用户名和密码 → 授权工作空间；仅首次登录要求更换初始密码。移除验证器与动态码入口，现有密码保留；密码不保存到 localStorage。
- Access changes: 停用与授权调整明确告知会话失效；禁止在 UI 提供修改自身权限或其他安全管理员的入口，服务端同时拒绝。
- Disabled: 没有实现的业务动作不展示为可操作。
- Offline/slow network: 请求可取消并超时，失败后保留可恢复入口。

## Content voice
- Tone: 简明中文，以任务为中心。
- Terminology: 域名到期、自动续费、负责人、演示数据。
- Microcopy rules: 不把“自动续费开启”描述为“续费成功”；不声称已有云连接。

## Implementation constraints
- Framework/styling system: Vue 3、TypeScript、Vite、原生 CSS。
- Design-token constraints: 复用 CSS 变量，不增加第二套样式系统。
- Performance constraints: 本地静态资源、服务端有界搜索与分页。
- Compatibility constraints: 现代 Chromium、Firefox、Safari；基础功能不依赖远程 CDN。
- Test/screenshot expectations: 验证实际浏览器的数据加载、搜索、空态、错误重试和键盘详情操作；记录桌面与手机截图。

## Open questions
- [ ] 公司品牌色／Logo / 产品负责人 / 不阻塞当前功能验证。
- [ ] 公司身份规范与密码恢复 / 公司安全负责人 / 正式上线前评审。
