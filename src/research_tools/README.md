# 研究工程工具（试用候选）

先按[财报工作流工具入口](WORKFLOW.md)选择当前步骤，读取对应模块说明与命令。原件结构索引、审核包机械核验和巨潮响应诊断的输入、输出及退出码集中在该入口。

按当前任务输入选用下列机械工具或其他符合协议的方法，并核验实际输出。复用已经核验且仍适用的成果，仅处理本次需要的步骤。

工具只能报告所检查的字节、文本、位置和结构，不能核定官方来源身份、财务语义、翻译正确性、研究充分性或批准保存。技术检查通过不等于业务审核通过。工具输出是底稿候选，不是正式 Raw/Normalize/读取附注数据。

## 范围

以下入口按实际步骤选用；公司范围、来源选择和审核仍由调用协议负责。

## 下载文件与申报拆件

`sec_documents` 对已取得完整 SEC 申报做保字节拆件，输入须绑定 SHA-256，输出新文件；不访问网络，不选择公司/季度，不按附件编号判 R/P。`catalog` 保存 DOCUMENT/TEXT 半开字节范围、原头字段、哈希及缺边界/重复文件名诊断。XBRL 附件类型与 iXBRL 标记只是候选线索，不能证明有效标签或完整覆盖。选择具体 index 后，`extract --representation document|text` 取精确切片，保留原换行和编码；XML 解封装或清洗如需执行，另记派生方法。

```sh
.venv/bin/python -m src.research_tools.sec_documents catalog \
  --input orch/workpapers/TASK/submission.txt --expected-sha256 <实际SHA256> \
  --output orch/workpapers/TASK/catalog.json
.venv/bin/python -m src.research_tools.sec_documents extract \
  --input orch/workpapers/TASK/submission.txt --expected-sha256 <实际SHA256> \
  --index <已核文档序号> --representation text \
  --output orch/workpapers/TASK/selected.xml --receipt orch/workpapers/TASK/selected-receipt.json
.venv/bin/python -m src.research_tools.source_files inspect \
  --input orch/workpapers/TASK/selected.xml --format xml \
  --output orch/workpapers/TASK/format-check.json
```

`source_files inspect` 支持 pdf/zip/xlsx/xml/wav，只核本次读取快照的格式，保留待内容核验状态。PDF 修复解析、加密/空文件、ZIP CRC、Office 包类型及 WAV 截断等分别报告。`source_files check` 按[文件记录契约](../../schemas/source-files/v0.1.0/README.md)核实际路径、哈希、派生/检查引用和必要留存位置，不替代完整来源清单。

批量拆件用 `sec_documents.extract_documents(raw_bytes, selections)`。传入明确指定 `index` 和 `representation` 的列表，或传入接收目录副本并返回该列表的函数。后者可在同一次解析中核对目录并选件，避免在附件循环内重复扫描全文。提取回执继承 `source_diagnostics`，源级缺尾标或其他截断仍须处理。

对确认含 SEC 传输封装的 TEXT 切片，显式调用 `sec_documents.unwrap_xml_transport(text_bytes)`。仅移除成对独占首尾行的 `<XBRL>` 或 `<XML>` 标签，保留内层原始换行。无标记返回 `None`，边界歧义或空载荷报错。返回的派生字节及回执按 TEXT 切片内的半开区间、处理前后哈希与拆件回执关联。另核格式和内容，不能据此认定与独立下载的附件字节一致。

### 官方入口采集

从项目根调用 `src.research_tools.capture`。目标文件为 JSON 数组，每项提供唯一 `name`、公开 HTTP(S) `url`、`method`（GET 或公开查询 POST）、`kind`（html 或 json）和适用的 POST `data`。只传当前授权范围内的目标。

```sh
.venv/bin/python -m src.research_tools.capture --targets <targets.json> --output <核查目录>
```

