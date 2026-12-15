# dayu-research

简体中文 | [English](README.en.md)

[贡献指南](CONTRIBUTING.md) · [安全问题反馈](SECURITY.md) · [自动化测试](.github/workflows/ci.yml)

## 简介

这是一套由 AI Agent 与使用者共同执行的投资研究流程，围绕公司披露资料完成下载、财务数据提取、研究调整、审核入库、业绩摘要、定性研究、电话会梳理及估值。项目提供执行协议、Python 工具、数据契约和示例配置；原始资料、研究数据、账户信息及本机配置由使用者在本地管理。

财务数据主链路为：

`官方披露 → 下载与核验 → Raw 提取／Normalize → 使用者审核批准 → 入库核查与发布 → 正式读取 → 计算与展示`

业绩摘要、公司定性分析、电话会季度总结与跨季度研究，可以按各自授权范围独立开展。它们优先复用适用的已发布财务数据，并按各自协议补取和核验必要原件；研究任务的补充数据不会自动变成正式入库数据。

当前状态：

- **财务数据展示协议尚未完成。** 已有计算和展示代码仍在开发、核验中。
- **Portfolio 管理协议尚未完成。** 当前文档描述目标流程，不代表全部组合功能已经实现或验收。
- **估值协议仅用于比较不同公司的相对贵贱，结论取决于使用者采用的估值假设。** 参与比较的公司都要按同一协议独立估值，再用各自的市场报价测算买入后的回本时间。仅凭单家公司的估值与市场报价之间的差额，不能断定这只股票贵或便宜。Agent 可以针对各公司提出增长、投入、现金流和股本等假设，由使用者审视并取舍。假设改变，相对贵贱的排序也可能反转。预测须与财报事实分开标识。

完整流程和衔接见[协议导航](handbook/README.md)。执行前先阅读 [AGENTS.md](AGENTS.md)，明确公司、期间、信息截止、授权环节和本轮交付终点。程序完成不等于财务审核、使用者批准或研究结论已成立。

## 安装

### 1. 下载并安装

