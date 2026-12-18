# dayu-research

[简体中文](README.md) | English

[Installation](#installation) · [Quick start](#quick-start-examples) · [Research website](#research-website) · [Local configuration](#local-configuration) · [Dependencies](#dependencies)

## Introduction

Ask an AI agent to research a company and read the results on a local website. Start with a quarterly filing, then ask the agent to summarize earnings or compare management’s comments across calls. Open the original disclosures to check the numbers.

After installation, follow the [quick start examples](#quick-start-examples) to generate your first report. If you just cloned the repository, ask the agent to [check your environment](#method-2-clone-with-git) first. The [research website](#research-website) currently runs only on macOS. You can also open the files your agent delivers directly.

You can get your first earnings summary from the relevant disclosures. To compare results over time, ask the agent to extract financial data and submit any adjustments for your review. Only after you approve the version and scope can the agent store, verify and publish the data for reuse in later research.

**Use the valuation protocol solely to compare the relative value of companies. The ranking depends on your assumptions.** Apply the same protocol to each company. Confirm assumptions about growth, investment, cash flow and share count, value each company independently, then use each market price to estimate the payback period. The gap between one company’s valuation and its share price alone cannot tell you whether it’s cheap or expensive. Changing the assumptions can reverse the ranking.

The financial data display and portfolio management protocols are still in development. The [protocol guide](handbook/README.md) and individual protocols are in Chinese.

## Installation

Use Python 3.11 or later (tested with 3.11.15). Choose one method below. If you already have the project, open its directory in your agent and check your environment as described in [Method 2](#method-2-clone-with-git).

### Method 1: Run the installer

Run the command for your platform from the parent directory where you want the project. These commands use `curl` to download and run the [installer](src/install.py). Check that you trust the source first. The installer downloads a ZIP of the `main` branch of [noho/dayu-research](https://github.com/noho/dayu-research), creates a virtual environment in a new `dayu-research` directory, installs dependencies and checks the environment. It stops if the directory already exists.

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

Open `dayu-research` in your agent and go to the [quick start examples](#quick-start-examples). The installer tries to add missing FFmpeg, Tesseract, OCR language data, Playwright Chromium and, on Apple Silicon Macs, MLX speech recognition dependencies. You may need administrator privileges. Append `--skip-optional` to the line that invokes `python3` or `py` to install only the platform Python requirements and run checks. Setup leaves speech model downloads and website startup for later.

### Method 2: Clone with Git

```sh
git clone https://github.com/noho/dayu-research.git
cd dayu-research
```

Open this directory in your agent and send the prompt below.

```text
Read AGENTS.md and the installation section of the README. Check my operating system and Python version. Create or reuse .venv in the project root, install the requirements for my platform and run python -m src.check_environment using that environment. Tell me what I still need to download filings and read reports.
```

<details>
<summary>Install Python dependencies and check the environment manually</summary>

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

Check [dependencies](#dependencies) for any missing tools. Some tasks still require Unix file locks and cannot run on native Windows.

## Quick start examples

Open the project root (the folder containing [AGENTS.md](AGENTS.md)) in an agent that can read and write local files, run commands and access disclosure websites. Ask it to read that file first and follow the protocol you name. Send these prompts one at a time, replacing `xxx` with the same company name or ticker in both.

**1. Register a company and download its filings**

```text
Follow handbook/财报下载.md for company xxx. Download only the financial reports, earnings releases and call materials for the latest reported quarter.
```

The only way to register a company is to run the [financial report download protocol](handbook/财报下载.md). The agent registers the company during the download and saves the originals under `1财报/`. Repeat this prompt for each new company.

Keep the quarter limit for your first run. Without a date range, a standalone download covers the fiscal year of the cutoff date and the preceding 14 fiscal years. If the downloader asks for SEC identification, complete the [local configuration](#local-configuration) and resume the download.

**2. Generate your first earnings summary**

```text
Follow handbook/业绩摘要.md for company xxx. Analyze the latest quarter, explain what drove changes in revenue and operating cash flow, and give me the report path.
```

Pick a key figure and follow the citation back to the filing to verify it. Reports go in `output/report/<TICKER>/` by default, where `<TICKER>` is the security’s trading symbol. On a Mac, ask your agent to set up the website in the same project so you can read the report in your browser.

## Research website

```text
Follow handbook/投研网站建设与维护.md to install and start the research workspace on this Mac. Restrict access to this machine and give me the login URL after verification.
```

Send the prompt above to your agent. When prompted during setup, set a password in a local terminal. Keep it out of chat. Open the URL the agent gives you (default `http://127.0.0.1:8765`) and [sign in](src/website/README.md#访问与登录) with the username `user` and your new password.

1. Open **Stocks** (股票列表) and look up the company by name or ticker. If you set up the website first, have your agent run the [financial report download protocol](handbook/财报下载.md) to register a company, then refresh. Neither **Stocks** nor `config/watchlist.json` can register a company.
2. Open **Research reports** (研究报告) and find the company’s earnings summary. Refresh this page when the agent delivers new reports in the same project.
3. Take your next question back to the agent. For example, after reading the summary, send this prompt.

```text
Follow handbook/财报电话会议.md for company xxx. Summarize the earnings call for the same quarter, focusing on how management explained the change in operating cash flow.
```

### Where to find results

| What you want to see | Where to look |
| --- | --- |
| Earnings summaries, qualitative research and valuations | Open **Research reports** (研究报告) and look for the company and period. |
| Changes in management’s comments | After the agent [compares calls across quarters](#earnings-calls-across-quarters), choose **查看电话会梳理** in **Stocks**. Follow the links to individual quarterly summaries. |
| Next earnings date | Find the company and quarter in **Earnings calendar** (财报日历). Expand **披露依据** to check the announcement and any unconfirmed dates. |
| News and events | Browse **Watchlist news** (自选股新闻) by date. Open a session in **Company events** (公司活动) to read transcripts, listen to recordings or view bilingual pages. Enable [scheduled execution](#scheduled-execution) for ongoing collection. |

### Start tasks from the website

The [sample configuration](config/website.sample.json) limits access to this computer. Reading reports requires no execution model. To start research or manage scheduled tasks from the website, ask the agent to follow the [website guide](src/website/README.md), configure the execution model or scheduler connection in `config/website.json`, rebuild the configuration snapshot and restart the affected services.

- In **Stocks**, choose **下载财报** to download filings, **译稿与季度总结** for a translated transcript and quarterly summary, or **梳理跨季度脉络** to compare calls. **执行协议** also offers data extraction and qualitative research. In **Execution history** (执行记录), choose **查看** to review results or **补充 / 继续** to add instructions.
- In **Company events**, select missing or outdated pages, choose **制作所选**, confirm the sessions and submit the [bilingual page task](handbook/活动双语译稿与网页.md#从累计清单选篇). Refresh the page when it finishes and choose **阅读** or **双语报告库**. Jump from a transcript to the matching recording when available.
- In **Scheduled tasks** (调度任务), manage tasks or choose **立即执行** to run one now. The [resident scheduler agent](handbook/schedudle.md) handles requests. Check the scheduler records for progress and results.

Before publishing bilingual pages through WorkBuddy or ChatGPT Sites, check [distribution rights for third-party materials](#licensing-scope). Separately authorize the deployment agent to publish only the verified `output/web/public-events/` directory. Keep the workspace, accounts and local configuration private.

## [Financial report downloads](handbook/财报下载.md)

```text
Follow handbook/财报下载.md for company xxx. Fill in missing financial reports, earnings releases and call materials for the last four quarters. List any missing materials.
```

```text
Follow the applicable steps in handbook/财报下载.md to download the HBR IdeaCast interview with Morris Chang.
```

## [Earnings summary](handbook/业绩摘要.md)

```text
Follow handbook/业绩摘要.md for company xxx. Summarize the latest quarter and explain what drove changes in revenue and operating cash flow.
```

## [Earnings calls](handbook/财报电话会议.md)

```text
Follow handbook/财报电话会议.md for company xxx. Prepare a bilingual English–Chinese transcript and a quarterly summary of the latest earnings call.
```

## [Earnings calls across quarters](handbook/电话会跨季度脉络.md)

```text
Follow handbook/电话会跨季度脉络.md for company xxx. Compare the last four earnings calls and trace what management said about inventory, what it did, and the results.
```

## [Bilingual event transcripts and web pages](handbook/活动双语译稿与网页.md)

```text
Follow handbook/活动双语译稿与网页.md for company xxx and event xxx on YYYY-MM-DD. Create a bilingual English–Chinese transcript and a local web page. Give me the link and keep the page private.
```

```text
Follow handbook/活动双语译稿与网页.md to create a bilingual transcript and a local web page for AXP’s presentation at the Goldman Sachs Financial Services Conference.
```

## [Research principles](handbook/投研总纲.md)

```text
Read handbook/投研总纲.md, then follow handbook/公司定性分析.md for company xxx. Answer each of the four research questions and give the evidence for each answer.
```

## [Qualitative company research](handbook/公司定性分析.md)

```text
Follow handbook/公司定性分析.md for company xxx. Focus on why customers keep buying, how the company responds to competition, and the cash returns on new investment.
```

## [Qualitative report template](handbook/定性分析模板.md)

```text
Follow handbook/公司定性分析.md for company xxx. Structure the report using handbook/定性分析模板.md, choose the sections that fit the business, and list what to monitor next.
```

## [Financial data extraction](handbook/财务数据提取.md)

```text
Follow handbook/财务数据提取.md for company xxx for fiscal years 2023 through 2025. Submit the complete review package to me and stop before storing anything in the formal dataset.
```

## [Normalize](handbook/Normalize.md)

```text
Follow handbook/Normalize.md for company xxx for fiscal 2025. Check for gains on asset sales. If you find any, assess whether to exclude them and show me the after-tax impact on profit attributable to the parent for review.
```

## [Reading financial data](handbook/财务数据读取.md)

```text
Follow handbook/财务数据读取.md for company xxx. Retrieve quarterly revenue and profit attributable to the parent for the last eight quarters from the published dataset. Include units, sources, and any restatements. Flag any gaps in the published dataset.
```

## [Derived financial calculations](handbook/财务衍生计算规则.md)

```text
Follow handbook/财务数据读取.md for company xxx. Apply handbook/财务衍生计算规则.md to calculate trailing twelve-month revenue and year-over-year growth at the end of fiscal 2025. Show the calculation. Flag any gaps in the published dataset.
```

## [Financial data display](handbook/财务数据展示.md)

```text
Follow handbook/财务数据展示.md for company xxx. Create an HTML page showing reported and adjusted net income side by side for each quarter of fiscal 2025. Explain the adjustments. Flag any gaps in the published dataset.
```

## [Valuation](handbook/估值.md)

```text
Follow handbook/估值.md separately for companies xxx and yyy. Ask me to confirm the assumptions for each company before valuing them. Once both valuations are fixed, look up market prices and compare payback periods.
```

## [Portfolio management](handbook/portfolio管理.md)

```text
Follow handbook/portfolio管理.md using the holdings and target weights I provide. Tell me if any required inputs are missing. Show the gap between actual and target weights in Excel. Keep account access read-only and place no trades.
```

## [Scheduled execution](handbook/schedudle.md)

```text
Read and follow handbook/schedudle.md and comply with AGENTS.md. Start the scheduler using config/schedule/crontab.
```

## [Patrol and guidance](handbook/巡查与指导.md)

```text
Follow handbook/巡查与指导.md for active financial data extraction tasks only. Report progress, blockers, and decisions that need my input.
```

## [Research website setup and maintenance](handbook/投研网站建设与维护.md)

```text
Follow handbook/投研网站建设与维护.md to take over the existing research workspace on this Mac. Check the running version and service status, then give me the login URL.
```

## [Comprehensive protocol review](handbook/协议全面审查.md)

```text
Follow handbook/协议全面审查.md to review every protocol under handbook/. List the issues, their impact, and proposed fixes. Leave the files unchanged.
```

## Local configuration

Configure each feature when you need it. The agent creates directories on first write. Git ignores the local configuration files below. You can try the [offline CLI examples](src/EXAMPLES.md) without any configuration.

### Download SEC filings or join a webcast

On first SEC access the downloader creates a missing `config/setting.json` from the [blank template](config/setting.sample.json). Set a valid `SEC_USER_AGENT` locally and ask your agent to resume. Enter registration details only for webcasts that require them.

### Change which companies you follow

[Newly registered companies](schemas/company-registry/README.md) are included in [watchlist news](config/schedule/tasks/自选股票新闻.md) and [public event collection](config/schedule/tasks/公司公开活动资料收集.md) by default. In **Stocks**, choose **停用** to pause both for a company. Switch to **已停用** to re-enable it. Changes take effect on the next run and leave filing downloads unchanged.

Without the website, follow the [watchlist instructions](schemas/watchlist/v0.1.0/README.md) and enter the registered name in `config/watchlist.json`, for example `{"disabled":["Example Company"]}`. Remove the name to resume coverage. The [sample](config/watchlist.sample.json) and default settings exclude no companies. After registration, preview coverage with `.venv/bin/python -m src.tasks.company_scope`.

### Track filings and news on a schedule

With the [default schedule](config/schedule/crontab) enabled, the [filing download task](config/schedule/tasks/财报到期下载.md) checks disclosure plans daily at 06:00 Beijing time. It separately checks [annual and extraordinary shareholder meetings](handbook/财报下载.md#年度股东大会与临时股东大会) for all registered companies and saves each meeting’s materials under `公司治理/` in the company directory. The public event task only passes along leads for these two meeting types.

To specify news sources, create `sources.json` alongside the [sample](src/tasks/watchlist_news/sources.sample.json). Without it, the agent searches by registered name and must verify official sources. To receive iMessage notifications on macOS, create `config/schedule/news_notifications.json` from the [notification sample](config/schedule/news_notifications.sample.json) and enable it explicitly. Notifications are off by default. Keep recipient numbers out of files.

## Dependencies

Ask the agent to check the tools you need for the task. Scanned pages require OCR, and earnings call recordings may require speech recognition (ASR).

```text
Run python -m src.check_environment in the project virtual environment. Tell me which missing dependencies I need for this task and which I can skip.
```

### Environment checks

Run `.venv/bin/python -m src.check_environment` in the project root for a read-only check. Append `--install-missing` to retry automatic setup before checking. On Windows use `.\.venv\Scripts\python.exe`.

- System tools use an existing Homebrew on macOS, `apt-get` or `dnf` on Linux, or WinGet on Windows. Linux may prompt for `sudo`. Reopen the terminal if Windows changes PATH. If the package manager, permissions or network are unavailable, use the report to finish setup manually.
- If any OCR language is missing, the installer downloads a pinned set of English, Simplified Chinese and Traditional Chinese data from Tesseract's official repository. It verifies SHA-256 and stores the set together in `.venv/share/dayu-tessdata` for mixed-language recognition. System data stays intact. Users who set `TESSDATA_PREFIX` manage their own data.
- Core Python dependency errors and index CLI startup failures return a nonzero exit code. `[optional]` marks remaining gaps. These checks do not establish inference or OCR accuracy or verify that the browser launches.

Append `--whisper-dir "/path/to/whisper" --qwen-dir "/path/to/qwen"` to check local model files. Unspecified directories are marked `[not checked]`. File checks do not load weights or test recognition quality.

### Python requirements files

| File | Purpose |
| --- | --- |
| [requirements.txt](requirements.txt) | Shared Python dependencies for data-contract validation, HTML/XML/PDF and document processing, browser automation, and the local website. |
| [requirements-macos.txt](requirements-macos.txt) | Shared dependencies plus the optional macOS Apple Vision OCR dependencies. |
| [requirements-linux.txt](requirements-linux.txt) | Reuses shared requirements. Supply an ASR backend separately. |
| [requirements-windows.txt](requirements-windows.txt) | Currently reuses the shared requirements. Task entry points using Unix file locks still require porting. |
| [requirements-asr-mlx.txt](requirements-asr-mlx.txt) | Optional MLX ASR dependencies for Apple Silicon / macOS, excluded from the shared installation. |

### System tools and models

| Component | Use and setup |
| --- | --- |
| FFmpeg and ffprobe | Media inspection, track selection, compression, clipping, and ASR preprocessing. Install them and make them available on PATH. |
| Tesseract and language packs | The default OCR tool reads text from scans, screenshots and tables stored as images. PDFs with a text layer can be read directly. Setup checks `eng`, `chi_sim` and `chi_tra`. |
| Playwright browser | HTML evidence, page reading, and document previews require a browser matching the installed Playwright package. The command below installs Chromium when needed. |
| ASR model weights | Weights are not bundled. Use the exact paths, IDs and revisions in the [built-in MLX examples](src/research_tools/AUDIO.md#本地模型识别) to fetch each model from Hugging Face on first transcription, about 5.6 GB combined. Existing directories are preserved. Supply custom models yourself. Set `HF_HUB_OFFLINE=1` to prevent downloads. |
| Fonts | Document and bilingual PDF export require fonts covering the actual text. Fonts are not bundled, and their redistribution is governed by their own licenses. |
| Agents and external services | Research execution requires an agent environment with the necessary file, command, browser, and other tool permissions. Users configure model services, accounts, and data services. |

To install Chromium, run the following command.

```sh
.venv/bin/python -m playwright install chromium
```

### Platform conditions and current limitations

- To transcribe recordings with the built-in **ASR** models (MLX Whisper / Qwen), use an Apple Silicon Mac with Metal access. CPU and CUDA inference backends have not been implemented or verified. On other systems, you’ll need to adapt the transcription backend. You can ask an agent to help implement `ASRRuntime`, then select the adapter with `--runtime`. See the [media and transcription guide](src/research_tools/AUDIO.md). For manual installation on a compatible Mac, run

  ```sh
  .venv/bin/python -m pip install -r requirements-asr-mlx.txt
  ```

- For **OCR**, use the default Tesseract engine or select Apple Vision on macOS. Linux / Windows branches have been tested with simulated platforms, but have not been validated on actual Linux / Windows installations.
- To receive **iMessage** notifications, use macOS and verify local permissions and access first. You can complete research and receive reports with notifications disabled.
- For **patrol and guidance**, Codex communication is optional. The tools support Codex App Server and CLI. To send patrol messages and reminders through another agent, you’ll need to port the communication features.
- **Scheduled tasks and tasks launched from the website** still depend on Codex. You’ll need to port those features as well to use them with another agent.
- Running the **research website** requires macOS Seatbelt. Several research tasks use Unix file locks (`fcntl.flock`) and cannot run on native Windows. To use these features on unsupported platforms, you’ll need to port the relevant sandbox or file locking code. An agent can help with the port.

The `.venv/bin/python` path in the documentation is for macOS / Linux. On Windows, use the actual virtual-environment interpreter, usually `.\.venv\Scripts\python.exe`. Changing the interpreter path does not remove the platform limitations above.

## Contributing

[Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [Automated checks](.github/workflows/ci.yml) · [Tool workflow](src/research_tools/WORKFLOW.md) · [Data contract index](schemas/README.md)

### Open-source contributors

| Contributor | Contributions as of December 18, 2026 |
| --- | --- |
| Liu Chenggang, Dayu Fund (大愚基金刘成岗) | All original project content except the improvements listed below |
| Zhang Xiaofeng, Xiaofeng Fund (小丰基金张小丰) | Several rounds of improvements to how we assess competitive advantages and drug pipelines at innovative pharmaceutical companies |

## Licensing scope

Original project protocols and code use the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attribution. PDF text extraction uses pdfplumber / pdfminer.six, and page rendering uses pypdfium2 / PDFium. See the [third-party notices](THIRD_PARTY_NOTICES.md) for upstream MIT, BSD, Apache and other license information and source links. Third-party components retain their own licenses.

**Website design credit**  A generative AI model produced the initial visual design shared by the research workspace and the bilingual company event pages. Contributors adapted the design for this project.

**Third-party research materials remain under the copyright of their respective rights holders.** The project's Apache 2.0 license grants no rights to copy, translate, or distribute third-party materials such as financial filings, research reports, earnings calls, and interviews. Check the source terms and applicable law. Before sharing a report or publishing a web page, review the original text, translations, charts, and any audio or video copied into the site. Share only what you have the right to distribute.

An agent or user can build a local website from the included source and [installation tools](src/website/README.md). The repository includes no deployed site, user accounts or personal research and offers no hosted investment research service. Third-party dependencies, models, and fonts retain their own licenses or terms.

## Investment research disclaimer

This project, its examples and generated results are for research and education only. They provide no personalized investment advice, recommendation to buy or sell securities, or guarantee of returns. Sources can be incomplete or outdated. Agents, OCR, transcription and calculations can introduce errors. Check key figures and quotations against original disclosures and assess how changes in valuation assumptions affect the conclusions.

Investing involves the risk of losing principal. Make your own decisions in light of your finances, objectives and risk tolerance. Seek qualified professional advice when appropriate.
