# 出纳请款明细内网网页系统

这是一个局域网多人使用的请款明细归档工具。后端使用 FastAPI + SQLite，前端使用 React + TypeScript + Vite，支持周报 Excel 导入、钉钉导出表字段映射导入、内置 Excel 式直接录入、多笔分次付款与凭证、从上周批次生成本周草稿、批次归档、审计日志、附件留档和按多 Sheet 模板导出 Excel。

## 线上访问

- 生产地址：<https://payment.yueweiportal.com/>
- HTTP 会自动跳转到 HTTPS，应用由 Nginx 反向代理到本机 `8011` 端口。
- Nginx 站点配置模板见 [`deploy/payment.yueweiportal.com.nginx.conf`](deploy/payment.yueweiportal.com.nginx.conf)。证书使用 Certbot 自动续期，续期完成后需重新加载 Nginx。

## 默认账号

- 账号：`admin`
- 密码：`admin123`

`local` 和 `hybrid` 模式可使用上述密码登录。生产使用前请设置环境变量 `PAYMENT_APP_ADMIN_PASSWORD` 后重新初始化数据库，或登录后在“管理”里新建管理员并停用默认账号。

## 登录方式

进程环境变量 `PAYMENT_AUTH_MODE` 控制登录方式。`local`（默认）使用密码，`hybrid` 提供钉钉和密码登录，`eims` 仅提供 EIMS 登录。各模式都沿用本系统的角色、Sheet 权限和墨西哥审批权限。

### 钉钉登录