需要 Python 3.11 或以上和 `curl`。当前验证版本为 Python 3.11.15。在希望存放项目的父目录中执行对应命令。以下地址在 [noho/dayu-research](https://github.com/noho/dayu-research) 的 `main` 分支公开后生效。

**macOS / Linux**

```sh
installer=$(curl -fsSL https://raw.githubusercontent.com/noho/dayu-research/main/src/install.py) && test -n "$installer" && python3 -I -c "$installer"
```

**Windows PowerShell**

```powershell
$installer = New-TemporaryFile -ErrorAction Stop
try {
    curl.exe -fsSL https://raw.githubusercontent.com/noho/dayu-research/main/src/install.py -o $installer.FullName
    if ($LASTEXITCODE -ne 0 -or (Get-Item $installer.FullName).Length -eq 0) { throw "Download failed" }
    py -3 -I $installer.FullName
    if ($LASTEXITCODE -ne 0) { throw "Installation failed" }
} finally {
    Remove-Item -LiteralPath $installer.FullName
}
```

命令直接运行[安装脚本](src/install.py)，只在信任该来源时使用。脚本下载 `main` 源码压缩包，在新的 `dayu-research` 目录创建 `.venv`，安装平台依赖并检查环境。已有同名文件或目录时停止。安装完成后进入 `dayu-research`，让 Agent 读取 [AGENTS.md](AGENTS.md)。Windows 部分功能仍有限制。

默认会尝试安装缺少的 FFmpeg、Tesseract、OCR 语言包和 Playwright Chromium。Apple Silicon Mac 还会安装 MLX 语音识别依赖。系统安装可能需要管理员权限。若只想安装平台 Python 清单并检查环境，在 `python3` 或 `py` 所在行末尾追加 `--skip-optional`。安装过程不下载 ASR 权重，也不启动服务。

<details>
<summary>手动安装或从已有源码安装</summary>

进入已下载的项目根目录，选择与实际系统对应的一组命令。

macOS：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
```

Linux：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-linux.txt
```

Windows PowerShell：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
```

平台清单的实际范围见下文“依赖”。Windows 安装清单不代表全项目已经支持原生 Windows。

</details>

### 2. 按需创建本机配置

运行[离线命令行示例](src/EXAMPLES.md)无需填写配置。首次写入时，工具或 Agent 按需创建相应目录。以下本机文件均由 Git 忽略。

- 首次访问 SEC 时，下载工具从[空白模板](config/setting.sample.json)创建缺失的 `config/setting.json`。请填写有效的 `SEC_USER_AGENT` 后重试。仅在需要注册 webcast 时填写登记资料。
- 自选股票新闻和公司公开活动资料收集均按[公司登记](schemas/company-registry/README.md)选取主体。执行[财报下载](handbook/财报下载.md)协议后，Agent 会自动创建或更新公司登记。新登记的公司默认纳入这两项任务。需要停用时按[停用设置](schemas/watchlist/v0.1.0/README.md)填写本机 `config/watchlist.json`，例如 `{"disabled":["示例公司"]}`。[样例](config/watchlist.sample.json)与缺省设置均不排除任何公司。已有公司登记后，可用 `.venv/bin/python -m src.tasks.company_scope` 只读预览。
- 启用默认调度后，[财报到期下载](config/schedule/tasks/财报到期下载.md)每天北京时间 06:00 核对财报披露计划，同时独立核查全部登记公司的[年度股东大会及临时股东大会](handbook/财报下载.md#年度股东大会与临时股东大会)。会议资料按场归入公司目录下的 `公司治理/`。公开活动任务只移交这两类会议的线索。停用设置不影响财报到期下载。
- 新闻可另按[来源表示例](src/tasks/watchlist_news/sources.sample.json)维护同目录的本机 `sources.json`。没有来源表时按登记名检索，官方入口待核实。
- iMessage 默认关闭。需要时在 macOS 上按[通知示例](config/schedule/news_notifications.sample.json)创建 `config/schedule/news_notifications.json` 并显式启用。请勿将收件号码写入文件。

### 3. 按需启用工具和协议

按下文“依赖”一节准备任务需要的系统工具、浏览器及模型。Agent 先读取 `AGENTS.md` 和所选协议，再按明确范围执行；安装依赖本身不启动研究、巡查或调度。

可让 Agent 按[投研网站建设与维护](handbook/投研网站建设与维护.md)搭建或接管本机工作台（目前仅支持 macOS）。首次登录和日常操作见[投研网站](#投研网站)。

## 快速上手示例

> 执行 `handbook/财报下载.md` 协议，公司：xxx

> 执行 `handbook/财务数据提取.md` 协议，公司：xxx，完成后交我审核

> 执行 `handbook/业绩摘要.md` 协议，公司：xxx

> 执行 `handbook/公司定性分析.md` 协议，公司：xxx

> 执行 `handbook/财报电话会议.md` 协议，公司：xxx

> 执行 `handbook/电话会跨季度脉络.md` 协议，公司：xxx

> 执行 `handbook/估值.md` 协议，公司：xxx，采用我提供的估值假设：\
> 。。。

> 按 `handbook/财报下载.md` 协议的适用部分，下载《哈佛商业评论》HBR IdeaCast 对张忠谋的专访。

> 执行 `handbook/活动双语译稿与网页.md` 协议，为 AXP 在高盛金融服务大会上的发言制作双语译稿和本地网页。

本例可在 WorkBuddy 中执行。如需将报告发布为网页应用，请先核对[第三方材料的使用和分发权限](#许可证范围)。

> 执行 `handbook/投研网站建设与维护.md` 协议，在这台 Mac 上安装并启动投研工作台，仅限本机访问。验证后告诉我登录地址。

## 投研网站

投研工作台让你在浏览器中跟踪公司、阅读本机研究成果、发起任务并核对交付物。

以跟进一季财报为例，先在“财报日历”展开“披露依据”，核对财季和公告日期。财报发布后，在“股票列表”找到公司，点“下载财报”。到“执行记录”确认已取得所需材料，再按需发起电话会梳理或财务数据提取。提取结果先交你审核，明确批准版本和范围后才能入库。

### 日常使用

在 Mac 上按[网站说明](src/website/README.md)初始化账号并启动服务，默认从 `http://127.0.0.1:8765` 登录。首次使用时，可让 Agent 为第一家公司[下载财报](handbook/财报下载.md)，下载流程会自动登记公司。以后新增公司或更新报告，刷新页面即可。

[样例配置](config/website.sample.json)仅允许本机访问，执行模型的 `provider`、调度线程和 socket 默认为 `null`。阅读已有新闻、研报和财报日历无需配置执行模型。要启用网页执行、调度连接或局域网访问，请修改本机 `config/website.json`，按网站说明重新冻结配置并重启受影响的服务。

| 你想做什么 | 在工作台怎么操作 |
| --- | --- |
| 跟踪公司 | 在“股票列表”搜索公司或证券。新登记公司默认纳入新闻和公开活动资料收集。停用或重新启用从下一轮生效，不影响财报下载。 |
| 查阅资料 | 在“自选股新闻”按日期阅读，在“研究报告”查业绩摘要、定性分析和估值。点股票行的“查看电话会梳理”阅读跨季度脉络，沿正文链接打开季度总结。 |
| 核对财报日期 | “财报日历”按公司和实际财季汇总发布日期。展开“披露依据”可核对公告、来源和待确认的日期。 |
| 发起研究 | 股票行可选“下载财报”“译稿与季度总结”或“梳理跨季度脉络”。点“执行协议”还可选择财务数据提取或公司定性分析。你填写的要求优先，未填的期间和范围由所选协议决定。 |
| 查看公司活动 | 在“公司活动”核对公开活动和股东大会的资料，选择场次制作或阅读双语网页。 |
| 跟进任务 | 在“执行记录”点“查看”，检查输入、结果和日志，核对交付物及待审核事项。需要补充资料时，可在原记录中点“补充 / 继续”。 |
| 管理定时任务 | 在“调度任务”查看、增删改任务或选择“立即执行”。请求由[常驻调度 Agent](handbook/schedudle.md)处理。手动请求受理后，到调度记录核对进度和结果。 |

### 从公司活动制作双语网页

启用[默认调度](config/schedule/crontab)后，调度 Agent 每日安排[公开活动资料收集](config/schedule/tasks/公司公开活动资料收集.md)和[财报到期下载](config/schedule/tasks/财报到期下载.md)。后者负责年度股东大会和临时股东大会。两份清单都能在工作台的“公司活动”页查看。

```text
调度 Agent 每日收集
    ├── 公开活动 → output/公司公开活动资料.json
    └── 股东大会 → output/股东大会.json
    ↓
工作台“公司活动” → 选择场次 → 提交任务
    ↓
执行《活动双语译稿与网页》→ 翻译、核验、生成 HTML、准备可用录音
    ↓
更新 output/web/public-events/index.html → 整站验收
    ↓
另行授权部署 Agent 发布静态站
    ├── WorkBuddy
    └── ChatGPT Sites
```

1. **选篇**。搜索公司，按活动类型和网页状态筛选。展开“场次 / 资料”下的资料清单查看原稿、录音和限制。“同版”可直接阅读，“待核”会说明缺口。
2. **制作**。勾选缺篇或旧版，也可点“选择当前缺篇”。点“制作所选”，核对弹窗列出的全部场次，按需补充要求后提交。可在“执行记录”跟进[活动双语译稿与网页](handbook/活动双语译稿与网页.md#从累计清单选篇)的执行结果。
3. **阅读**。刷新“公司活动”，点“阅读”或“双语报告库”。首页按公开活动、年度股东大会、临时股东大会分类，只统计已生成的网页。单篇支持搜索和语言切换，有配对录音的可从已定位段回听。

对外发布前先核对[第三方材料的分发权限](#许可证范围)。选择 WorkBuddy 或 ChatGPT Sites，将已验收的 `output/web/public-events/` 整个目录交给部署 Agent。工作台、账号和本机配置留在本地。

## 依赖

### 环境检查

在项目根目录运行 `.venv/bin/python -m src.check_environment` 只检查环境。追加 `--install-missing` 可重试一键安装中的自动补装步骤，再检查结果。Windows 使用 `.\.venv\Scripts\python.exe`。

- 系统工具使用已有的 macOS Homebrew、Linux `apt-get` 或 `dnf`、Windows WinGet。Linux 非 root 用户可能收到 `sudo` 提示。Windows 安装后可能需要重开终端。包管理器不可用、缺少权限或下载失败时，按检查结果手动补齐。
- OCR 缺少任一语言时，从 Tesseract 官方仓库下载固定版本的英文、简体中文和繁体中文数据，校验 SHA-256 后将整套放入 `.venv/share/dayu-tessdata`，支持混合识别。已有系统数据保持原样。自定义了 `TESSDATA_PREFIX` 的用户需自行维护该目录。
- 基础 Python 依赖冲突或索引入口启动失败会返回非零状态。`[optional]` 标明仍缺少的可选能力。通过检查不保证实际推理、浏览器启动或 OCR 识别效果。

模型目录由使用者指定。要检查本地 Whisper 和 Qwen 模型文件，在检查命令后追加 `--whisper-dir "/实际路径/whisper" --qwen-dir "/实际路径/qwen"`。未提供的目录标为 `[not checked]`。文件检查不加载权重，实际识别效果需另外验证。

### Python 依赖清单

| 清单 | 用途 |
| --- | --- |
| [requirements.txt](requirements.txt) | 公共 Python 依赖：数据契约校验、HTML/XML/PDF 与文稿处理、浏览器自动化及本地网站等。 |
| [requirements-macos.txt](requirements-macos.txt) | 公共依赖及 macOS 可选的 Apple Vision OCR 依赖。 |
| [requirements-linux.txt](requirements-linux.txt) | 复用公共依赖，ASR 后端需自行接入。 |
| [requirements-windows.txt](requirements-windows.txt) | 当前复用公共依赖；含 Unix 文件锁的任务入口仍有移植缺口。 |
| [requirements-asr-mlx.txt](requirements-asr-mlx.txt) | Apple Silicon／macOS 可选的 MLX ASR 依赖，不随公共清单安装。 |

### 系统工具与模型

| 组件 | 使用场景及准备要求 |
| --- | --- |
| FFmpeg 与 ffprobe | 音视频读取、音轨选择、压缩、裁剪及 ASR 前处理；须安装并加入当前环境的 PATH。 |
| Tesseract 与语言包 | 默认 OCR 工具，用于识别财报扫描页、截图和图片表格中的文字。已有文字层的 PDF 可直接提取。默认检查英文 `eng`、简体中文 `chi_sim` 和繁体中文 `chi_tra`。 |
| Playwright 浏览器 | HTML 图证、页面读取及文稿预览；需要与当前 Playwright 安装配套的浏览器。使用 Chromium 时可运行下方命令。 |
| ASR 模型权重 | 仓库不含权重。使用[内置 MLX 示例](src/research_tools/AUDIO.md#本地模型识别)的目录、模型 ID 和固定版本时，首次转录会按需从 Hugging Face 下载对应模型，两路合计约 5.6 GB。已有目录不会覆盖。自定义模型需自行准备，设置 `HF_HUB_OFFLINE=1` 可禁止下载。 |
| 字体 | 文稿或中英双语 PDF 导出需要覆盖实际文字的可用字体；字体不随仓库提供，分发权由所用字体许可证决定。 |
| Agent 与外部服务 | 执行研究需要具备文件、命令、浏览器等相应工具权限的 Agent 环境；模型服务、账号及数据服务由使用者配置。 |

按需安装 Chromium：

```sh
.venv/bin/python -m playwright install chromium
```

### 平台条件与当前限制

- **ASR：** 编排通过 `ASRRuntime` 接口及 CLI 的 `--runtime` 显式选择适配器。当前内置实现使用 MLX Whisper／Qwen，依赖 Apple Silicon、macOS 及可访问 Metal 的推理环境；CPU／CUDA 实际推理后端尚未实现或验证。其他环境需要接入符合接口与回执契约的实际运行实现。详见[音视频与转录说明](src/research_tools/AUDIO.md)。需要在适用的 Mac 上手动补装时运行

  ```sh
  .venv/bin/python -m pip install -r requirements-asr-mlx.txt
  ```

- **OCR：** 默认使用跨平台 Tesseract；Apple Vision 是显式选择的 macOS 可选引擎。Linux／Windows 分支已做模拟测试，尚未进行这两个系统的实机验收。
- **iMessage：** 为 macOS 可选通知能力，依赖使用者已核定的本机接口和权限。非 macOS 环境在发送前返回不可用；研究和产物交付可在关闭通知的情况下继续。
- **巡查通信：** 协议中的 Codex 通信为可选适配。现有巡查工具实现的是 Codex App Server／CLI 入口；其他环境需核定其实际通信与提醒能力。现有调度及网站执行集成仍有 Codex 运行依赖。
- **网站与文件锁：** 当前网站正式启动依赖 macOS Seatbelt；多个任务使用 Unix `fcntl.flock`。网站跨平台和全项目 Windows 文件锁移植尚未完成。

文档中 `.venv/bin/python` 是 macOS／Linux 路径；Windows 上按实际虚拟环境替换为 `.\.venv\Scripts\python.exe`。替换解释器路径不会消除上述平台差异。

### 许可证范围

项目原创协议和代码采用 [Apache License 2.0](LICENSE)，归属声明见 [NOTICE](NOTICE)。PDF 文本提取使用 pdfplumber／pdfminer.six，页面渲染使用 pypdfium2／PDFium；上游 MIT、BSD、Apache 等许可及源码入口见[第三方许可说明](THIRD_PARTY_NOTICES.md)。第三方组件保留各自的许可。

**网页样式来源**　投研工作台和公司活动双语报告库共用的初始视觉样式由生成式 AI 模型生成，后经项目贡献者调整和适配。

**第三方研究材料的版权归各自权利人所有。** 项目的 Apache 2.0 许可不授予使用者复制、翻译或分发财报、研报、电话会和访谈等第三方材料的权利。请根据来源条款和适用法律核实使用权限。对外分享报告或发布网页前，请逐项检查原文、译稿、图表及随网页复制的音视频，只分享有权分发的内容。

本仓库提供网站源码和安装工具。Agent 或使用者可按[网站说明](src/website/README.md)在本机生成运行版本。仓库不包含已部署的网站、账号或个人研究内容，也不提供托管投研服务。第三方依赖、模型和字体各自遵循其许可证或使用条款。

## 每个协议的介绍

下表是入口介绍；任务范围、默认值、审核和交付条件以具体协议为准。支持文档和模板不自动构成独立任务。

| 入口 | 用途与主要产物 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 项目通用规则：来源与 Raw data、计算审核、引用、授权、文件生命周期及执行登记。 |
| [投研总纲](handbook/投研总纲.md) | 研究共同准则：持续需求、竞争对收益的保护、增量投入回报，以及价值怎样归属于股东。 |
| [财报下载](handbook/财报下载.md) | 查找、下载和核验官方披露及电话会材料，保留原件、来源身份、覆盖范围和缺口。 |
| [财务数据提取](handbook/财务数据提取.md) | 从原件形成 Raw、Normalize 和读取附注候选及统一审核包；交审、批准、保存、核查和发布分别处理。 |
| [Normalize](handbook/Normalize.md) | 识别和论证研究调整，保留原披露数据，说明事项、税效、归属、期间及事实缺口，形成待审核的调整判断。 |
| [财务数据读取](handbook/财务数据读取.md) | 从已发布数据集合择源、转换期间和股份口径，应用适用的已批准调整，返回可追溯数值及限制。 |
| [财务衍生计算规则](handbook/财务衍生计算规则.md) | 共用指标公式和窗口计算规则，供读取、展示及组合层复用。 |
| [财务数据展示](handbook/财务数据展示.md) | 维护公司映射与调整适用性，计算、审核和保存当前衍生结果，再适配展示载体。**尚未完成。** |
| [业绩摘要](handbook/业绩摘要.md) | 分析单期财报的重要指标和比较，解释经营、现金、投入及股东后果，交付独立业绩报告。 |
| [公司定性分析](handbook/公司定性分析.md) | 根据业务机制、历史兑现和风险，检验公司持续现金创造能力及其变化，形成有证据的定性研究。 |
| [定性分析模板](handbook/定性分析模板.md) | 定性报告的结构、行业路由和内容开关，配合定性分析协议使用。 |
| [财报电话会议](handbook/财报电话会议.md) | 按财季整理适用的双语译稿与季度总结，区分官方文字、本地转录和研究归纳。 |
| [活动双语译稿与网页](handbook/活动双语译稿与网页.md) | 按场次制作投资者活动和媒体访谈的逐段对照稿，或将现有译稿加入本地网页报告库。 |
| [电话会跨季度脉络](handbook/电话会跨季度脉络.md) | 直接比较各期会议原文，追踪管理层说法、经营行动及结果，核定得到支持、弱化或仍待验证的判断。 |
| [估值](handbook/估值.md) | 把经营判断及使用者采用的估值假设落实为现金和股份路径，形成估值、回本比较及后续复盘；预测与历史事实分开。 |
| [Portfolio 管理](handbook/portfolio管理.md) | 目标是消费财务与估值成果、只读账户和行情，维护七视图、组合归属及使用者选择。**尚未完成；不授权交易。** |
| [定时运行](handbook/schedudle.md) | 管理定时和手动触发、任务派发、运行账本、恢复及父端交付；业务规则留在具体任务定义。 |
| [巡查与指导](handbook/巡查与指导.md) | 协调已授权任务，核对执行行为、证据、节点交付和队列接续；巡查不代替数据审核或使用者批准。 |
| [投研网站建设与维护](handbook/投研网站建设与维护.md) | 从源码搭建本机工作台，接管已有安装，按授权开发、诊断、部署及验收。 |
| [协议全面审查](handbook/协议全面审查.md) | 固定协议版本，核对逐文件覆盖、调用关系与执行场景，记录问题并按授权维护。 |

调度任务定义还包括[财报到期下载](config/schedule/tasks/财报到期下载.md)、[自选股票新闻](config/schedule/tasks/自选股票新闻.md)和[公司公开活动资料收集](config/schedule/tasks/公司公开活动资料收集.md)。工程工具与实际能力见[工具工作流](src/research_tools/WORKFLOW.md)及[数据契约索引](schemas/README.md)。

## 投资研究免责声明

本项目及其示例和生成结果仅供研究与学习，不构成个性化投资建议、证券买卖推荐或收益承诺。资料可能过时或不完整，Agent、OCR、语音转写及计算程序都可能出错。请将关键数字和引文与原始披露逐项核对，并独立评估估值假设及其变化对结论的影响。

投资可能损失本金。请结合自身财务状况、投资目标与风险承受能力独立决策，必要时咨询具备相应资质的专业人士。
