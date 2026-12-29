# V5 本地业务知识文档与普通创建规则

## 用户入口与输出

在已导入且选择固定项目版本后打开「05 业务规则与覆盖」→「项目文档与原文检索」。可批量上传 UTF-8 TXT、Markdown、DOCX 正文（含普通表格单元格）与文本型 PDF。新版本必须显式选择同一文档 ID 和最新基准版本；更新后旧规则及用例列入影响清单，不改变旧用例、运行和审批记录。

搜索只查当前项目和目标版本中各文档的最新版本，关键词采用本地大小写折叠后的 AND 子串检索，不执行搜索字符串。精确定位点击文档名、页/段/行以及原件与段落摘要；旧文档详情仍可查询。DOCX 使用正文段落顺序与表/行/列索引；PDF 页从 1 开始，页内行号为提取文本而不是视觉坐标。文档原件按版本保存在本地 v2 sidecar，原件、提取位置清单和段落 SHA-256 回验。扫描 PDF 无文字页显示 OCR_REQUIRED 或 PARTIAL_OCR_REQUIRED 及页码，不隐式 OCR。

勾选段落后可预填标题、独立预期、适用范围、角色/条件/限制/例外，选择程序建议的测试输入和例外控制。保存仅创建规则草稿以及无步骤、无断言的关联用例草稿；程序未推断期待通过或失败。文档文本中的明显边界和相反许可/不同显式数值约束只是待审提示，不声称完整业务理解。不接入外部 AI 或向量库。缺文档不影响普通探索。文档规则先人工核对明确独立预期、范围、冲突及未知；冲突须留文字解决说明，案例另行批准。原文固定引用及当前批准版本在批准/排队/运行前核验，失效或冲突仍只允许探索。旧规则不能伪装为新规则；V4 普通人工/既有结构化规则保持原有方式。

## API 契约

基准路径 `/api/v2/knowledge/projects/{project_id}/documents`：

- POST `/import`：`{"revision":"rev_...","files":[{"filename":"rules.md","content_base64":"..."}]}`；新版本加 `document_id`、`base_version`，原文件不可更改。201 返回文档元数据、状态、旧版影响规则/用例、model_calls:0。批次原子写入。
- GET 根路径 `?revision=...`：该项目固定版本的文档及版本列表。
- GET `/search?revision=...&q=...&limit=30`：限定当前范围的原文结果及段落引用，最多 50 条。
- GET `/{document_id}?version=2`：指定历史版本元数据和段落，每条含 reference、source、locator、suggestions。reference 固定 `document_id,version,segment_id,document_sha256,text_sha256`。
- POST `/drafts`：`{"revision":"rev_...","items":[{"reference":{...},"title":"...","expected":"...","scope":"...","roles":[],"conditions":[],"limitations":[],"exceptions":[],"selected_suggestions":[0]}]}`。expected/scope 可空；建议索引必须是该段落实际返回的有限列表。201 返回各 requirement、case_drafts、conflict_hints；创建草稿不会发起运行或模型调用。

既有 /requirements 支持 source.document_ref 以及 document_review（roles、conditions、limitations、exceptions、conflict_resolution）。通过固定引用服务端恢复原文后才接受；不得替换原文文字或位置。跨项目、跨目标快照、错误摘要或旧文档引发 409。修改原文关联必须同一个文档的新版本，否则创建新规则。普通批准和历史清单仍使用原有接口。

## 安全与限制

每个文件最多 1 MiB、每批 8 份 / 1200 KiB（适配 2 MiB JSON 上限）、每文档 300 段 / 100,000 字符，项目最多 80 个文档/25 MiB 原件，单文档最多 20 版。DOCX 限 256 部件/4 MiB 解压总量，拒绝异常压缩比、路径逃逸、重复路径、DTD、实体、外部关系、宏、嵌入对象/动态字段及不支持复杂正文。文本层抽取不解释表格视觉版面、图片、页眉、页脚或批注。PDF 使用 pinned pypdf（运行依赖由主控统一管理），一次独立进程、输入/输出/页数/文字上限、12 秒超时，Linux 内存/CPU 限额；Windows Job Object 内存限制无法建立时明确 BLOCKED。Windows 本轮未单独签收。文档不是命令，不执行宏、脚本、外链、PDF 动作或附件；不会通过 URL 取文件。企业原文不进入外部模型；模型通道由主控/01 在文档项目范围默认阻断。使用隔离工程验证，并未读取真实用户文档。

## 普通创建规则

保留严格 V4 `shipready.operation_key_uniqueness` 的双键七阶段，单独登记 `shipready.ordinary_create` v1。其业务不变量是一次明确创建新增一个记录，独立核对批准角色、创建人/设备/用例以及详情刷新一致性，必须明确观察时限。结构为 `ordinary_create:{intent:"create_one",role_ref:"QA01",expected_delta:1,require_creator_device_case_match:true,require_detail_refresh_match:true}`；必需证据含 client_trigger、independent_readback、detail_readback。规则可以独立审批，但当前一般浏览器/API 用例通道不得据此批准或执行，需要后续可信隔离适配器；独立规则读取钩子仅返回批准规则，不产生资格或授权。无真实运行环境不宣称 Owner PASS/FAIL。普通 UI 观察也不证明同键幂等，也不补写请求头。只读角色的 UI 不可见不能证明服务端拒绝。

## 开发者验证

- `tests/test_v5_knowledge_documents.py`：真实四格式、OCR、引用与表格/页/行、跨项目、冲突、旧版、篡改、原子批量、关联用例安全门、普通与双键分离。
- `qa/knowledge_documents_ui_smoke.py`：真实本地 Uvicorn 与 sandboxed Chromium，上传、搜索、原文点击、勾选两条测试输入草稿、版本更新和影响展示；无执行。
- 保留旧知识、Oracle Ledger 与 V4 Operation Oracle 测试。独立 QA 另外封存真值。
