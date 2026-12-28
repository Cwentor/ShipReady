# V6 固定业主任务：本地可信注册边界

本增量仅提供独立于 V4 keyed 仓库的 **default-off 授权控制器**；不提供通用远程命令执行、自动运行导入工程、桌面 EXE 启动、供应凭据或接收外部验收报告的能力。未配置任何本地可信适配器时显示 BLOCKED。已经完成的 AutoTest 外部 B/C/R2 测具结果不能作为新正式执行回执。

## 启动时由本地可信代码安装

`OwnerTaskRegistry` 接收六个明确的本地适配器（非 HTTP 请求字段）：

- `approval_reader(ref) -> SealedOwnerDocument|None`：独立、事先保存的批准文件；
- `qualification_reader(ref) -> SealedOwnerDocument|None`：独立隔离资格及逐项核验事实；
- `scope_reader(binding) -> dict|None`：实时从可信仓库重验已批准用例、规则、计划、实际构建、目标/角色/环境/测试库身份和隔离仍有效；
- `lease_claim(lease) -> bool`、`lease_verify(lease) -> bool`：本地独占一次性测试库租约。可使用 `OwnerTaskLeaseLedger().claim/verify`，在 **ShipReady 自身** 数据库的独立表持久化不透明测试库身份、运行编号、租约摘要，不打开被测 SQLite、不持有账号、无公开清除/重用接口。该账本在服务端创建之时固定自己数据目录，正式与演示实例必须各自隔离且演示不装 LIVE 适配器。
- `async driver(OwnerTaskDispatch) -> {"evidence_id":str,"evidence_digest":sha256}`：实际目标动作仅由本地冻结任务驱动器实现；该驱动器事先拥有经过授权的目标、合成角色和独立测试库映射。在每次真实动作前必须调用 `dispatch.recheck()`；目标自报、持久化回读与浏览器证据仍由独立模块重新验证。

`scope_reader` 必须独立计算并返回与 `binding.expected_current_identity()` 相同形状的当前身份，而不是回显预期。返回值字段为：

```
scope: {project_id, revision, case_id, case_version, plan_digest, rule_digest, target_build}
target_ref, role_ref, environment_ref, database_ref, runner_digest, task_kind
qualification_digest, mode, case_approved: true, isolation_active: true
```

任何一项改变/撤销/未知即拒绝目标动作。实际构建不能只用静态源码 manifest 代替；隔离、环境、真实执行器资格来自独立实际检查。没有合格 LIVE adapter 不构造 OBSERVED_PASS 证明。

## 固定批准与隔离文档（本地可信注册表）

`register(approval_ref, approval_digest)` 仅允许在应用启动的可信本地安装流程调用，不应建立 HTTP 注册接口。重复登记同一批准返回同一记录，不能借此获得新租约。不透明 IDs 使用前缀加32小写十六进制：`approval_`, `qual_`, `project_`, `rev_`, `case_`, `role_`, `target_`, `env_`, `db_`。真实 `target_build`、`plan_digest`、`rule_digest`、`runner_digest` 以及证据摘要均为 SHA256。拒绝含近似路径的 ID。

批准 sealed kind `v6_owner_task_approval`，JSON 精确字段：

- schema `shipready.v6-owner-task-approval/v1`；
- approval_ref、scope、target_ref、role_ref、environment_ref、database_ref、runner_digest、task_kind；
- qualification_ref、mode（SYNTHETIC 或 LIVE）、not_before、expires_at（UTC、批准期限≤2h）。

资格 sealed kind `v6_owner_task_qualification`，schema `shipready.v6-owner-task-qualification/v1`。精确字段为 qualification_ref、approval_ref、approval_digest、原 scope 与上述全部绑定字段、mode、captured_at、expires_at（资格期限≤20min 且不得超过批准有效期）、checks。checks 逐项指向独立 sealed kind `v6_owner_task_isolation_check` 的证据 ID 和 SHA256；禁止重复引用同一检查文件。资格与检查全部在每次动作前后重新读取、核对实际 bytes/hash、scope 和有效期。

检查文档精确字段：schema `shipready.v6-owner-task-isolation-check/v1`、qualification_ref、approval_digest、target_build、target_ref、role_ref、environment_ref、database_ref、runner_digest、mode、check、result、captured_at。保留 V4 的完整 ISOLATION_CHECKS（真实 build、系统默认禁外联、明确回环可达、外部接收为零、浏览器 sandbox 与原 CSP、无宿主挂载/个人会话、合成账号/数据库、无真实设备），增加 fixed_role_verified 与 fresh_exclusive_test_database。SYNTHETIC 唯一合法结果 CONTRACT_DRILL_ONLY；LIVE 要求独立真实 OBSERVED_PASS。任何资格缺失/过期/摘要不符拒绝。

## 公开请求只是选择已经登记的任务

主控公开 API 只能传精确字段：

```json
{"registration_id":"own6_<opaque>","project_id":"project_<opaque>","revision":"rev_<opaque>",
"case_id":"case_<opaque>","case_version":1,"role_ref":"role_<opaque>","confirm_isolated_target":true}
```

服务端从可信存储创建完整 `server_scope`，生成 `run_id`，并传给 `registry.begin(payload, server_scope=..., run_id=..., cancelled=...)`。**客户端不能传计划/规则/构建摘要来覆盖 server_scope，也不能传路径、命令、密码、角色账号、URL、定位器或报告。** 可调用 `registry.get_status()` / `registry.list_available(project_id,revision)` 读取公开范围和状态，不包含私有目标/环境/数据库/资格引用。

`begin` 原子申请 durable one-use lease，失败或结果不明不重试。会话只提供固定 `dispatch_next()`（无任何 phase/URL/request/locator 参数）；每次调度前后重验范围和资格、有效期、取消和独占租约。并行第二次 dispatch 拒绝；单独 `cancel()`、`close()` 拒绝之后的动作。取消不保证已经发生的目标动作能撤销，因此局部 driver 每个真实动作也必须调用 recheck。驱动器每阶段最多120秒且不可超过资格期；不自动重试。阶段输出仅可为新的本地证据引用，重复引用、任意 PASS、证明标记、原始数据或其他字段均拒绝。

固定任务类型/顺序：

- DETAIL_RACE：CTRL_DISTINCT → CTRL_SAME → A_OLD_SUCCESS → A_OLD_FAILURE → S_OLD_SUCCESS → S_OLD_FAILURE → CURRENT_FAILURE。
- SAME_ID_DELAYED_RESPONSE：S_OLD_SUCCESS。
- ORDINARY_JOURNEY：BEFORE → LOGIN → CREATE → AFTER → DETAIL → REFRESH → REFRESHED → LOGOUT → RELOGIN → RELOGIN_DETAIL → RELOGIN_READBACK → READ_ONLY_LOGIN → READ_ONLY_VIEW → DENIED_WRITE（只允许已经独立批准的合成测试目标，逐步验真）。

本注册层返回状态 LIVE_CANDIDATE（资格候选）或 SYNTHETIC、REFERENCE_ONLY，永远不会返回 formal_owner_live=true、independent_execution_verified=true 或 PASS。正式实际验收仍需 04 的独立浏览器及读取验真和 06 独立 QA。任何受控错误响应、自然 WS 干扰与原生问题必须保持可区分。遗留 V4 owner keyed/ordinary reader 不更改、不降级。

当前测试只运行 SYNTHETIC 控制协议与平台账本，故实际 AutoTest/原生 EXE 路径仍 BLOCKED，未运行 Windows/VM 或导出任何个人工程。不能以测试中的 fake authority 或 fixture-receipt 为实际 LIVE 资格。
