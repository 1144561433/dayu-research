# 财报工作流工具入口

按正在执行的业务协议确定公司、范围、固定截止及授权，进入对应环节，阅读该节所选工具的说明和 `--help`。优先复用满足本任务要求的现有工具并核验实际结果；不适用或能力不足时核定具体差额，再采用其他适用方法。公共工程改动、主分支接入及工作树收尾统一遵循 [AGENTS.md 的公共工程授权与工作树](../../AGENTS.md#公共工程授权与工作树)；公司业务授权不自动包含工程改动授权。使用项目根目录的 `.venv/bin/python`，将机械检查输出保存到本任务的新底稿文件。

按当前环节进入：[下载](#download)、[提取／Normalize](#extraction)、[正式读取](#reading)、[计算与展示](#display)。工具输出只证明其列明的机械检查；公司主体、期间、口径、研究判断和用户批准由调用任务核定。

<a id="download"></a>

## 下载

调用可能启动本机 Chrome／Chromium 的采集或预览工具前，先读[本机浏览器启动与恢复](BROWSER_RUNTIME.md)。核对已验证环境和授权，避免在已知受限条件下触发自动回退。

| 当前需要 | 入口 | 返回内容与下一步 |
| --- | --- | --- |
| 取得官方页面、查询响应、附件 | [下载采集](README.md#官方入口采集)及 [SEC 请求约定](README.md#sec-配置与请求约定)、[披露辅助](README.md#下载辅助) | 保存响应与哈希；核定身份、实际披露日期和覆盖后选源 |
| 显式多页查询及附件拆件 | [查询、文件与申报工具](README.md#下载文件与申报拆件) | CNINFO 逐页取件接既有诊断。SEC 用 `extract_documents` 一次解析并选件，`unwrap_xml_transport` 单独记录派生关系。XBRL 候选按同次申报核定 |
| 交付文件与必要依据反查 | [来源文件契约](../../schemas/source-files/v0.1.0/README.md) | 核实际路径/哈希、派生及检查引用、必要文件是否仅在临时目录；业务覆盖和完成由责任协议核定 |
| 核 SEC 历史分片 / HKEX 响应覆盖 | `disclosures sec-parse / hkex-parse` | 读取缺分片、重复、计数和语言诊断；按缺项定向补取 |
| 核巨潮已保存的多页响应 | [cninfo](#巨潮响应诊断) | 保留每页公告及重复/冲突，返回缺页、未终页、主体字段和计数诊断 |
| 音轨压缩与核验 | [媒体工具](AUDIO.md#音频压缩候选) | `media.compress` 返回压缩前后逐声道电平、峰值与解码时长。按下载协议核验留存内容后处理视频 |
| 同场双路识别及中断恢复 | [双路编排](AUDIO.md#双路编排与恢复) | Whisper 与 Qwen ASR 共用一次准备、独立识别。用 `--evidence-root` 逐路留存机器稿，按身份恢复。机器、对照和核听状态分别保留 |
| 多场识别、同源多段裁剪及差异定位 | [批量派发](AUDIO.md#明确批量派发)、[媒体裁剪](AUDIO.md#媒体准备与回听片段)、[文字坐标](AUDIO.md#机械对照候选) | `workers.limit` 调整后续并发，`clip_many` 复用同源解码，`iter_alignment_blocks` 一次遍历全文对齐块。实际覆盖和时间定位仍须核实 |

现有查询与媒体入口的使用边界：

- SEC 按具体申报核主件及 XBRL 配套件；结构事实不覆盖所有正文、经营表和未标记说明。香港检索核发行人 ID 与证券代码的对应；港交所附件列表不代表公司 IR 或指定活动平台的录音覆盖。
- 深市核 CNINFO 的主体、市场参数及分页响应；沪市路演、公司 IR、全景等按实际活动身份交叉核对。区域集体活动、互动问答与独立主会分别记录。平台分页保存请求与原响应，缺失 `rows`／成功标志、错误响应或达到页数上限不得当成正常空尾页。
- 按[逐场材料处理](../../handbook/财报下载.md#电话会材料)核定查找范围。回放关闭、登录或收费限制只说明该入口状态。核对标题、列表、URL、正文开场、实际日期、财务期间及音视频版本，禁止以上传时间代替会议日期。第三方材料保留真实来源，配套演示稿与 IR 版差异按文件留证。
- 浏览器 profile 被占用时使用下载采集已有的 BrowserPool 或任务独立会话，不终止其他任务的浏览器进程。CNINFO 多页取件先用既有 collect_cninfo 与分页诊断。

<a id="extraction"></a>

## 提取与 Normalize

提取及其配套 Normalize 按本表选用机械能力，以本公司当前原件及候选验证；按实际授权处理保存阶段。

按[提取协议的两类复用](../../handbook/财务数据提取.md#执行方式与两类复用)区分审核包复用与过程／工程资产复用。`fresh run` 继续使用适用的现有工具、解析缓存及 `orch/` 中的方法；核对实际输入、参数、来源与工具版本，生成并核验本轮结果。禁止把旧业务候选、审核结论或已通过状态夹带为工具默认输入。

| 当前需要 | 入口 | 返回内容与下一步 |
| --- | --- | --- |
| 多次查找 HTML/iXBRL 或 PDF 原文 | [source_index](#原件索引与有界查询) | 建一次索引，多次按文本/属性/定位筛选；逐次核原件及解析身份 |
| 解析具体 XBRL／iXBRL 原件 | [格式事实候选](README.md#xbrl与ixbrl格式事实) `xbrl.read_facts` | 返回来源绑定的事实、context、unit 和显式转换诊断；标签含义、选源及清单覆盖由任务核定 |
| 本地 HTML 显式图证 | [HTML图证](README.md#html原件图证) `html_evidence` | 同源多区域共用浏览器；按元素或显式唯一文字标注，核可见原文及局部坐标，生成待回看图证 |
| 识别已选数字字面量、定位显式表格跨度 | [提取机械函数](README.md#提取机械函数) `parse_number_literal / table_span_layout` | 保留原文或格子 ID，按声明格式返回数字或歧义、行列范围；任务层核财务含义 |
| PDF 原句、单元格与事项图证 | [PDF 工具](README.md#pdf-tools) | 显式区域、字符坐标和图片；实际回看复杂表头及图证 |
| 同一PDF的多个显式图证计划 | [PDF批处理](README.md#显式pdf图证批处理) `render_evidence_batch` | 在本次调用共用未标注原页，独立生成事项标注，读取逐项失败并完成实际视觉核验 |
| 明确选定的图片需要 OCR | [图片 OCR](README.md#图片-ocr)：`ocr` | 保存引擎原始输出、文字与坐标；执行者核原图、上下文及识别错误 |
| 组装或核对 Raw / Normalize / 读取附注候选 | [候选组装与机械核验](#审核包机械核验) | `write_review_inputs` 生成草稿和清单，已有清单直接用 `review_pack` 核验 |
| 在同批候选反复按ID查记录或来源 | [候选快照查询](README.md#候选快照查询) `load_review_pack` | 一次装载后返回多值匹配及文件身份；显式处理诊断、零匹配和歧义 |
| 合并批准范围内的原披露候选 | [Raw 增量工具](../../schemas/research-data/v0.2.0/README.md) | 沿稳定 ID 生成候选及差分；按协议审核保存 |
| 核审核稿的本地链接、图证与回看字节 | [文稿工具](README.md#文稿与电话会文本)、`documents markdown`，可带 `--image-reviews` | 读取断链、图片及过期回看诊断，再做实际显示验收 |
| Markdown 浏览器显示诊断与截图 | [Markdown 预览](README.md#markdown-浏览器预览)：`document_preview` | 检查所列文稿各节的加载/隐藏/溢出；截图范围显式，人工视觉审核仍待执行 |
| 保存、冻结保护、发布核验 | [受控保存](../../schemas/publication.md#受控业务保存)：`publication.py save`、[发布边界](../../schemas/publication.md) | 写前强制核完整集合资格与冻结；保存保持pending，实际核查后另行publish；结构检查不代替入库批准 |

有同申报、同口径且可解析的官方 XBRL／iXBRL 时，先调用 `xbrl.read_facts` 取得结构化候选，再用可读正文核含义、原值及覆盖。局部不支持的转换、文本块和未标记披露定向补取；格式诊断不等于财务审核，已有数值也不等于清单已覆盖。具体适用边界以[提取协议的来源规则](../../handbook/财务数据提取.md#资料准备与下载衔接)为准。

### 工程复用与持续沉淀

先使用已经沉淀的通用解析、索引、关联、核验和增量构建能力；任务层提供本轮输入、公司适用配置及特殊方法。本公司过程资产的盘点范围按[提取协议的两类复用](../../handbook/财务数据提取.md#执行方式与两类复用)，在已有底稿记录能力入口、适用条件和实际验证结果。

| 实际情况 | 处理方式 |
| --- | --- |
| 现有能力满足要求 | 直接调用或配置，用本轮输入验证结果 |
| 现有工具存在具体接口、参数、正确性或性能缺口 | 先核定能否通过现有能力完成；公共工程改动按上述工程授权边界实施，核验受影响功能 |
| 新出现的公司特殊方法 | 先在本公司过程资产中保留明确输入、参数、输出、适用条件和验证依据，隔离旧候选及顶层写入副作用 |
| 更多公司运行后出现已验证的共同需求 | 按集中工程任务的授权抽象为共享能力，补适用边界、验证样本、工具说明及工程索引；保留公司差异配置 |

集中沉淀依据更多公司实际运行积累的证据，按独立工程任务安排；公司提取按自身完成条件交付。当前任务所需的能力缺口按上述授权和处理方式及时解决。新增任务目录承载本轮输入输出与过程记录，工程入口优先沿用已有适用能力。

共用 OCR 与文稿预览只抽取不依赖财报格式的机械能力。财报表头、列位、图表布局、选择器、关键词、科目映射、期间识别、来源选择策略和 Normalize 取舍保留在公司任务层；少量公司样本不证明这些规则可推广。先按提取协议核当前原件的结构化文本/表格是否可用，再对明确需要的图片调用 OCR；`source_index` 零命中不证明未披露。先用少量当前输入核对调用参数和机械输出，再扩大批次；不减免协议要求的原件、业务及图证核验。

提取到公共层的函数须有可复用的明确输入、输出及失败语义，并用不同来源结构验证。模块导入不读取任务状态、不分配业务 ID、不注册退出写入；文件及映射由调用方显式传入。禁止整体搬入公司脚本，或通过抽取、执行其源码绕过顶层副作用；先把所需机械函数与业务配置、运行入口分开。财务勾稽公式、事项到目标的适用关系及缺失原因由任务核定，不成为共享函数的默认规则。

同公司后续批次按已经验证的版式与规则适用范围复用方法，将来源、页码、局部表头／列映射等作为本轮显式输入，减少逐年复制整套脚本。新增期间的事实、政策变化和事项计入关系仍逐源核定。遇到中段重复表头、独立期间区块、跨页或双栏等差异时先验证对应样本，再推广适用方法；按提取协议扩查实际受影响集合，不重建未变且仍适用的图证与核验。

循环查询前一次装载本轮明确的候选及辅助映射，不在每条记录的循环内重读同一文件或重新解析同一页。调用前核实际入口及 `--help`；例如 `markdown_sections` 位于 `document_preview`，文稿检查使用 `documents markdown INPUT --report NEW.json`。先保存完整报告并读取摘要和问题ID，再定向查看详细证据；预览按受影响文稿或章节执行，实际交付仍核内容及显示。

<a id="reading"></a>

## 正式读取

财务事实、Normalize 判断和适用说明从 `data/` 已发布集合取得；按读取协议核定选值、转换和实际目标调整。

| 当前需要 | 入口 | 返回内容与下一步 |
| --- | --- | --- |
| 核正式发布版本 | [发布契约的读取条款](../../schemas/publication.md#读取) | `verify` 返回事务与文件哈希；核实际读取字节及交付前版本 |
| 读取正式记录、单位转换及适用 Normalize | [正式读取接口契约](../finance_display/READING.md) | 传明确来源分类、目标绑定及期间口径，返回数值、来源、调整与限制 |
| 累计拆季、组成或可靠合计承接 | [读取组合处理](../finance_display/READING.md#组合处理) | 核实际输入期间、组成及影响关系，保留精确运算和限制；按本次读取清单返回结果 |
| 统一股份口径 | [股份换算接口](../../schemas/reading-notes/v0.1.0/README.md#结构化股份口径) | 对已选记录及已核事件换算，返回实际因子、公式和限制 |

<a id="display"></a>

## 计算与展示

按[展示五步流程](../../handbook/财务数据展示.md#处理链路)维护 `config/finance_display/<公司>.mapping.json` 与 `<公司>.normalization.json`。由[单进程入口](../finance_display/README.md)读取正式数据、计算并生成候选；财务审核绑定该候选后，`store` 保存唯一 `data/_derived/finance_display/<公司>/current.json`，`render` 只读取保存结果生成离线HTML。

调用方只需部分指标时，以 [generate --request](../../schemas/finance-display-request/v1.0.0/README.md) 指定指标／版本／视图，必要历史及组成依赖由同一公共计算链读取。首次精简保存与同身份覆盖增补沿既有审核和 CAS；变更身份时可明确重建全部已有精简覆盖，规则以 current 契约为准。

计算使用同一内存中的命名输入和固定公式；读回核结构、引用及文件身份，不重跑公式。配置或数据实际变化时，维护必要事实后重新生成当前候选并核变化影响；只修改载体时不计算。原始事实、正式判断和发布集合不由展示修改。真实条件不足保留具体缺因，不能以程序完成代替财务审核或显示验收。

## 原件索引与有界查询

`source_index` 支持 HTML/iXBRL 和 PDF。HTML 保存 DOM 定位、表格格子、原跨度、原文、inlineXBRL 属性及 context/unit；PDF 复用 `PDFSnapshot` 的物理页与行索引。原文不作数值换算，索引不自动确定标题继承、可见性、财务对象或语义。

HTML 文本是解析器解码后的 DOM 后代文本；实体及换行按解析器处理。`parsed_outer_html` 是解析器序列化，不是原始字节引句。table/row/cell 是从零开始的 DOM 序号，保留 `rowspan/colspan` 原属性，不展开为可视列。HTML 索引覆盖表/行/格、`p/li/h1-h6` 及声明命名空间的 iXBRL/context/unit；独立 `div/span/body` 文本不在该索引范围内。零命中时同时检查返回的 `scope_omissions` 和 `diagnostics_summary`，再核实际原件覆盖。

```sh
.venv/bin/python -m src.research_tools.source_index build \
  --input /ABS/source.html --format html \
  --output orch/workpapers/TASK/source_index.json

.venv/bin/python -m src.research_tools.source_index query \
  --input /ABS/source.html --index orch/workpapers/TASK/source_index.json \
  --text 'Interest income' --limit 10 --preview-chars 240 \
  --output orch/workpapers/TASK/interest_matches.json
```

PDF 建索引时改为 `--format pdf`，按需要传 `--pages 1,3-5`；ActualText 处理模式沿 PDF 工具。查询可用 `--kind`、`--attribute KEY=VALUE`、`--record-id`、`--within`、`--table-index` 缩小范围；精确参数见 `query --help`。需要完整命中记录时显式加 `--full-records`，用 `--offset` 翻页。

先看 `total_matches / returned_matches / truncated`，再阅读命中的原文及上下文。查询使用大小写敏感的字面子串或属性相等，不做空白归一化。零命中只说明所选索引/条件没有匹配，不等于公司未披露。索引覆盖之外的 PDF 页须另建所需索引。源码、解析依赖、原件字节或解析参数不匹配时重建；需要固定索引版本时提供 `--expected-index-sha256`。调用回执使用 `--receipt`。完整索引留磁盘，常规查询返回有界摘录，避免反复把整份原件送入上下文。

同轮反复查已选记录时，先 `load_index(index_path, source_path)` 核原件身份，再以返回索引调用 `query_index(index, record_id=实际ID, full_records=True)`，检查命中数量及完整定位。一次查多条时用 `record_ids=[...]` 替代 `record_id`，同一次校验后按索引顺序返回，按 `limit` 和 `offset` 核对分页和缺项。索引 ID、DOM 路径和浏览器选择器各有自己的作用范围；按[定位消费说明](README.md#xbrl与ixbrl格式事实)处理，避免跨解析树复用路径。

DOCX/XLSX 仍按实际原生格式处理，不套用 HTML/PDF 索引。新工具的机械试跑范围不替代新公司原件验证。

## 审核包机械核验

代表批与后续批次可共用以下入口。已有候选文件时直接用下方清单核验。三类候选从本轮内存数据组装时，提供已核主体、逐来源 Raw 包、独立核定的原披露来源 ID、配套判断、适用于这些版本的附注及公开时间依据。

```python
from src.research_tools.review_inputs import write_review_inputs
from src.research_tools.review_pack import load_review_pack

manifest = write_review_inputs(
    "orch/workpapers/TASK/draft-01", subject=subject,
    raw_files=raw_files, reported_source_ids=reported_ids,
    adjustments=adjustments, notes=notes, source_availability=availability,
)
snapshot = load_review_pack(manifest)
report = snapshot.report
print(report["summary"])
```

`raw_files` 逐项给出 `(文件名, Raw 包对象)`，文件名以 `.json` 结尾且不含目录。原披露来源 ID、判断、附注和公开时间依据各传一个列表，核定为空时显式传 `[]`。工具保留 Raw 主体原字段，配套候选只取主体 ID 和名称。在 `orch/workpapers/` 新目录生成 `Raw/`、`Normalize.json`、`读取附注.json`，按写出字节绑定哈希，最后写 `清单.json`。失败时保留已写文件，修正后另取新目录。禁止仅凭刷新哈希认定旧附注仍适用。

同一进程内连续核验本任务的不同批次时，传入上次快照 `snapshot = load_review_pack(next_manifest, previous=snapshot)`，按[候选快照查询](README.md#候选快照查询)取本批报告和记录。保留每批实际诊断，只有当前输入参与本批核验。

自行列出文件时，路径相对清单文件，使用实际主体 ID 和本批路径。

```json
{
  "manifest_version": "1",
  "subject_id": "entity_00000000-0000-4000-8000-000000000001",
  "files": [
    {"kind": "raw", "path": "candidates/source.json"},
    {"kind": "normalize", "path": "candidates/normalize.json"},
    {"kind": "reading_notes", "path": "candidates/reading_notes.json"}
  ]
}
```

Raw 含补充来源时，在清单顶层提供独立核定的 `reported_source_ids` 数组；省略表示全部所列 Raw 均属原披露，空数组表示仅补充集合。附注覆盖仅核对此范围，引用仍核对完整所列 Raw 快照；禁止从附注 `covered_sources` 反推该数组。此候选诊断输入不构成来源核定或入库批准。

每个文件可加实际 `sha256`、`record_count`、精确 `record_ids`；Raw 可加 `source_id`。省略某类文件时，输出明确列 `kinds_absent`，所列集合不自动等于任务完整范围。

文件项可加 `reference_pointers`，例如 `['/records/0/review_ref']`（JSON 中使用双引号），仅检查所列 RFC 6901 指针对应的非空路径／URL 字符串。`/`、`~` 在字段名中分别转义为 `~1`、`~0`；数组用实际下标，不支持通配符。默认相对路径以候选 JSON 所在目录为基准；既有明确使用其他基准的候选可加 `reference_base` 目录，其相对路径以清单目录为基准。不得为消除错误随意更换基准。报告在 `local_reference_checks` 保存检查范围、解析路径及锚点结果；远程 URL 不联网，未列字段不推断已检查，普通资料描述不声明为路径。此项是底稿机械检查参数，不改候选记录或批准状态。


```sh
.venv/bin/python -m src.research_tools.review_pack \
  --manifest orch/workpapers/TASK/review_inputs.json \
  --output orch/workpapers/TASK/review_checks.json
```

先读 stdout 摘要，再按 `diagnostics_by_code` 查看报告中的对应文件、记录及目标。`invalid_raw_dependencies` 按无效 Raw 文件汇总受阻的 Normalize 目标和来源检查；详细诊断仍完整保留。无效包中声明的 ID 只用于定位阻塞，不能查询为有效事实；修正该包后重新装载审核集合。工具读取一次输入字节，并复用 Raw v0.2.0、Normalize v0.2.0、读取附注 v0.1.0 的校验器；同次调用按完整内容复用结构检查，每次重新检查跨包身份，附注引用校验直接使用同批内存字节及哈希。旧版包返回不适用版本，执行者按现行协议重新核定，禁止仅修改版本号或猜 `fact_status`。

CLI 输出限定为本项目 `orch/workpapers/` 下的新文件。单个包不可读、哈希不符或结构错误均保留诊断，继续核显式清单中的其他文件。

`adjust` 与 `fact_status` 分开计数，`null` 与显式零分开；这些计数反映输入声明，不证明研究建议、六类审核分类或事实缺口成立。目标 ID、字面期间和单位一致不能代替计入关系、方向、税效、合计/组成重复调整以及完整提取清单的业务核验。财务勾稽、原件正反向、正文论证及实际图证回看继续由执行者完成。

## 巨潮响应诊断

将已保存响应与实际查询参数组成清单。`query` 保存共享请求 data；每页的 `pageNum` 写为 `pages[].page_num`，所有页共同的实际请求 `pageSize` 写为清单顶层 `page_size`。本清单各页须使用同一页大小，禁止在 `pages[]` 内另写 `page_size`：

```json
{
  "query": {
    "stock": "123456,explicit-org-id", "column": "szse", "plate": "sz",
    "seDate": "2024-01-01~2024-12-31", "tabName": "fulltext",
    "searchkey": "", "secid": "", "category": "", "trade": "",
    "sortName": "time", "sortType": "desc", "isHLtitle": "true"
  },
  "page_size": 30,
  "pages": [
    {"page_num": 1, "path": "page1.json"},
    {"page_num": 2, "path": "page2.json"}
  ]
}
```

每页可提供原响应的 `sha256`。代码和 orgId 均须由调用方核定，示例身份不能直接使用。

```sh
.venv/bin/python -m src.research_tools.cninfo \
  --manifest orch/workpapers/TASK/cninfo_pages.json \
  --output orch/workpapers/TASK/cninfo_diagnostics.json
```

工具保留全部原行，不静默删除重复或冲突公告，不发请求或自动翻页。`supplied_response_coverage_complete` 仅核对所给连续页、末页 `hasMore`、公告总数及 ID/主体字段；查询参数仍是调用方声明。空响应保留单独诊断，不能据此认定真实无披露。`totalpages` 原样保留，其语义不用于推断总页数。所列页不足时补取相应范围，保留原尝试。

## 退出码与复用

| 工具 | 0 | 1 | 2 |
| --- | --- | --- | --- |
| source_index | 索引/查询候选已生成，继续检查诊断与截断 | — | 输入、身份、解析或输出错误 |
| review_pack | 所选机械检查无诊断 | 已形成诊断报告，含单个包的读取/哈希/结构问题 | 清单解析、预期清单哈希或输出错误，未完成本次检查 |
| cninfo | 已形成报告且无诊断 | 已形成诊断，包括空响应 | 输入形态、哈希或输出错误 |

新输出采用不覆盖写入；重试选新路径，保留失败证据。复用索引和未变检查时核当前输入及工具身份；业务范围和判断由调用任务核定。展示载体复用已审核current并核其实际SHA；输入或规则变化先维护配置、重新生成候选并核变化影响，禁止用文件存在、数量相同或旧缺因代替。

验证入口：`.venv/bin/python -m unittest discover -s src/research_tools/tests -v`。