1. 打开[钉钉开发者后台](https://open-dev.dingtalk.com/)，选择出纳系统当前使用的企业内部应用。在「开发配置 → 安全设置」的「重定向 URL（回调域名）」中添加 `https://payment.yueweiportal.com/api/auth/dingtalk/callback`。如果后台只接受域名，填写 `payment.yueweiportal.com`。保留应用已有的回调地址。
2. 在「开发配置 → 权限管理」确认应用有「通讯录个人信息读权限」（`Contact.User.Read`）和「成员信息读权限」，通讯录授权范围覆盖要登录的员工。按后台提示完成审批或发布。[获取用户通讯录个人信息](https://open.dingtalk.com/document/isvapp/dingtalk-retrieve-user-information) · [根据 unionid 获取用户 userid](https://open.dingtalk.com/document/orgapp/query-a-user-by-the-union-id)
3. 服务端沿用钉钉审批附件的 `DINGTALK_APPKEY` 和 `DINGTALK_APPSECRET`。在 systemd 读取的 `/etc/cashier-payment-archive/sso.env` 中设置 `PAYMENT_AUTH_MODE=hybrid` 和 `PAYMENT_PUBLIC_BASE_URL=https://payment.yueweiportal.com`。发布时应用本仓库的 Nginx 回调日志配置，并重启服务。曾经用 EIMS 登录的用户需要重新登录。
4. 管理员用已有账号密码进入「管理 → 用户」，在对应员工的现有账号上填写钉钉企业通讯录的员工 UserID。员工点击「使用钉钉登录」并授权后进入自己的账号。首次联调可先绑定一名员工，核对其可看到的 Sheet。[钉钉网页登录说明](https://open.dingtalk.com/document/orgapp/tutorial-obtaining-user-personal-information)

### EIMS 单点登录

EIMS 的 `app_user_id` 必须填写本系统管理页展示的“绑定 ID”，即 `users.id` 的十进制字符串。系统不会按姓名或邮箱查找账号，也不会在首次 SSO 登录时自动创建账号。EIMS 绑定缺失、本地账号不存在或停用时都会拒绝登录。

服务端需要配置 `PAYMENT_PUBLIC_BASE_URL`、`EIMS_ISSUER`、`EIMS_CLIENT_ID` 和 `EIMS_CLIENT_SECRET`；只申请 `openid profile`。授权使用服务端保存的 `state`、PKCE S256 和一次性授权码，Token 仅用于读取 UserInfo，不保存 Access Token 或 Refresh Token。完整接入资料、发布和回滚步骤见 [`deploy/eims-sso-release.md`](deploy/eims-sso-release.md)。

## 本机启动

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
npm install
npm run build
.venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

打开 `http://127.0.0.1:8000`。同一局域网内其他电脑访问本机 IP 的 `8000` 端口。

## 开发启动

```bash
.venv/bin/uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
npm run dev
```

开发前端地址是 `http://127.0.0.1:5173`，API 会代理到 `8000`。

## 数据与文件

- SQLite 数据库默认在 `data/app.db`。
- 上传文件默认保存在 `data/uploads/`。
- 可用环境变量修改：
  - `PAYMENT_APP_DATA_DIR`
  - `PAYMENT_APP_DB`
  - `PAYMENT_ATTACHMENT_STORAGE_DIR`（附件独立存储根目录；线上使用 `/data/cashier-payment/storage`）
  - `PAYMENT_APP_ADMIN_PASSWORD`

`PAYMENT_APP_DATA_DIR` 继续保存 SQLite 和应用元数据；普通附件、付款凭证及钉钉附件通过
`PAYMENT_ATTACHMENT_STORAGE_DIR` 写入内容寻址目录。未配置时默认使用
`data/storage/`，历史 `data/uploads/` 文件仍可兼容读取。

## 钉钉支出中间表

- 将 `.env.example` 复制为 `.env`，填写 PostgreSQL 的 `DB_HOST`、`DB_PORT`、`DB_NAME`、`DB_USER` 和 `DB_PASSWORD`；建议使用只读数据库账号。`DINGTALK_USER_DB_NAME` 指定 `ding_user_snapshot` 所在数据库，默认为 `dingtalk_oa`。
- 也可通过 `PAYMENT_SOURCE_ENV_FILE` 指定独立配置文件。真实 `.env` 和 `env` 文件已被 Git 忽略，不要将密码提交到仓库。
- “数据导入与同步”中的“钉钉流程同步”会先按日期、来源、钉钉单号和申请人预览，再把勾选项导入当前草稿批次。
- 「钉钉自动导入」每天北京时间 08:15 开始检查四类来源的上游同步记录。来源尚在更新时每 20 分钟再检查一次。11:55 只导入已就绪的来源，未就绪的来源显示在运行结果中，下一次同步会回查漏单。每天最多写入一次。
- 财务可在工作台指定当前周草稿，系统会跟随已生效的唯一结转批次。自动导入沿用钉钉单号全局去重和公司归组。需要确认收款信息、归属或关联审批的单据留在「待处理异常」，可打开现有查单窗口补拉。
- 「最近一批新增」按本批次最后一次有新增的自动导入日筛选。「待财务核对」保留未确认的新单，跨周结转沿用该状态。财务可在请款详情标为已核对，再通过付款记录登记实际付款。
- 安装 [定时器](deploy/cashier-dingtalk-import.timer) 和 [服务](deploy/cashier-dingtalk-import.service) 时，将 [配置模板](deploy/dingtalk-import.env.example) 安装到 `/etc/cashier-payment-archive/dingtalk-import.env`。模板列出运营、采购和 OA 上游完成标记所需的模板和组织。上线前可用 `python -m backend.app.scheduled_dingtalk_import --dry-run` 使用对应配置预览当次结果。
- 申请人姓名优先从 `dingtalk_oa.public.ding_user_snapshot` 按用户 ID 获取，未命中时从审批标题解析；新导入记录按申请部门分 Sheet。
- “钉钉状态同步”会刷新申请人、部门、审批状态和流程评论。打开草稿批次时，五分钟内只后台同步一次。普通筛选和切换 Sheet 读取本地数据。
- “预计支付账户”优先采用钉钉的“预计支付账户 / Cuenta de pago prevista”；未填写时按“服务主体 / Sujeto de servicio”生成公司账户默认值。当前默认映射为悦为智能、凌翔、星铭、拉丁购和 YW MOLDES 五个公司账户，无法识别的主体保持为空并提示人工填写。
- 预计支付账户的来源由系统内部记录。网页或 Excel 的人工填写结果不会被后续钉钉同步覆盖；人工清空后，下一次同步可以重新采用钉钉明确值或服务主体默认值。
- 自动导入从本批开始日和上期截止次日中较晚的一天起查询，按申请日期筛选。待处理清单只列本期仍需处理的来源，预计支付账户可后补。
- `DINGTALK_AUTO_PAYMENT_MODE=apply` 时，已绑定审批中的明确实付评论会登记为付款明细，关联原评论并更新余额。审批同意、分期计划或有矛盾的评论保留原付款状态。`preview` 用于预览。
- 来源固定只读取中国区的 `COMPLETED` 和 `RUNNING` 记录，排除已终止或明确拒绝项；钉钉单号在所有批次全局去重。

## ERP 运营支出 OA 接口

- 接口只有配置 `PAYMENT_ERP_EXPORT_TOKEN` 和非通配的 `PAYMENT_ERP_EXPORT_ALLOWED_SHEETS` 后开放；读接口不初始化或修改业务库，接管默认关闭。
- `PAYMENT_ERP_OPERATING_OA_SCOPE` 是一个对象或对象数组，每项必须明确 `corp_id`、`process_code` 或 `process_codes`、`execution_region="中国"`、`year=2026`。可选 `source_sheet` 只能使用已授权、精确法人桥接的组织标签，不能凭审批模板猜测公司。
- GET `/api/integrations/erp/operating-expenses/workflow` 支持精确 `corp_id` + `process_instance_id`；POST 同一地址接受 `{"identities":[{"corp_id":"...","process_instance_id":"...","source_id":"..."}]}`，最多 500 项。响应为 schema 2，`source_id` 为规范 OA 哈希，旧编号只能作为已核实的同身份别名；旧的只传编号 GET 保持 schema 1。
- 批量旧编号别名使用一个只读快照，候选历史副本总数上限 500；超限时应缩小批次，不截断历史来判定资格。节点名称和真实全部待办人、已结束任务结果分别保留，不以“财务”名称判断是否出纳执行。
- 列表展示投影增加 `source_organization`、`account_nature`、`needed_payment_date`、`project`、`general_manager_approval`、`remark`，读取最新有效出纳副本的明确字段，并返回 `projection_sources` / `projection_conflicts`。缺失为 `null`，无效值列入冲突，不根据银行名称或发票值猜公私户。`general_manager_approval` 只是来源展示标记，不参与付款授权。
- 兼容旧接管调用：此来源 API 的 `source_company` 仍指法律公司，`source_organization` 单独指归属组织；ERP 适配后列表的 `source_company` 才指“应付款公司”。法律公司映射、原始审批证据及接管核对口径不变。组织与原单展示字段冲突时须核对，不能自动覆盖人工确认。
- `resolve-applicant-companies` 的每个人可附带 `corp_id`，返回 schema 2 并回显该企业。只有进程环境中显式配置 `PAYMENT_ERP_OPERATING_EMPLOYEE_MAPPING_CORP_ID`，且与该企业精确相同，现有全局员工映射才能作为公司依据；严格调用只匹配员工 ID，不回退姓名。无企业的 schema 1 兼容调用不得用于 OA 多企业公司授权。
- 付款资格使用规范任务、操作和来源状态证据：拒绝、撤回、矛盾、缺失任务证据或未知任务状态一律拦截。完整通过的审批也不能绕过任务证据检查。
- RUNNING 提前登记还必须有经过独立核实的 `PAYMENT_ERP_OPERATING_PAYMENT_POLICY`（对象或数组），每项精确绑定 `corp_id`、`process_code`、来源 `template_version`、`policy_version`、`required_approval_activity_ids` 和 `cashier_activity_ids`；所有必要审批人的规范任务必须通过，最新有可靠时间的操作也必须同意，且仅有已知出纳节点待办。不能根据节点名、历史模板目录或调用者输入生成授权规则；未取得必经路线与版本证据时不配置生产 RUNNING 策略。
- OA 接管必须用精确身份重新读取财务事实。旧出纳根的金额、币种、法人、原申请人和类型与新鲜 OA 不一致时拒绝冻结；已有人工显示姓名不被覆盖。没有出纳历史时，须由财务明确确认零历史并提供操作人，不能把未知历史自动写成零或伪造请款行。
- 接管 claim 除预览 `expected_version` 外，schema 2 还须回传 `expected_eligibility_fingerprint`。启用新接管需要 `PAYMENT_ERP_TAKEOVER_ENABLED=true`；关闭开关不解除已存在的 ERP 所有权。OA 精确身份与非空审批号均用于阻止网站晚导入、复制和付款，空审批号不锁定无关手工记录。
- 新鲜 OA 评论若含付款候选或待核对付款证据，两种 schema 2 接管路径均须先复核。缓存付款历史、相同金额或相同评论不能自动证明新鲜事件已登记；当前没有猜测性的事件对账放行。

## 内置 Excel 式录入

- 在“工作台”中可以直接点击单元格录入。
- 支持 `Tab`、`Enter`、方向键移动单元格。
- 支持从 Excel 复制多行多列后粘贴到表格里；超出末尾会自动生成新行。
- 主表只读展示“应付金额、累计已付、待付款”和付款状态；点击“付款 N 笔”后在请款抽屉维护每笔付款。
- 每笔付款记录金额、日期、付款人、付款账户、银行流水号、备注及图片/PDF 凭证；累计已付、待付款、状态、最近付款日期和付款人由系统自动汇总。
- 财务、总经理和管理员可维护付款；业务人员只读。归档后只有总经理或管理员可凭更正原因调整，结转继承的付款明细只读。
- 修改过的单元格会高亮，点击“保存更改”后统一提交。
- “预计支付账户”默认显示在“账户性质”之后，可在列设置中隐藏；请款抽屉、手机卡片及工作台 Excel 导入导出均保留该字段。
- 切换批次或刷新页面前，如果有未保存更改，浏览器会提示确认。
- 归档批次默认只读；管理员更正归档数据时必须填写原因。

## 周迭代

- 工作台的“归档并新建申请单”弹窗可单独确认归档当前批次，并选择本周的创建方式。
- 选择“从上周生成本周”后，选取来源批次，再复制未完成项或全部可结转记录。系统会带入所复制记录的付款历史和凭证，并记录付款来源。继承的明细只读，新批次使用结转时的付款记录。
- 选择“新建空白申请单”后，从空白草稿开始录入或导入。

## 每日应付历史

- 顶部“每日应付”页面跨全部批次按业务请款统计，并通过稳定逻辑标识去除周结转副本，避免重复计算。
- 页面按 Asia/Shanghai 当天结束时展示当天新增到期、当天支付、日终待付和逾期待付；没有需求付款日期的请款不纳入。
- 历史从功能首次初始化当天开始记录，不推算更早日期；起始日期保存在 `app_settings.daily_payables_history_start_date`。
- `payable_history_versions` 是只追加的业务历史表。请款、付款、币种和钉钉流程状态变更会在原业务事务中同步追加版本，不应手工修改或删除。
- CNY、USD、MXN 原币金额分开显示，折合人民币仅作补充；业务人员的汇总和明细继续受 Sheet 权限限制。
- 查询每日应付只读取本地 SQLite 历史，不触发钉钉、附件或外部 PostgreSQL 查询。
- “导出数据”可按区间生成包含“每日汇总”和“逐日明细”的 Excel；默认最近 30 天，单次区间必须短于六个自然月。
- 导出默认最多 25 万条明细、200MB 文件和 2 个并发任务；可分别通过 `PAYMENT_DAILY_EXPORT_MAX_ROWS`、`PAYMENT_DAILY_EXPORT_MAX_BYTES` 和 `PAYMENT_DAILY_EXPORT_MAX_CONCURRENT` 调整。
- 中国工作台、每日应付和默认导出固定只包含已确认执行地区为中国的请款；执行地区优先于 Sheet 映射。
- 墨西哥审批状态先于附件显示，支持全部当前待办人和单行附件优先加载。
- 线上迁移或备份 SQLite 时应先停服务，或使用 SQLite Backup API 生成一致性副本；启用 WAL 后不要在服务运行时只复制 `app.db`。

## 墨西哥审批跟进与权限

- 墨西哥审批与中国工作台、每日应付的 Sheet 权限相互独立；用户范围分为“全部审批”“仅本人参与”和“不可访问”。
- “仅本人参与”按绑定的钉钉姓名精确匹配申请人、当前审批人、历史操作人和抄送人，列表、统计、详情及附件使用同一权限边界。
- 页面可在“审批列表”和“审批人统计”之间切换；点击审批人会返回列表并自动筛选其待办，黄色/红色预警可继续与人名组合过滤。
- 待审批与历史流程各自加载。历史流程显示已完成、已拒绝或已终止的状态。列表、详情和催办提醒里的原审批入口可以唤起钉钉并定位到该审批；钉钉按当前账号的权限显示原单。
- 同步按钉钉企业和审批实例核对删除事件。确认删除的单据归入历史流程，显示“钉钉已删除”，并保留在出纳系统已归档的详情、时间线与附件。
- 管理员在用户管理中维护墨西哥权限及钉钉审批姓名；批量开通确认账号使用 `python -m backend.app.provision_mexico_users --actor-username admin`。
- 生产发布、验收和回滚步骤见 [`deploy/mexico-approver-access-release.md`](deploy/mexico-approver-access-release.md)。

预计支付账户字段的生产迁移、同步验收和回滚步骤见 [`deploy/expected-payment-account-release.md`](deploy/expected-payment-account-release.md)。

## Excel 付款明细

- 导出文件固定包含“付款明细”Sheet，列出请款标识、钉钉单号、来源 Sheet、付款日期、本次金额、付款人、付款账户、流水号、备注、来源标记和凭证信息。
- 导入优先按当前批次内的请款标识匹配，缺失时使用“钉钉单号 + 来源 Sheet”；重复明细跳过，无法匹配或超额的行会出现在导入结果错误列表。
- 有“付款明细”Sheet 时以明细合计为准；没有该 Sheet 时，兼容把主表累计已付金额转换为一笔 Excel 汇总付款。
- Sheet 内嵌图片会绑定到对应付款；PDF 凭证通过网页上传，单个凭证上限 12MB。

## 已验证

- 使用 `/Users/smk/Downloads/20260626~20260707请款明细.xlsx` 做导入回归。
- 主汇总 Sheet 导入 86 条业务记录。
- 总导入 161 条业务记录；页脚银行账号、合计行等非请款行会被过滤。
- 导出接口会生成可被 Excel 打开的 `.xlsx`，并按来源 Sheet 分组保留中文表头和合计公式。
- 已验证三笔分次付款汇总、超额拦截、权限与归档更正、历史迁移、跨周只读结转、草稿快照、付款凭证、Excel 明细导入导出与撤回，以及前端生产构建。
