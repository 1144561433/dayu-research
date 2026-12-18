# dayu-research

简体中文 | [English](README.en.md)

[安装](#安装) · [快速上手示例](#快速上手示例) · [投研网站](#投研网站) · [本机配置](#本机配置) · [依赖](#依赖)

## 简介

用 Agent 做投研，在本机网站看结果。选一家公司，让 Agent 下载财报、整理电话会、分析业绩。你可以在浏览器里读报告、对照管理层历次表态，或打开原始披露核对数字。

安装完成后，按[快速上手示例](#快速上手示例)生成第一份报告。如果你刚用 Git 克隆了项目，先让 Agent [检查环境](#方法二用-git-克隆)。[投研网站](#投研网站)目前仅支持 macOS。你也可以直接打开 Agent 交付的本地文件。

做第一份业绩摘要只需准备相关披露。要持续比较多期数据，再让 Agent 提取财务数据、列出调整项，交你审核。你明确批准版本和范围后，Agent 才能入库、核查和发布。后续研究可以复用已发布的数据。

**估值协议仅用于比较不同公司的相对贵贱，结论取决于你采用的估值假设。** 对每家公司执行同一协议，分别确认增长、投入、现金流和股本假设，独立估值后再用各自的市场报价测算回本时间。单家公司的估值与报价之差无法说明它贵或便宜。改变假设可能让排序反转。

财务数据展示和 Portfolio 管理协议尚未完成。完整流程见[协议导航](handbook/README.md)。

## 安装

准备 Python 3.11 或以上版本（已验证 3.11.15）。下面两种方式任选一种。已经有项目目录的用户，直接用 Agent 打开该目录，按[方法二](#方法二用-git-克隆)检查环境。

### 方法一：运行安装脚本

在希望存放项目的父目录中运行对应命令。命令用 `curl` 下载并运行[安装脚本](src/install.py)，请先确认信任来源。脚本下载 [noho/dayu-research](https://github.com/noho/dayu-research) 的 `main` 分支压缩包，在新目录 `dayu-research` 中创建 `.venv`、安装依赖并检查环境。如果目标已存在，脚本会停止。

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

安装完成后，用 Agent 打开 `dayu-research`，进入[快速上手示例](#快速上手示例)。脚本会尝试补装 FFmpeg、Tesseract、OCR 语言包、Playwright Chromium 以及适用于 Apple Silicon Mac 的 MLX 语音识别依赖，可能需要管理员权限。只想安装平台 Python 依赖并检查环境时，在调用 `python3` 或 `py` 的行末加 `--skip-optional`。安装不会下载语音模型权重或启动网站。

### 方法二：用 Git 克隆

```sh
git clone https://github.com/noho/dayu-research.git
cd dayu-research
```

用 Agent 打开这个目录，把下面的指令发给它。

```text
阅读 AGENTS.md 和 README 的安装说明。检查当前系统和 Python 版本，按本机平台在项目根目录创建或复用 .venv，安装对应清单中的依赖，用该虚拟环境运行 python -m src.check_environment。告诉我下载财报和阅读报告还缺什么。
```

<details>
<summary>自行安装 Python 依赖并检查环境</summary>

**macOS**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python -m src.check_environment
```

**Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-linux.txt
.venv/bin/python -m src.check_environment
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
.\.venv\Scripts\python.exe -m src.check_environment
```

</details>

环境检查后，按需补齐[依赖](#依赖)。Windows 上部分任务仍受文件锁限制。

## 快速上手示例

用能读写本地文件、运行命令和访问披露网站的 Agent 打开项目根目录，也就是包含 [AGENTS.md](AGENTS.md) 的文件夹。让 Agent 先读这份文件，再按所选协议执行。将 `xxx` 换成同一家公司的名称或证券代码，逐条发送下面的指令。

**1. 登记公司并下载财报**

```text
执行 handbook/财报下载.md 协议，公司：xxx，只下载最新一个已披露财季的财报、业绩公告和电话会资料。
```

登记公司的唯一途径是执行[财报下载协议](handbook/财报下载.md)。Agent 会在下载时自动登记公司，把原件保存在 `1财报/`。每新增一家公司，都执行一次这条指令。

第一次建议保留财季限制。单独运行下载协议时，如果省略期间，默认下载范围覆盖截止日所在财年及此前 14 个财年。如果下载时提示缺少 SEC 身份信息，按[本机配置](#本机配置)填写后再继续。

**2. 生成第一份业绩摘要**

```text
执行 handbook/业绩摘要.md 协议，公司：xxx，分析最新一季财报。告诉我收入和经营现金流为什么变化，并给我报告路径。
```

拿到报告后，先选一个关键数字，沿报告中的引用回到财报核对。默认报告在 `output/report/<TICKER>/`，`<TICKER>` 是证券代码。如果你用的是 Mac，接着在同一项目里让 Agent 搭建网站，就能在浏览器里读这份报告。

## 投研网站

```text
执行 handbook/投研网站建设与维护.md 协议，在这台 Mac 上安装并启动投研工作台，仅限本机访问。验证后告诉我登录地址。
```

把上面的指令发给 Agent。首次安装时，按提示在本机终端设置密码，别把密码发到聊天里。在浏览器打开 Agent 返回的地址（默认 `http://127.0.0.1:8765`），使用账号 `user` 和刚设置的密码[登录](src/website/README.md#访问与登录)。

1. 打开**股票列表**，按名称或证券代码找到刚登记的公司。如果你先搭建了网站，请让 Agent 执行[财报下载协议](handbook/财报下载.md)登记公司，再刷新页面。“股票列表”和 `config/watchlist.json` 都不能新增公司。
2. 打开**研究报告**，找到这家公司的业绩摘要。以后让 Agent 在同一项目里生成新报告，交付后刷新页面即可。
3. 想追问某个变化，把问题交给 Agent。比如，读完业绩摘要后，可以继续发这条指令。

```text
执行 handbook/财报电话会议.md 协议，公司：xxx，整理同一财季的电话会，重点说明管理层怎样解释经营现金流的变化。
```

### 在哪里看结果

| 想看什么 | 在网站上怎么找 |
| --- | --- |
| 业绩摘要、公司定性分析和估值 | 打开“研究报告”，按公司和期间查找。 |
| 管理层历次表态 | 让 Agent 完成[电话会跨季度脉络](#电话会跨季度脉络)后，在“股票列表”点“查看电话会梳理”，沿正文链接打开各季度总结。 |
| 下一次财报日期 | 在“财报日历”找到公司和财季，展开“披露依据”核对公告来源和待确认日期。 |
| 新闻和活动 | 在“自选股新闻”按日期阅读，在“公司活动”选择场次，查看原稿、录音或双语网页。需要持续收集资料时，启用[定时运行](#定时运行)。 |

### 从网页发起任务

[样例配置](config/website.sample.json)默认只允许本机访问。看报告无需配置执行模型。要在网页上发起研究或管理调度，请让 Agent 按[网站说明](src/website/README.md)配置本机 `config/website.json` 中的执行模型或调度连接，更新配置快照并重启相关服务。

- 在“股票列表”选择“下载财报”“译稿与季度总结”或“梳理跨季度脉络”。点“执行协议”还能选择财务数据提取或公司定性分析。在“执行记录”点“查看”核对结果，点“补充 / 继续”追加要求。
- 在“公司活动”勾选缺篇或旧版，点“制作所选”，核对场次后提交[双语网页任务](handbook/活动双语译稿与网页.md#从累计清单选篇)。完成后刷新页面，点“阅读”或“双语报告库”。有配对录音时，可以从译稿跳转回听。
- 在“调度任务”管理任务或点“立即执行”。由[常驻调度 Agent](handbook/schedudle.md)处理请求，进度和结果见调度记录。

如果要通过 WorkBuddy 或 ChatGPT Sites 发布双语网页，先核对[第三方材料的分发权限](#许可证范围)。另行授权部署 Agent 只发布已验收的 `output/web/public-events/` 目录。工作台、账号和本机配置留在本地。

## [财报下载](handbook/财报下载.md)

```text
执行 handbook/财报下载.md 协议，公司：xxx，补齐最近四个财季的财报、业绩公告和电话会资料，列出还缺哪些材料。
```

```text
按 handbook/财报下载.md 协议的适用部分，下载《哈佛商业评论》HBR IdeaCast 对张忠谋的专访。
```

## [业绩摘要](handbook/业绩摘要.md)

```text
执行 handbook/业绩摘要.md 协议，公司：xxx，分析最新一季财报，重点解释收入和经营现金流的变化。
```

## [财报电话会议](handbook/财报电话会议.md)

```text
执行 handbook/财报电话会议.md 协议，公司：xxx，整理最新一季的财报电话会，交付中英对照稿和季度总结。
```

## [电话会跨季度脉络](handbook/电话会跨季度脉络.md)

```text
执行 handbook/电话会跨季度脉络.md 协议，公司：xxx，对照最近四季电话会，追踪管理层对库存的判断、采取的行动和实际结果。
```

## [活动双语译稿与网页](handbook/活动双语译稿与网页.md)

```text
执行 handbook/活动双语译稿与网页.md 协议，公司：xxx，活动名称：xxx，活动日期：xxxx-xx-xx。制作中英对照稿和本地网页，给我单篇链接，暂不对外发布。
```

```text
执行 handbook/活动双语译稿与网页.md 协议，为 AXP 在高盛金融服务大会上的发言制作双语译稿和本地网页。
```

## [投研总纲](handbook/投研总纲.md)

```text
先读 handbook/投研总纲.md，再执行 handbook/公司定性分析.md 协议，公司：xxx，按总纲的四个问题逐项给出判断和依据。
```

## [公司定性分析](handbook/公司定性分析.md)

```text
执行 handbook/公司定性分析.md 协议，公司：xxx，重点分析客户为什么持续购买、公司如何应对竞争，以及新增投入能带来多少现金回报。
```

## [定性分析模板](handbook/定性分析模板.md)

```text
执行 handbook/公司定性分析.md 协议，公司：xxx。按 handbook/定性分析模板.md 组织报告，选用适合这家公司业务的分析项目，并列出后续观察清单。
```

## [财务数据提取](handbook/财务数据提取.md)

```text
执行 handbook/财务数据提取.md 协议，公司：xxx，期间：2023 至 2025 财年。完成后把统一审核包交我审核，暂不入库。
```

## [Normalize](handbook/Normalize.md)

```text
执行 handbook/Normalize.md 协议，公司：xxx，期间：2025 财年。核查是否有资产处置收益。如有，说明是否需要剔除及其对归母净利润的税后影响，交我审核。
```

## [财务数据读取](handbook/财务数据读取.md)

```text
执行 handbook/财务数据读取.md 协议，公司：xxx，从已发布数据中读取最近八个季度的单季收入和归母净利润，注明单位、来源和重列情况。如果缺少已发布数据，先列出缺口。
```

## [财务衍生计算规则](handbook/财务衍生计算规则.md)

```text
执行 handbook/财务数据读取.md 协议，公司：xxx，按 handbook/财务衍生计算规则.md 计算截至 2025 财年末的过去十二个月收入及同比增速，列出计算过程。如果缺少已发布数据，先列出缺口。
```

## [财务数据展示](handbook/财务数据展示.md)

```text
执行 handbook/财务数据展示.md 协议，公司：xxx，用 HTML 按季度并排展示 2025 财年的原报净利润和调整后净利润，标明调整依据。如果缺少已发布数据，先列出缺口。
```

## [估值](handbook/估值.md)

```text
分别执行 handbook/估值.md 协议，公司：xxx 和 yyy。先让我确认两家公司的估值假设，再分别估值。固定估值后，按各自的市场报价比较回本年数。
```

## [Portfolio 管理](handbook/portfolio管理.md)

```text
执行 handbook/portfolio管理.md 协议，使用我提供的持仓和目标仓位，在 Excel 中列出实际仓位与目标仓位的差额。缺少必要输入时先告诉我。只读账户，不执行交易。
```

## [定时运行](handbook/schedudle.md)

```text
阅读并执行 handbook/schedudle.md 协议，严格遵循 AGENTS.md。按 config/schedule/crontab 启动定时调度。
```

## [巡查与指导](handbook/巡查与指导.md)

```text
执行 handbook/巡查与指导.md 协议，仅巡查正在进行的财务数据提取任务，汇报进度、遇到的阻碍和需要我裁决的事项。
```

## [投研网站建设与维护](handbook/投研网站建设与维护.md)

```text
执行 handbook/投研网站建设与维护.md 协议，接管这台 Mac 上已有的投研工作台，检查当前版本和服务状态，告诉我登录地址。
```

## [协议全面审查](handbook/协议全面审查.md)

```text
执行 handbook/协议全面审查.md 协议，审查 handbook/ 下的全部协议，列出问题、影响和修改建议，暂不修改文件。
```

## 本机配置

只在用到相应功能时设置。Agent 会在首次写入时按需创建目录，下面的本机配置文件均由 Git 忽略。想先试用工具，可以运行无需配置的[离线命令行示例](src/EXAMPLES.md)。

### 下载 SEC 财报或参加网络直播

首次访问 SEC 时，下载工具会用[空白模板](config/setting.sample.json)创建缺失的 `config/setting.json`。在本机填写有效的 `SEC_USER_AGENT`，再让 Agent 继续下载。只有需要注册网络直播时才填写注册资料。

### 调整跟踪的公司

[新登记的公司](schemas/company-registry/README.md)默认纳入[自选股票新闻](config/schedule/tasks/自选股票新闻.md)和[公开活动资料收集](config/schedule/tasks/公司公开活动资料收集.md)。在网站“股票列表”点“停用”即可暂停这两项任务对该公司的跟踪。切换到“已停用”可恢复。变更从下一轮生效，财报下载不受影响。

不用网站时，按[停用设置](schemas/watchlist/v0.1.0/README.md)在本机 `config/watchlist.json` 填入登记名，例如 `{"disabled":["示例公司"]}`。移除该登记名即可恢复。[样例](config/watchlist.sample.json)与默认设置均不排除任何公司。已有登记后，可运行 `.venv/bin/python -m src.tasks.company_scope` 预览当前范围。

### 定时跟进财报和新闻

启用[默认调度](config/schedule/crontab)后，[财报到期下载](config/schedule/tasks/财报到期下载.md)每天北京时间 06:00 核对披露计划，并独立核查全部登记公司的[年度股东大会和临时股东大会](handbook/财报下载.md#年度股东大会与临时股东大会)。会议资料按场保存在公司目录的 `公司治理/` 下。公开活动任务只移交这两类会议的线索。

要指定新闻来源，按[来源表示例](src/tasks/watchlist_news/sources.sample.json)在同目录创建 `sources.json`。没有来源表时，Agent 按登记名检索，官方入口仍需核实。要接收 iMessage 通知，在 macOS 上按[通知示例](config/schedule/news_notifications.sample.json)创建 `config/schedule/news_notifications.json` 并显式启用。默认关闭，请勿将收件号码写入文件。

## 依赖

先让 Agent 检查这次任务用到的工具。遇到扫描件时需要 OCR，处理电话会录音时可能需要语音识别（ASR）。

```text
用项目虚拟环境运行 python -m src.check_environment。根据这次任务，告诉我哪些依赖需要补装，哪些可以跳过。
```

### 环境检查

在项目根目录运行 `.venv/bin/python -m src.check_environment` 只检查环境。追加 `--install-missing` 可重试一键安装中的自动补装步骤，再检查结果。Windows 使用 `.\.venv\Scripts\python.exe`。

- 系统工具使用已有的 macOS Homebrew、Linux `apt-get` 或 `dnf`、Windows WinGet。Linux 非 root 用户可能收到 `sudo` 提示。Windows 安装后可能需要重开终端。包管理器不可用、缺少权限或下载失败时，按检查结果手动补齐。
- OCR 缺少任一语言时，从 Tesseract 官方仓库下载固定版本的英文、简体中文和繁体中文数据，校验 SHA-256 后将整套放入 `.venv/share/dayu-tessdata`，支持混合识别。已有系统数据保持原样。自定义了 `TESSDATA_PREFIX` 的用户需自行维护该目录。
- 基础 Python 依赖冲突或索引入口启动失败会返回非零状态。`[optional]` 标明仍缺少的可选能力。通过检查不保证实际推理、浏览器启动或 OCR 识别效果。

模型目录由使用者指定。要检查本地 Whisper 和 Qwen 模型文件，在检查命令后追加 `--whisper-dir "/实际路径/whisper" --qwen-dir "/实际路径/qwen"`。未提供的目录标为 `[not checked]`。文件检查不加载权重，实际识别效果需另外验证。

### Python 依赖清单

| 清单 | 用途 |
| --- | --- |
| [requirements.txt](requirements.txt) | 用于校验数据契约、处理 HTML/XML/PDF 与文稿、自动操作浏览器和运行本地网站。 |
| [requirements-macos.txt](requirements-macos.txt) | 公共依赖及 macOS 可选的 Apple Vision OCR 依赖。 |
| [requirements-linux.txt](requirements-linux.txt) | 复用公共依赖，ASR 后端需自行接入。 |
| [requirements-windows.txt](requirements-windows.txt) | 当前复用公共依赖。含 Unix 文件锁的任务入口仍有移植缺口。 |
| [requirements-asr-mlx.txt](requirements-asr-mlx.txt) | Apple Silicon／macOS 可选的 MLX ASR 依赖，不随公共清单安装。 |

### 系统工具与模型

| 组件 | 使用场景及准备要求 |
| --- | --- |
| FFmpeg 与 ffprobe | 音视频读取、音轨选择、压缩、裁剪及 ASR 前处理。须安装并加入当前环境的 PATH。 |
| Tesseract 与语言包 | 默认 OCR 工具，用于识别财报扫描页、截图和图片表格中的文字。已有文字层的 PDF 可直接提取。默认检查英文 `eng`、简体中文 `chi_sim` 和繁体中文 `chi_tra`。 |
| Playwright 浏览器 | HTML 图证、页面读取及文稿预览。需要与当前 Playwright 安装配套的浏览器。使用 Chromium 时可运行下方命令。 |
| ASR 模型权重 | 仓库不含权重。使用[内置 MLX 示例](src/research_tools/AUDIO.md#本地模型识别)的目录、模型 ID 和固定版本时，首次转录会按需从 Hugging Face 下载对应模型，两路合计约 5.6 GB。已有目录不会覆盖。自定义模型需自行准备，设置 `HF_HUB_OFFLINE=1` 可禁止下载。 |
| 字体 | 文稿或中英双语 PDF 导出需要覆盖实际文字的可用字体。字体不随仓库提供，分发权由所用字体许可证决定。 |
| Agent 与外部服务 | 执行研究需要具备文件、命令、浏览器等相应工具权限的 Agent 环境。模型服务、账号及数据服务由使用者配置。 |

需要 Chromium 时运行以下命令。

```sh
.venv/bin/python -m playwright install chromium
```

### 平台条件与当前限制

- 转写录音时，内置的 **ASR** 使用 MLX Whisper／Qwen，需要一台能访问 Metal 的 Apple Silicon Mac。CPU／CUDA 推理后端尚未实现或验证。在其他环境中使用时，需自行适配转写后端，可请 Agent 协助实现 `ASRRuntime` 接口，再用 `--runtime` 选择适配器。详见[音视频与转录说明](src/research_tools/AUDIO.md)。需要在适用的 Mac 上手动补装时运行

  ```sh
  .venv/bin/python -m pip install -r requirements-asr-mlx.txt
  ```

- 识别扫描件时，**OCR** 默认使用跨平台 Tesseract。在 macOS 上也可以选择 Apple Vision。Linux／Windows 分支已做模拟测试，尚未进行这两个系统的实机验收。
- 只有 macOS 支持 **iMessage** 通知。启用前请核对本机接口和权限。关闭通知不影响研究和交付。
- 执行**巡查与指导**时，Codex 通信是可选项。现有工具支持 Codex App Server／CLI。如需在其他 Agent 中发送巡查消息和提醒，需自行移植相应的通信功能。
- **定时调度和网站执行任务**仍依赖 Codex。在其他 Agent 中使用这两项功能也需自行移植。
- 启动**投研网站**需要 macOS Seatbelt。多个研究任务依赖 Unix 文件锁 `fcntl.flock`，目前无法在原生 Windows 上运行。在其他平台使用这些功能需自行移植相应的沙箱或文件锁机制，可请 Agent 协助。

文档中 `.venv/bin/python` 是 macOS／Linux 路径。Windows 上按实际虚拟环境替换为 `.\.venv\Scripts\python.exe`。替换解释器路径不会消除上述平台差异。

## 参与项目

[贡献指南](CONTRIBUTING.md) · [安全问题反馈](SECURITY.md) · [自动化测试](.github/workflows/ci.yml) · [工具工作流](src/research_tools/WORKFLOW.md) · [数据契约索引](schemas/README.md)

### 开源贡献者

| 贡献者 | 贡献范围（截至 2026 年 12 月 18 日） |
| --- | --- |
| 大愚基金刘成岗 | 除下列几轮优化外的全部项目原创内容 |
| 小丰基金张小丰 | 创新药研究方法的几轮优化，涉及竞争优势分析和管线研究 |

## 许可证范围

项目原创协议和代码采用 [Apache License 2.0](LICENSE)，归属声明见 [NOTICE](NOTICE)。PDF 文本提取使用 pdfplumber／pdfminer.six，页面渲染使用 pypdfium2／PDFium。上游 MIT、BSD、Apache 等许可及源码入口见[第三方许可说明](THIRD_PARTY_NOTICES.md)。第三方组件保留各自的许可。

**网页样式来源**　投研工作台和公司活动双语报告库共用的初始视觉样式由生成式 AI 模型生成，后经项目贡献者调整和适配。

**第三方研究材料的版权归各自权利人所有。** 项目的 Apache 2.0 许可不授予使用者复制、翻译或分发财报、研报、电话会和访谈等第三方材料的权利。请根据来源条款和适用法律核实使用权限。对外分享报告或发布网页前，请逐项检查原文、译稿、图表及随网页复制的音视频，只分享有权分发的内容。

本仓库提供网站源码和安装工具。Agent 或使用者可按[网站说明](src/website/README.md)在本机生成运行版本。仓库不包含已部署的网站、账号或个人研究内容，也不提供托管投研服务。第三方依赖、模型和字体各自遵循其许可证或使用条款。

## 投资研究免责声明

本项目及其示例和生成结果仅供研究与学习，不构成个性化投资建议、证券买卖推荐或收益承诺。资料可能过时或不完整，Agent、OCR、语音转写及计算程序都可能出错。请将关键数字和引文与原始披露逐项核对，并独立评估估值假设及其变化对结论的影响。

投资可能损失本金。请结合自身财务状况、投资目标与风险承受能力独立决策，必要时咨询具备相应资质的专业人士。