先按[SEC 配置与请求约定](#sec-配置与请求约定)检查请求身份。GET 的 HTML 请求可能自动回退到本机 Chrome，调用前须读[本机浏览器启动与恢复](BROWSER_RUNTIME.md)。HTTP 失败且未遇配置或访问策略阻断时，工具依次尝试无头和有界面模式，成功或遇阻断即止。POST 与 JSON 请求不转浏览器。批量命令按模式复用浏览器，各目标独享上下文，结束时关闭。

同一核查目录串行使用。目录下的 `originals/` 保存取得的响应、提取文本与链接，`access.json` 记录尝试及文件哈希。同目录接续跳过已尝试的同名同参数目标，复用前按记录重核原件和哈希。变更目标或在条件改变后重试时用新名称或新目录，保留原证据。逐项检查 `blocker`、`attempts` 和 `access_ok`，再核实来源和内容，禁止用命令退出码推定资料已披露。

在 Python 中使用 `from src.research_tools import capture`。`capture.http_capture(target)` 每条请求链独立建会话。同一明确授权批次可用 `with capture.HTTPCaptureBatch() as batch: batch.capture(target)` 顺序复用连接，退出时关闭。禁止跨任务或账号共享会话。复用不改变并发、访问节奏或逐跳检查。

### SEC 配置与请求约定

首次请求 SEC 时，`src.research_tools.capture.ensure_settings()` 从[空白模板](../../config/setting.sample.json)创建缺失的本机 `config/setting.json`，不替换已有文件。填写真实有效的 `SEC_USER_AGENT` 后再试。本机配置由 Git 忽略，示例中的身份和登记字段保持空白。`WEBCAST_REGISTRATION` 仅用于另有授权的平台登记，不充当 SEC 请求身份。

对 `sec.gov` 及其子域名，从项目根目录的 `config/setting.json` 读取非空字符串 `SEC_USER_AGENT`，去除首尾空白后设置请求头。HTTP 逐跳检查重定向目标，Chrome 回退在请求及重定向发出前应用同一身份规则。文件不可用、JSON 无效或字段无效时阻止受影响的 SEC 请求，记录缺口并继续其他独立目标。禁止回退读取环境变量或 `~/.zshrc`，禁止将身份值或请求头写入日志或底稿。

### 显式查询采集

`disclosure_fetch.collect_cninfo(query, page_size, output, max_pages=...)` 将逐页实际请求、原始响应和 HTTP 取得回执落盘，再调用既有 `cninfo.diagnose_pages`。query 不含 pageNum/pageSize，提供实际 stock/column/plate/seDate 及所需筛选/排序参数；不猜主体 orgId。使用新目录，每次查询保持独立；重检已有响应继续用 cninfo 离线入口，不拼接不同查询冒充完整。

```sh
.venv/bin/python -m src.research_tools.disclosure_fetch \
  --request orch/workpapers/TASK/query.json --output orch/workpapers/TASK/query-attempt
```

请求 JSON 严格包含 `query/page_size/max_pages`。返回 `collected_unreviewed/incomplete/failed`；有重复、异常短页、缺终页或达到上限时保留诊断，缺字段及错误 HTTP 不能补成空成功。CLI 0 为机械采集完整但业务待核，1 为不完整，2 为失败；完整响应集仍不能证明未披露。失败前已取得的响应保持原样。

`disclosures.hkex_target` 构建 GET 请求，显式提供 stock_id、EN/ZH、日期、search_type、document_type、row_range 和 t1code/t2Gcode/t2code；返回的目标兼容 capture。解析响应沿现有 hkex-parse 并明确 E/C 及分页模式，不把参数空值或固定分类当作通用正确配置。

## 工具清单

| 模块 | 试用范围 | 不承担的判断 |
| --- | --- | --- |
| `artifacts.py` | 输入字节与 SHA-256、严格 JSON、原子新建输出 | 原始资料身份、审核状态、数据批准 |
| `disclosures.py` | CNINFO 显式身份请求、SEC/HKEX 响应解析与覆盖诊断、显式附件暂存 | 猜公司编号、推断披露完整性或财年、自动归档和登记 |
| `pdf.py` | 物理页字符/坐标索引、受限定位引句、显式区域证据图、显式 cell-map 读取 | OCR、会计项目映射、符号/单位/期间转换、人工视觉审核 |
| `documents.py` | Markdown 可见文字和本地引用诊断、显式段落与译文 ID 覆盖 | 自动删正文、远程链接可达性、翻译质量、音频核听、研究结论 |
| `ocr.py` | 显式图片的引擎调用、原始结果/错误、文字与像素坐标 | 财报格式、表头列位、数字/期间/单位解释、识别正确性 |
| `document_preview.py` | Markdown 分节浏览器诊断、图像字节绑定、显式首屏截图 | 财报图证选区、最终客户端一致性、人工视觉通过 |
| `source_index.py` | HTML/iXBRL 与 PDF 结构索引、绑定原件与解析身份的有界查询 | 财务语义、OCR、DOM 可见性判断、DOCX/XLSX、正式 Raw 生成 |
| [review_inputs.py 与 review_pack.py](WORKFLOW.md#审核包机械核验) | 组装候选草稿，核对显式集合的三类 schema、身份、引用和目标字段 | 研究分类裁决、业务全清单覆盖、财务原值核验、批准或入库 |
| `cninfo.py` | 已保存巨潮响应的连续页、公告 ID、主体字段与计数诊断 | 真实无披露、查询授权/身份确认、自动下载或翻页 |
| `media_common.py` / `media.py` | 本地音视频快照、音轨探测、AAC-LC压缩／AAC封装、PCM 音频准备和显式片段裁剪 | 会议完整性、语种和说话人、原视频时间映射、原音复核及原件替换 |
| `transcription.py` | 显式本地 Whisper/Qwen3-ASR 调用与[首次下载](AUDIO.md#本地模型识别)、原结果与模型身份、时间戳诊断，兼容 Parakeet 接口 | 自动选语言/模型、识别准确性、人工核听或公司交付 |
| `audio_pipeline.py` | 单文件串联现有媒体准备与转写、已有结果导出 JSON/Markdown/SRT、待核窗口 | 下载调度、自动删原件、自动修订转写、财务数字核验 |
| `audio_dual.py` / `audio_batch.py` | 显式单场双路识别与恢复、多场有界派发；见 [音频入口](AUDIO.md) | 公司枚举、自动资源调度、复核批准及归档 |
| `transcript_compare.py` | 全文机械对照、按声明文本定位 ASR 段、显式分段覆盖核验 | 猜参考稿时间、自动数字纠错、相似度或部分命中判通过 |

下载请求使用[公共采集入口](#官方入口采集)，遵循 [SEC 配置与请求约定](#sec-配置与请求约定)。登录和验证码由执行者按下载协议处理。

将工具候选输出保存到任务底稿；正式数据按 `schemas/` 下的读取、保存、核查和冻结规则处理。

## 运行约定

在项目根目录使用 `.venv/bin/python`。按根目录 `requirements.txt` 安装公共依赖。输入路径显式提供；输出应放在新的试用底稿目录。不得把工具输出直接写作正式财务库、公司登记或历史审核结果。

```sh
.venv/bin/python -m src.research_tools.disclosures --help
.venv/bin/python -m src.research_tools.pdf --help
.venv/bin/python -m src.research_tools.documents --help
.venv/bin/python -m src.research_tools.ocr --help
.venv/bin/python -m src.research_tools.document_preview --help
# 全套测试中，转录用例还需要 NumPy，离线网页截图用例需要与 Playwright 匹配的 Chromium。
.venv/bin/python -m pip install 'numpy>=1.26,<3'
.venv/bin/python -m playwright install chromium
.venv/bin/python -m unittest discover -s src/research_tools/tests -v
RESEARCH_PREVIEW_BROWSER_TESTS=1 .venv/bin/python -m unittest src.research_tools.tests.test_document_preview -v
```

使用 `artifacts` 的快照及新建发布接口时，原始输入按一次读取的字节快照计算 SHA-256，再解析同一快照。提供预期哈希时，字节变化即报错。输出采用新建发布；既有文件、符号链接或同名输入均不得覆盖。失败后重跑应选择新的输出位置，不删除历史失败回执来制造成功记录。

`artifacts.strict_json_loads` 拒绝重复 key、NaN/Infinity 和浮点溢出。PDF 页码均为从 1 开始的物理页，不是报告印刷页码。需要引用印刷页或章节时，由调用方关联。

## 内容核验

将自动图像输出保留为视觉待核，按任务要求实际查看后登记结果。对转写原音完成核听后再登记核听结论；禁止用字符相等代替原音核验。公司身份、财年、Normalize、研究内容、排版及业务交付由执行者按相应任务协议核定。使用本地音视频工具时，按 [音视频使用说明](AUDIO.md) 提供明确模型和输入。

## 使用示例

以下路径和身份均需替换为当前获授权、已核定的输入；输出路径必须未存在。这些命令只处理机械子步骤，不执行整份协议。

### 下载辅助

CNINFO 请求需要明确 `stock-code / org-id / column / plate`；工具不负责找出或猜测这些值。每次只构建一个页请求，不自动翻页。多页已保存响应使用[巨潮响应诊断](WORKFLOW.md#巨潮响应诊断)。

```sh
.venv/bin/python -m src.research_tools.disclosures cninfo-target \
  --name page-1 --stock-code '<已核定六位代码>' --org-id '<已核定orgId>' \
  --column '<已核定column>' --plate '<已核定plate>' \
  --start-date 2026-01-01 --end-date 2026-09-30 --page-num 1 --page-size 30 \
  --output /ABS/trial/new_targets.json
.venv/bin/python -m src.research_tools.capture \
  --targets /ABS/trial/new_targets.json --output /ABS/trial/new_capture

.venv/bin/python -m src.research_tools.disclosures sec-parse \
  --input /ABS/submissions.json --output /ABS/trial/sec_diagnostics.json
.venv/bin/python -m src.research_tools.disclosures hkex-parse \
  --input /ABS/page1.json --input /ABS/page2.json \
  --expected-language C --page-mode disjoint --output /ABS/trial/hkex_diagnostics.json
.venv/bin/python -m src.research_tools.disclosures fetch-file \
  --url 'https://<已核定官方主机>/<已核定附件路径>' --expected-format pdf \
  --output /ABS/trial/attachment.pdf --record /ABS/trial/attachment_receipt.json
```

SEC 历史分片需逐个提供 `--history NAME=PATH`，缺失分片保留 `unread_shards`。每个 recent/history 的空响应单独报告；历史分片有 `filingCount` 时核对实际行数，没有则明确计数未知。`shard_row_counts` 保留期望/实际条数；`all_declared_shards_loaded` 仅表示提供并解析了文件，不能盖过内容 diagnostics。`sec-url` 只接受明确的 CIK、accession number 和 primary document。HKEX 支持 `single / disjoint / cumulative` 响应模式；必须按实际响应形态选择，不能拿覆盖计数证明查询主体或日期正确。未完成分页、语言不符、重复页与计数矛盾均保留 diagnostics。`query_identity_and_scope / business_coverage` 保持未审核。

附件暂存只接受完整 HTTP 200 和非空响应；`pdf` 仅检查 `%PDF-` 签名，之后仍须 PDF 解析及人工检查。`bytes` 不判断格式。沿用现有 capture 的非流式读取，未提供大小/总时长预算，暂不用于未知超大文件；不自动重试。两个输出不是多文件事务，保存回执失败时可能留下附件，错误不得当作完整交付，另选输出位置保留重试证据。

<a id="pdf-tools"></a>

### PDF 定位、读取与证据

```sh
.venv/bin/python -m src.research_tools.pdf index --input /ABS/source.pdf \
  --pages 1,3-5 --output /ABS/trial/index.json
.venv/bin/python -m src.research_tools.pdf locate --input /ABS/source.pdf \
  --pages 3 --quote 'Exact original sentence' --mode exact --output /ABS/trial/quote.json
.venv/bin/python -m src.research_tools.pdf cells --input /ABS/source.pdf \
  --map /ABS/cells.json --output /ABS/trial/cell_candidates.json
.venv/bin/python -m src.research_tools.pdf render --input /ABS/source.pdf \
  --plan /ABS/plan.json --output /ABS/trial/new_evidence_directory
```

`cells.json` 最小结构：

```json
{"source_sha256":"实际源PDF的SHA256","cells":[
  {"cell_id":"explicit-cell-1","physical_page":3,"bbox":[30,80,180,100],"expected_raw":"可选原字符串"}
]}
```

`plan.json` 最小结构：

```json
{"source_sha256":"实际源PDF的SHA256","issue_id":"trial-1","physical_page":3,
 "crop":[20,60,250,150],"scale":2,
 "marks":[{"role":"label_and_literal","bbox":[30,80,180,100]}]}
```

所有框采用**未旋转、相对 CropBox 的页面坐标**：左上角原点，单位 point，72 point 为 1 inch。渲染在内存取消页面 rotation，保留原 rotation 信息，原 PDF 不改。不能直接输入已旋转截图像素坐标。引句只在所选页内匹配；`whitespace` 仅显式忽略空白，不忽略正负号、大小写或标点。多处匹配返回 `ambiguous`，不挑首个。无文字层不自动 OCR。cell 候选保留切字、空框、重叠、期望原文不符等诊断，不将空白转为 0。

渲染生成完整未标注页、显式裁图加红框和 manifest。manifest 中 `visual_review=pending`；文件生成不代表图证已核。目录创建不是多文件事务，缺完整 manifest 的目录不能视为完整产物；另选新目录重试。

### 显式PDF图证批处理

一份PDF的多个事项使用 `render_evidence_batch`，传入已由任务确定的完整计划列表；每项计划字段沿用 `render_evidence`。同一次调用内按物理页及比例共用未标注原图，每项独立渲染裁剪及标注。不同原件分别打开 `PDFSnapshot` 调用。

```python
from src.research_tools.pdf import PDFSnapshot, render_evidence_batch
from src.research_tools.artifacts import read_json_checked

plans, plans_identity = read_json_checked("orch/workpapers/TASK/pdf_plans.json")
with PDFSnapshot("/ABS/source.pdf", expected_sha256=plans[0]["source_sha256"]) as source:
    batch = render_evidence_batch(source, plans, "orch/workpapers/TASK/new_pdf_batch")
if batch["failed"]:
    raise ValueError([(item["index"], item["error"]) for item in batch["items"] if item["status"] == "failed"])
```

新目录保存 `plans/` 中每项完整有效计划、`originals/` 中共享原图、`item-*/` 中独立标注图和manifest，以及逐项结果 `batch.json`。按manifest的 `original_image.path` 引用原图，不假定每项目录都有 `original.png`。每项manifest关联实际计划文件的SHA，保留原件、页、旋转、参数及坐标；图片字节身份供实际回看核对。

无效计划和单项I/O失败保留错误及已产生文件，其他项目继续；重试选新目录，不覆盖或从上次目录恢复。全部项目都保持 `visual_review=pending`，同图不代表同一事项或已审核。接口只共用本次调用的原页渲染／编码，既有单项API和CLI不变；不查已有文件缓存、不自动选页或承接人工视觉通过。

### 可选辅助入口

以下能力保持试用状态，由执行者按需显式选用；不改变协议要求或财务审核边界。

- **解析模式**：PDF 命令可选 `--text-mode ignore_actualtext`；默认 `default` 采用标记内容的 ActualText，另一个模式读取原字形对应的文本。`compare` 在同一字节快照比较两种文本，不自动判定哪种正确。适配支持内联／命名属性、嵌套（外层替换覆盖内层）、空替换、PDFDocEncoding、带字节序标记的 UTF-16BE 和 UTF-8；ActualText 只有整段字形包围框，输出字符带 `geometry=actualtext_span`，不表示逐字定位精度。缺少字形几何、无效类型或不平衡标记在默认模式报错，不自动切换模式。
- **解析身份**：`text_identity` 包含源 SHA、pdfplumber／pdfminer.six 版本、适配器版本及模式／布局参数。替代模式的 cell-map/plan 必须携带对应身份，新生成计划也应始终携带；显式旧引擎身份会拒绝。PDF 适配器第 2 版保留 ActualText 自带的换行和空行，原生换行有字形来源。继续处理旧任务时按原件重新生成所需索引、偏移和定位计划，历史审核仍绑定当时的版本。默认模式仍允许无身份的手工坐标输入，但旧引擎的索引、偏移和已生成计划必须重新生成，不能沿用。文本按解析器布局顺序组装，保留原生空格，用 `synthetic_layout_whitespace` 标识推断出的空格。单元格只在空格两侧的字符都位于同一框内时保留该空格。
- **几何与渲染**：pdfplumber 在页面副本上取消 rotation，并转换为 MediaBox 与 CropBox 交集的左上角坐标；PDFium 对同一字节快照去旋转渲染，页边界不一致时报错。小数裁剪的左／上像素向下取整，右／下向上取整，原点写入 `pixel_origin`。非默认 UserUnit 明确拒绝，避免错误缩放。
- **损坏文件诊断**：PDF 输出携带 `parser_diagnostics`；`xref_reconstructed=true` 表示 pdfminer 使用了交叉引用表重建，`missing_eof=true` 表示文件末尾缺少 `%%EOF` 标记。文本／截图可作为待核候选，`source_files inspect --format pdf` 会拒绝该原件并要求查源复核。无法解析或加密的文件明确报错；不调用 Ghostscript，不改写或修复原件。Markdown 页码链接仅核对物理页是否存在，同时保留解析诊断。两项均无异常也不证明来源完整、权威或内容正确。
- **裁图建议**：`plan` 命令读取显式 `marks` 及可选 `context`，按它们的并集加 `--padding`（默认6 point）生成新计划。`context` 同样采用 `role/bbox`，用于期间、单位或完整解释段落等不画红框的区域。工具只核坐标和包含关系，不猜哪些上下文必需；已有 `crop` 不会被静默扩大。`render` 会预检所有 context 在 crop 内。API 对应 `prepare_render_plan(...)`、`validate_render_plan(...)`。
- **调用回执**：PDF CLI 可选 `--receipt /ABS/new_receipt.json`，保存实际 argv、代码 SHA、已读输入快照、退出码、stdout/stderr 和逐个输出的字节身份。参数解析或预检失败也留回执；字节已读取但解析或预期哈希校验失败时仍记录实际输入身份，未读到字节时没有输入哈希。`artifact_state` 区分未请求文件、未生成、部分生成和完整生成；既有输出标 `preexisting_not_attributed`。并发出现但本轮未成功写入的文件标 `unattributed`，读回哈希不符标 `changed_after_write`，两者均不计入本轮生成。文件存在或命令退出0不等于财务核验。回执路径必须新建，且与声明输入、输出文件及渲染目录分离；路径冲突时仅报 stderr，不向冲突路径写回执。无回执参数时维持旧行为，不自动重试。回执无法写入、进程被强制终止或运行环境失效时不能承诺完整日志，应保留实际错误。下载附件使用 `fetch-file --record` 保存回执。
- **单元格诊断**：`expected_raw_difference` 区分 `equal / whitespace_only / characters`。原始文本、严格 `expected_raw_equal` 和 `expected_raw_mismatch` 原样保留；字符串相等也不会清除 `cut_character_boundary` 等几何诊断。

```sh
.venv/bin/python -m src.research_tools.pdf compare --input /ABS/source.pdf \
  --pages 121,125 --expected-sha256 '<实际SHA256>' --output /ABS/trial/modes.json
.venv/bin/python -m src.research_tools.pdf plan --input /ABS/source.pdf \
  --plan /ABS/regions_without_crop.json --padding 6 --output /ABS/trial/plan.json
.venv/bin/python -m src.research_tools.pdf render --input /ABS/source.pdf \
  --plan /ABS/trial/plan.json --output /ABS/trial/new_images \
  --receipt /ABS/trial/render_receipt.json
```

例如，给原有 `plan.json` 的 `marks` 旁添加 `"context":[{"role":"unit_and_period","bbox":[20,20,250,55]}]`，并移除 `crop` 后交给 `plan`。区域必须由执行者在当前原页选择，示例坐标不可直接套用。

### 文稿与电话会文本

同一次 Markdown 检查复用当前文稿锚点、已读外部文稿的锚点及 PDF 物理页数，保留对应目标字节身份；下次调用重新读取，无跨运行路径缓存。检查期间保持所引用文件稳定；内容或目标文件变化后重跑受影响文稿。

```sh
.venv/bin/python -m src.research_tools.documents markdown /ABS/draft.md \
  --document-path /ABS/final/report.md --comments forbid --report /ABS/trial/links.json
.venv/bin/python -m src.research_tools.documents paragraphs /ABS/source.txt \
  --paragraphs /ABS/paragraphs.json --translations /ABS/translations.json \
  --translation-ids /ABS/selected_ids.json --report /ABS/trial/paragraphs_check.json
```

段落使用 `[{"id":"p1","text":"原文"}]`；译文使用同形列表或 `{"p1":"译文"}`；`selected_ids.json` 是明确需要翻译的原段落 ID 数组。提供 translations 但省略 translation-ids 时检查全部原段落；混合语言请明确选择，空数组表示翻译覆盖集合为空。工具不自动判断语言。可选 `--exclusions` 接受 `start/end/text/reason` 列表，偏移为 Unicode 字符的半开区间，指定文字须与该区间完全一致；排除是否合理仍由执行者判断。默认精确文本比较；`--whitespace ignore` 仅忽略空白，不做兼容字符转换或删除单独数字行。

文稿计数是文本模型，保留可见引用标签，不自动分正文/索引，不模拟 CSS、字体或浏览器布局。锚点采用显式 HTML id/name 加本项目网站标题规则；其他阅读器可能不同。本地路径存在不代表所引用内容已核。远程链接明确未检。

可选 `markdown --image-reviews /ABS/image_reviews.json` 核对当前文稿实际引用的本地图片与人工回看记录：

```json
[{"path":"evidence/marked.png","sha256":"实际图片SHA256","status":"reviewed",
  "reviewer":"实际核验者","reviewed_at":"实际核验时间"}]
```

该 JSON 是执行者声明的回看记录列表，路径相对文稿最终目录（也可绝对路径）；工具不会自动生成或批准它。CLI 保存此记录文件本身的哈希。图片缺记录、仍为 `pending`、当前图片哈希不同或图片不可读都会形成 issue；重复引用只核一次。记录列表可保留当前 Markdown 未引用的旧图片；校验范围为本次实际引用的图片。远程图片无法绑定时明确报未检查，不联网。检查只证明当前字节与记录一致，不能证明实际人工查看、语义判断或版式正确，也不修改 renderer 的 `visual_review=pending`。API 可将同形列表传给 `check_markdown(..., image_reviews=...)`。

原文为空、无段落、空段落或规则应用后没有可比较文字都会形成 issue。`coverage_equal` 只保留字符比较事实；`comparison_status=no_comparable_text` 与 issues 表示缺少检查对象，不能把两个空串相等当覆盖通过。有效非空原文配显式空译文选择仍被允许。

### 返回值与验证

| CLI | 退出码含义 | 仍须读取的结果 |
| --- | --- | --- |
| disclosures 解析/构建 | 0 已生成；2 输入或写入错误 | diagnostics、未读分片、响应覆盖；0 不表示完整 |
| fetch-file | 0 已暂存待核；2 请求/格式/写入失败 | failure、format_check、review_status |
| PDF | 0 已生成候选；2 输入/写入错误 | 引句状态、每格 diagnostics、无文字层、visual_review |
| documents | 0 所选机械检查无 issue；1 有 issue 且形成诊断；2 输入/写入错误 | 未检查远端/片段类型、实际选定范围和 limitations |

可单独运行 `.venv/bin/python -m unittest src.research_tools.tests.test_cli_walkthrough -v`，以合成响应/PDF/文稿/段落走一遍真实 CLI。该测试无网络、无公司原件，也不代替完整协议执行。

## 提取机械函数

`extraction_primitives` 只处理调用方已选定的字面量或格子；无文件读写、全局任务状态、业务 ID 分配或财务默认规则。

```python
from src.research_tools.extraction_primitives import parse_number_literal, table_span_layout

number = parse_number_literal("(1,234.50)%")
# raw 原样保留；status=number，decimal=-1234.50，percent=True；不除以100。
layout = table_span_layout([
    [[{"cell_id": "label", "rowspan": 2}, {"cell_id": "header", "colspan": 2}],
     [{"cell_id": "col-a"}, {"cell_id": "col-b"}]],
    [[{"cell_id": "body-label"}, {"cell_id": "value-a"}, {"cell_id": "value-b"}]],
])
```

数字函数按调用方确认的标点约定解析完整字面量。默认小数点为 `.`、千位分组为 `,`，可显式提供 `decimal_separator` 和 `grouping_separator`（`None` 禁用分组）；分组须为三位。支持前置正负号、Unicode 负号、括号负数及末尾 `%`；按原文确认这些符号含义后使用。输出 `status` 为 `number / blank / marker / unrecognized`，后三者 `decimal=null`；不指定 `missing.reason`。币种符号、脚注、指数写法、内嵌空格或不配对括号不会被静默删除；不适用时保留原文，由任务核定。

表格函数输入明确的行组、行及格子，`cell_id` 由调用方绑定原文和 DOM 定位；不得把它当成自动生成的正式财务记录 ID。可选 `rowspan/colspan` 接受整数或 ASCII 数字串，缺省或 `None` 为 1，`rowspan=0` 只延伸到该行组的实际末行。返回每格的 `row/row_end/column/column_end`，从零计数、结束位置不含；保留空位，不补造格子。重复 ID、非法跨度、跨越所给行组或格子重叠直接报错；展开超过 `max_slots`（缺省 100000）也报错。调用方从原件明确行组，不把子表行混入父表，不依赖此函数修复畸形 HTML 或模拟 CSS。

这些结果不推断表头继承、期间、币种、单位、数值含义或财务关系。PDF 显式区域继续使用 `PDFSnapshot/read_cells`，HTML/iXBRL 原文和引用继续使用 `source_index`；任务适配层保留实际版式及财务判断。

## XBRL与iXBRL格式事实

iXBRL 数值转换按 XHTML 原有大小写和命名空间解析。无法按 XML 解析时保留错误，改查可读原件；HTML 索引只供定位，不据其推断概念或转换金额。HTML 索引和 iXBRL 读取遇到无编码声明且回退到 Latin-1 的非 ASCII 文件时，先核实原件编码，再传入 `--encoding`，例如 `--encoding utf-8`。

`xbrl.read_facts(path, source_format="xbrl"|"ixbrl", expected_sha256=None, encoding=None)` 读取一个明确原件快照，返回全部语法候选，保留原属性、字面文本、QName、context 的实体／期间／维度、unit 及原节点定位。每个节点键含来源 SHA-256、DOM 路径及局部 ID；不同文档的同名 ID 不能合并。转换结果与字面文本分列，Decimal 不转浮点；context／unit 缺失或歧义、重复局部 ID、continuation 缺失或循环均有诊断，不选择“正确的一条”。

```sh
.venv/bin/python -m src.research_tools.xbrl \
  orch/workpapers/TASK/instance.xml --format xbrl \
  --expected-sha256 <实际SHA256> --output orch/workpapers/TASK/facts.json
```

支持显式 scale/sign、nil、continuation 和 exclude；数值格式仅支持所列 XBRL transformation 命名空间中的 `numdotdecimal`／`num-dot-decimal`、`numcommadecimal`／`num-comma-decimal`、`zerodash`／`numdash`／`fixed-zero` 的已实现子集。不支持的格式（包括 SEC 专有转换、非数值日期转换、escape 标记的非数值内容及 fraction）保留原文和诊断，不猜零、符号或日期。XML 不解析 DTD；SEC `<XBRL>` 外包装须先明确按字节拆出实际文档，另留父哈希、切片范围及派生身份，不能让 HTML 容错解析悄悄丢掉命名空间。`parsed_markup` 是解析后表示，不是逐字节引文。

结果为 `xbrl_facts.v1` 过程候选，不直接生成 Raw、不选科目或季度、不推会计含义、分类标准类型及财务正负方向、不合并重复事实。上下文和标签可用不证明正文已完整覆盖。CLI 0 表示有事实且无逐项诊断，1 表示有诊断或无事实，2 表示输入／解析／保存失败；查看 `parser_errors` 及逐项诊断后由任务核定适用范围。只输出到本项目 `orch/workpapers/` 新文件。

消费 XBRL 结果时，先处理逐项 `diagnostics`，按同一结果中的 `references` 关联实际 context／unit，再核正文的名称、行列及脚注。该入口不读取 presentation／calculation linkbase 来重建报表，不做分类标准验证；需要这些关系时按本轮具体原件另核。结构化候选与原文核验分开记录，未标记内容通过原表和清单补齐。

`dom_path` 属于生成它的原件字节及解析方式，不能直接作为浏览器 CSS 选择器，也不能在另一个解析树上无条件求值。已取得 `source_index` 的记录用其 `record_id` 查询；复用前调用 `load_index` 核原件身份。确需重新解析节点时，保持原格式及编码，核完整来源键与命名空间，零匹配或多匹配都须处理；不把 XML 命名空间 XPath 直接交给另建的 HTML 树。原件标签、可读正文位置及图证选择器分别保存，不能只凭同名局部 ID 跨文档关联。

## HTML原件图证

`html_evidence.render_evidence(input_path, plans, output_dir, expected_sha256=None, width=1280, height=960, scale=1, max_height=12000, encoding=None, channel=None)` 用同一浏览器加载一次本地原件。调用方明确选择区域、标注节点和各自预期的可见原文；工具不按公司、科目、关键词或金额选择证据。

```json
[
  {"id":"item-1", "selector":"#selected-table", "expected_text":"Label Amount Alpha 123",
   "marks":[{"selector":"#selected-label", "expected_text":"Alpha"},
            {"selector":"#selected-amount", "expected_text":"123"}]}
]
```

示例选择器和原文须换成本次已核节点。标注选择器相对于区域，区域与各标注均须唯一且可见，文本仅折叠空白后精确匹配。区域应含必要表头、期间、单位和上下文；过大区域由调用方分成明确计划。隐藏或模糊匹配、原文不符、标注越界等逐项失败；其余计划继续。元素截图与区域内坐标避免长页面绝对偏移，共用原件加载而不跨运行缓存。

同一元素含多项事实时，在 mark 增加可选 `text`，只框选其中唯一的指定文字；`expected_text` 仍是该标注元素的完整可见原文。例如：

```json
{"id":"paragraph-1", "selector":"#note-region", "expected_text":"2025年费用为123万元，2024年为100万元。",
 "marks":[{"selector":"p", "expected_text":"2025年费用为123万元，2024年为100万元。",
           "text":"2025年费用为123万元"}]}
```

`text` 只折叠空白，不删除词间空格，不修改数值或符号。支持跨内联文字节点及自动换行，逐行保留矩形；重复、未找到或仅隐藏部分含该文字时失败，不自动取第一次出现。文字节点与浏览器可见文本无法对应（如跨块布局产生分隔或 CSS 文字转换）时，改用更小的明确选择器或拆为多个标注。新增文字标注的回执保存 `rects_relative_to_region` 和 `pixel_rects`；未指定 `text` 的标注继续保存原有单框字段。文字匹配及坐标通过后仍须实际回看图证，工具只返回待审核状态。

```sh
.venv/bin/python -m src.research_tools.html_evidence \
  orch/workpapers/TASK/source.html --plans orch/workpapers/TASK/plans.json \
  --output orch/workpapers/TASK/html-evidence
```

输出目录须为本项目 `orch/workpapers/` 下的新目录。回执绑定源字节、计划及代码身份，保留未标注／标注 PNG 及逐项错误，`visual_review/content_review` 始终待核。脚本禁用，外部请求拦截并列出；外部样式／图片对显示的影响须检查，不能把缺资源截图当原件完整还原。Playwright 使用已安装的 Chromium，可显式传 `channel`；不固定机器、用户目录或浏览器版本。尚未安装时使用项目依赖及 `python -m playwright install chromium`。

CLI 0 仅表示本次机械渲染完成，1 表示逐项失败或外部资源被拦截，2 表示输入或运行失败。渲染结果不能证明低对比文字可读或财务语义正确；交付前仍按责任协议实际回看原文、表头及标注。通过后仅归档实际采信的必要图证及身份，过程目录不整体迁入 records。

## 候选快照查询

`load_review_pack` 与 `review_pack` CLI 使用相同的显式清单，一次装载后可重复查询。只查 Raw 时仅列 Raw 包。`inspect_review_pack` 和 CLI 每次独立核验。

同一任务连续装载时，可用 `previous` 传上次调用返回的内存快照。主体 ID、工具和校验器及 schema 版本匹配时，按完整内容复用 Raw 结构诊断。每批重新读取清单和所列文件，核对字节哈希、跨包身份、目标与附注引用。未列入本批的记录不会带入。不能传历史报告或跨进程复用。

```python
from src.research_tools.review_pack import load_review_pack

snapshot = load_review_pack("orch/workpapers/TASK/review_inputs.json")
report = snapshot.report
# 完整诊断留底稿；先处理错误，不能把被排除的文件当成没有披露。
if report["summary"]["diagnostics_by_severity"].get("error", 0):
    raise ValueError(report["summary"]["diagnostics_by_code"])
for record_id in requested_ids:  # 调用任务提供实际ID
    matches = snapshot.record_matches(record_id)
    if len(matches) != 1:
        raise ValueError((record_id, "not_found" if not matches else "ambiguous"))
    match, = matches
    record, file_identity = match["record"], match["file"]
    # file_identity含path、sha256、source_id；业务解释由任务核定。
```

按来源反复核哈希时，先用 `source_matches(source_id)` 核唯一匹配，读取其 `file.sha256`；不要为每个来源重新遍历、读取所有 JSON。需要整个包时才使用返回的 `package`。

`record_ids`、`source_ids`为已索引ID元组；`record_matches(id)`返回全部 `{file, record}`，`source_matches(id)`返回全部 `{file, package}`。同ID重复或冲突均保留，不取第一项；查询及报告返回独立拷贝，修改它们不改变已装载快照。零匹配仅表示所列合格输入未命中。

不可读、哈希／版本／结构不符、主体或显式source/count/ID清单预期不符的文件不进入查询索引，原因保留在完整诊断。重复路径只读一次并报告重复；不同文件中的同ID仍保留多值。报告中的 `files_usable` 延续原诊断含义（可用于检查的结构有效文件），不等于查询索引已接受的文件数。文件名、标签、期间和单位均不用于自动推断、转换或财务取舍。快照及诊断都不构成财务审核或批准。

## 图片 OCR

`ocr` 是引擎运行与原始结果读取工具，不包含财报格式规则。只处理显式选定的本地单帧、EXIF orientation=1 图片，保持像素不变。裁剪、旋转、缩放如有需要，由任务层显式形成派生图片并关联原件；公共工具不猜表头、列位、期间、单位或数值。

```sh
.venv/bin/python -m src.research_tools.ocr \
  --input /ABS/current-crop.png --input /ABS/another-current-image.png \
  --engine tesseract --engine vision --language eng --vision-language en-US \
  --psm 11 --timeout 90 --output-dir orch/workpapers/TASK/ocr-run-1
```

OCR 默认使用跨平台的 Tesseract，要求当前 PATH 中已安装 `tesseract` CLI 及对应语言包；CLI 可省略 `--engine`。Apple Vision 是 macOS 可选引擎，显式传 `--engine vision`，使用 `requirements-macos.txt` 中的 PyObjC Vision；在其他系统选择 Vision 会在创建产物前明确报错。Linux/Windows 的公共 Python 依赖分别从 `requirements-linux.txt`／`requirements-windows.txt` 安装。Vision 使用准确识别、关闭语言纠正并保留三个候选。按图片的核查需要选用单个或两个引擎。参数以本轮图片核定；没有默认公司配置或跨轮缓存。

输出目录必须是本工作树 `orch/workpapers/` 下尚不存在的目录。每图读取一次字节并交私有快照给引擎，保存输入身份、原始 TSV/JSON、stderr、引擎版本/修订、参数、工具代码身份和逐图结果。Tesseract TSV 按字面制表符解析，双引号不会吞掉后续行。统一坐标为顶左像素 `[left, top, right, bottom]`；Tesseract 置信度 0–100，Vision 0–1，不能跨引擎比较。`recognized` 只表示取得非空文字，不代表文字正确；`empty` 不是零或未披露。引擎报错、超时、坏图保留诊断并继续其他输入；CLI 返回 0 表示所列图片每个引擎均取得非空观察，1 表示有错误/空结果待查，2 表示调用失败。人工核验始终 `pending`，须检查原图、轴标签和实际值。

Python 入口 `parse_tesseract_tsv(text)` 可读取已有当前轮 TSV；`vision_words(raw, width, height)` 只做坐标变换；`run_ocr(...)` 对应上述批次调用。返回结构属于 `trial_candidate` 机械底稿，不作为 Raw/schema 或财务审核包。

## Markdown 浏览器预览

在 macOS 启动本地预览前，按[本机浏览器启动与恢复](BROWSER_RUNTIME.md)核对已知环境限制及当前授权。已确认的沙箱内 Mach 端口注册拒绝按该记录处理，不重复启动来诊断文稿；已有本轮成功预览图片时沿用图片完成离线验收。

`document_preview` 复用 `documents` 的 CommonMark + tables 渲染，浏览器 HTML 仅在内存。它对实际顶层 h2 分节，保留围栏代码及嵌套 HTML；每节独立显示，用一次 Chromium 启动检查多份文稿，适合大审核稿。固定预览 CSS、浏览器版本、文稿及实际图片字节身份写入回执。依赖整页相邻节点的样式可能与分节预览不同；最终客户端仍须按任务要求验收。

```sh
.venv/bin/python -m src.research_tools.document_preview \
  --input /ABS/原披露审核稿.md --input /ABS/Normalize审核稿.md \
  --width 1280 --height 960 --details both --screenshot-sections 0,1 \
  --output-dir orch/workpapers/TASK/preview-run-1
```

使用 Playwright 已安装的 Chromium；需要系统 Chrome 时显式传 `--channel chrome`。图片相对路径以 Markdown 所在目录解析，绝对本地路径也支持；只从捕获的图片字节供浏览器加载，不访问网络。禁用脚本、外部 CSS/字体/媒体；不支持的活动节点、`srcset`/`picture source`、带查询参数/视图片段的图片、远端或缺失图片保留诊断。本文稿链接检查仍用 `documents markdown`。

默认同时检查 details 原状态和全部展开状态；原状态中折叠隐藏的图片单列，不误判成 CSS 隐藏。检查坏图、隐藏/零尺寸图片、页面和局部横向溢出。`--screenshot-sections` 是每份文稿从零开始的节序号，默认 0，可传空字符串仅做机械检查；指定截图只覆盖该节首个视口，回执明确是否覆盖全节。所有节均检查，不把选取截图说成逐图人工验收。输出只写新的底稿目录，不保存 HTML 审核稿，不改写 Markdown 或图片。

CLI 返回 0 表示本次声明范围内没有机械诊断，1 表示有诊断，2 表示调用/浏览器失败。`visual_review` 始终 `pending`。人工看图后再按 `documents markdown --image-reviews` 绑定真实图片哈希、审核人和时间；本工具不能自动生成“已审核”声明。
