# dayu-research

[简体中文](README.md) | English

[Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [Automated checks](.github/workflows/ci.yml)

## Introduction

This project provides an investment research workflow carried out jointly by AI agents and the user. It covers company disclosures, financial extraction, research adjustments, review and data admission, earnings analysis, qualitative research, earnings calls, and valuation. The repository contains execution protocols, Python tools, data contracts, and sample configuration. Source materials, research data, account information, and local configuration are managed by each user.

The main financial data workflow is:

`Official disclosures → Download and verification → Raw extraction / Normalize → User review and approval → Admission checks and publication → Published-data reading → Calculation and display`

Earnings summaries, qualitative research, quarterly call summaries, and cross-quarter call research can run independently within their authorized scope. They preferentially reuse suitable published financial data and obtain and verify additional source materials under their own protocols. Data obtained for a research task does not automatically enter the formal data store.

Current status:

- **The financial display protocol is unfinished.** Existing calculation and display code is still being developed and verified.
- **The portfolio management protocol is unfinished.** Its documentation describes the intended workflow, rather than a fully implemented and validated portfolio application.
- **The valuation protocol is used solely to compare the relative value of companies. The result depends on the assumptions you adopt.** Apply the same protocol to each company independently, then use its market price to estimate the payback period for an investment at that price. The gap between one company’s estimated value and its market price alone cannot establish whether its shares are cheap or expensive. An agent can propose company-specific assumptions about growth, investment, cash flow and share count. You decide which to adopt. Changing those assumptions can reverse the ranking. Keep forecasts separate from reported facts.

See the [protocol guide](handbook/README.md) for the full workflow. Before execution, read [AGENTS.md](AGENTS.md) and specify the company, periods, information cutoff, authorized stages, and delivery endpoint. A successful program run does not establish financial review, user approval, or the validity of a research conclusion. The handbook protocols are currently written in Chinese; this README provides an English entry point.

## Installation

### 1. Download and install

Use Python 3.11 or newer and `curl`. The tested Python version is 3.11.15. Run the command for your platform from the parent directory where you want the project. These URLs will work once the `main` branch of [noho/dayu-research](https://github.com/noho/dayu-research) is public.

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

These commands run the [installer](src/install.py) directly. Use them only if you trust the source. The script downloads a ZIP of `main`, creates a virtual environment in a new `dayu-research` directory, installs platform dependencies and checks the environment. It stops if the destination exists. Open `dayu-research` and have your agent read [AGENTS.md](AGENTS.md). Windows support is partial.

By default the installer tries to add missing FFmpeg, Tesseract, OCR language data and Playwright Chromium. On Apple Silicon Macs it also installs MLX speech recognition dependencies. System packages may require administrator privileges. Append `--skip-optional` to the line that invokes `python3` or `py` to install only the platform Python requirements and run checks. Setup does not download ASR weights or start services.

<details>
<summary>Manual installation from an existing source tree</summary>

From the root of your downloaded source tree, choose the commands for your operating system.

macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
```

Linux:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-linux.txt
```

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
```

The scope of each dependency file is described below. The Windows requirements file does not imply that the entire project supports native Windows execution.

</details>

### 2. Configure features as needed

The [offline CLI examples](src/EXAMPLES.md) require no configuration. Tools or the agent create directories on first write. Git ignores the following local files.

- On first SEC access the downloader creates a missing `config/setting.json` from the [blank template](config/setting.sample.json). Fill in a valid `SEC_USER_AGENT` and retry. Add registration details only for webcasts that require them.
- The agent creates or updates the [company registry](schemas/company-registry/README.md) when it follows the [financial download protocol](handbook/财报下载.md). News and public event collection include newly registered companies by default. To exclude a company from both tasks, add its registered name to `config/watchlist.json`, for example `{"disabled":["Example Company"]}`. See the [watchlist contract](schemas/watchlist/v0.1.0/README.md). The [sample](config/watchlist.sample.json) and the default settings exclude no companies. After registering a company, run `.venv/bin/python -m src.tasks.company_scope` for a read-only preview.
- With the default schedule enabled, the [financial download task](config/schedule/tasks/财报到期下载.md) checks the disclosure plan daily at 06:00 Beijing time. It also checks all registered companies for [annual and extraordinary shareholder meetings](handbook/财报下载.md#年度股东大会与临时股东大会), regardless of watchlist exclusions. It archives materials by meeting under `公司治理/` in each company's directory. The public events task only passes along leads for these meetings.
- For news, you can maintain a local `sources.json` alongside the [source registry example](src/tasks/watchlist_news/sources.sample.json). Without that file, the agent searches by registered name and must verify the official sources.
- iMessage is off by default. To opt in on macOS, create `config/schedule/news_notifications.json` from the [notification sample](config/schedule/news_notifications.sample.json) and explicitly enable it. Keep recipient numbers out of files.

### 3. Enable the tools and protocols you need

Prepare the system tools, browsers, and models required by the task, as described in the Dependencies section. An agent first reads `AGENTS.md` and the selected protocol, then executes the authorized scope. Installing dependencies does not start research, patrol, or scheduling.

Ask an agent to follow the [research website setup and maintenance protocol](handbook/投研网站建设与维护.md) to set up or take over a local workspace (currently macOS only). See [Research website](#research-website) for setup and everyday use.

## Quick start examples

> Follow `handbook/财报下载.md` for company xxx.

> Follow `handbook/财务数据提取.md` for company xxx. Stop and submit the results to me for review.

> Follow `handbook/业绩摘要.md` for company xxx.

> Follow `handbook/公司定性分析.md` for company xxx.

> Follow `handbook/财报电话会议.md` for company xxx.

> Follow `handbook/电话会跨季度脉络.md` for company xxx.

> Follow `handbook/估值.md` for company xxx. Use these valuation assumptions.\
> [Insert your assumptions here.]

> Follow the applicable steps in `handbook/财报下载.md` to download the HBR IdeaCast interview with Morris Chang.

> Follow `handbook/活动双语译稿与网页.md` to create a bilingual transcript and a local web page for AXP’s presentation at the Goldman Sachs Financial Services Conference.

You can run this example in WorkBuddy. Before publishing the report as a web app, check [your rights to use and share third-party material](#licensing-scope).

> Follow `handbook/投研网站建设与维护.md` to install and start the research workspace on this Mac. Restrict access to this machine and give me the login URL after verification.

## Research website

Use the research workspace in your browser to follow companies, read local reports, start research tasks, and check the results.

To follow a quarterly release, open the earnings calendar and expand **披露依据** to check the fiscal quarter and announcement date. After the release, find the company in the stock list and select **下载财报**. Check the execution history to confirm that the required materials arrived. You can then request an earnings call review or financial data extraction. Review the extracted data and explicitly approve the version and scope before it enters the financial database.

### Everyday use

On a Mac, follow the [website guide](src/website/README.md) to set up your account and start the services. The default login address is `http://127.0.0.1:8765`. To register your first company, ask an agent to [download its financial reports](handbook/财报下载.md). Refresh the page to see newly registered companies and updated reports.

The [sample configuration](config/website.sample.json) allows access from this computer only and sets the execution `provider`, scheduler thread, and socket to `null`. You can read existing news, reports, and the earnings calendar without configuring an execution model. To enable research execution, scheduler access, or LAN access, edit your local `config/website.json`. Follow the website guide to rebuild the configuration snapshot and restart the affected services.

| Goal | Where to go in the workspace |
| --- | --- |
| Follow a company | Search **Stocks** (股票列表) by company or security. News and public event collection include newly registered companies by default. Disabling or re-enabling a company takes effect on the next run and leaves financial report downloads unchanged. |
| Read existing research | Browse **Watchlist news** (自选股新闻) by date. Open **Research reports** (研究报告) for earnings summaries, qualitative analyses, and valuations. In a stock row, select **查看电话会梳理** to compare calls across quarters and follow links in the text to quarterly summaries. |
| Check earnings dates | The **Earnings calendar** (财报日历) groups releases by company and fiscal quarter. Expand **披露依据** to check the underlying announcements, sources, and dates awaiting confirmation. |
| Start research | Stock row shortcuts let you download financial reports, request a translated call transcript and quarterly summary, or track themes across quarters. **Run protocol** (执行协议) also offers financial data extraction and qualitative analysis. Your instructions take priority. The protocol determines any period or scope you leave open. |
| Review company events | In **Company events** (公司活动), check public event and shareholder meeting materials, select sessions, and create or read bilingual pages. |
| Follow up | Open **Execution history → View** (执行记录 → 查看) to inspect inputs, results, and logs. Check the deliverables and any items awaiting review. Use **补充 / 继续** on the original record to provide more information or continue the task. |
| Manage scheduled work | In **Scheduled tasks** (调度任务), view, add, edit, delete, or manually run tasks. The [resident scheduler agent](handbook/schedudle.md) handles requests. Once it accepts a manual request, check the scheduler records for progress and results. |

### Creating bilingual pages for company events

With the [default schedule](config/schedule/crontab) enabled, the scheduler agent runs [public event collection](config/schedule/tasks/公司公开活动资料收集.md) and [financial report downloads](config/schedule/tasks/财报到期下载.md) daily. The latter covers annual and extraordinary shareholder meetings. **Company events** (公司活动) brings both catalogs together.

```text
Daily collection by the scheduler agent
    ├── Public events → output/公司公开活动资料.json
    └── Shareholder meetings → output/股东大会.json
    ↓
Company events → select sessions → submit a task
    ↓
Run the bilingual event protocol → translate, verify, build HTML, prepare available audio
    ↓
Update output/web/public-events/index.html → verify the entire site
    ↓
Separately authorize a deployment agent to publish the static site
    ├── WorkBuddy
    └── ChatGPT Sites
```

1. **Select sessions.** Search for a company and filter by event type and page status. Expand the materials under **场次 / 资料** to check transcripts, recordings, and limitations. You can read a matching edition (同版) immediately. Entries awaiting verification (待核) explain what is missing.
2. **Create pages.** Select missing (缺篇) or outdated (旧版) pages individually, or use **选择当前缺篇** to select all missing pages in the filtered list. Choose **制作所选**, review every session in the dialog, add any instructions, and submit. Track the [bilingual event task](handbook/活动双语译稿与网页.md#从累计清单选篇) in **执行记录**.
3. **Read.** Refresh **公司活动** and choose **阅读** or **双语报告库**. The index counts only generated pages, grouped into public events, annual meetings, and extraordinary meetings. Search transcripts, switch languages, and play matched recordings from verified timestamps.

Before publishing, check [distribution rights for third-party materials](#licensing-scope). Choose WorkBuddy or ChatGPT Sites and give the deployment agent only the complete, verified `output/web/public-events/` directory. Keep the workspace, accounts, and local configuration private.

## Dependencies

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
| [requirements-windows.txt](requirements-windows.txt) | Currently reuses the shared requirements; task entry points using Unix file locks still require porting. |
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

Install Chromium when needed:

```sh
.venv/bin/python -m playwright install chromium
```

### Platform conditions and current limitations

- **ASR:** The coordinator accepts an explicitly selected adapter through `ASRRuntime` and the CLI's `--runtime` option. The built-in implementation uses MLX Whisper / Qwen and requires Apple Silicon, macOS, and access to Metal. Actual CPU / CUDA inference backends have not been implemented or verified. Other environments need an implementation that meets the runtime interface and receipt contract. See the [media and transcription guide](src/research_tools/AUDIO.md). For manual installation on a compatible Mac, run

  ```sh
  .venv/bin/python -m pip install -r requirements-asr-mlx.txt
  ```

- **OCR:** Tesseract is the cross-platform default. Apple Vision is an explicitly selected, optional macOS engine. Linux / Windows branches have been tested with simulated platforms, but have not been validated on actual Linux / Windows installations.
- **iMessage:** An optional macOS notification capability that requires a verified local interface and permissions. On other platforms it reports unavailability before sending. Research and artifact delivery can proceed with notifications disabled.
- **Patrol communication:** Codex communication is an optional protocol adapter. The existing patrol tools implement Codex App Server / CLI entry points; other environments need their actual messaging and reminder capabilities verified. Existing scheduling and website execution integrations still have Codex runtime dependencies.
- **Website and file locks:** Production website startup currently requires macOS Seatbelt. Multiple tasks use Unix `fcntl.flock`. Website portability and project-wide Windows file-lock support are unfinished.

The `.venv/bin/python` path in the documentation is for macOS / Linux. On Windows, use the actual virtual-environment interpreter, usually `.\.venv\Scripts\python.exe`. Changing the interpreter path does not remove the platform limitations above.

### Licensing scope

Original project protocols and code use the [Apache License 2.0](LICENSE); see [NOTICE](NOTICE) for attribution. PDF text extraction uses pdfplumber / pdfminer.six, and page rendering uses pypdfium2 / PDFium. See the [third-party notices](THIRD_PARTY_NOTICES.md) for upstream MIT, BSD, Apache and other license information and source links. Third-party components retain their own licenses.

**Website design credit**  A generative AI model produced the initial visual design shared by the research workspace and the bilingual company event pages. Contributors adapted the design for this project.

**Third-party research materials remain under the copyright of their respective rights holders.** The project's Apache 2.0 license grants no rights to copy, translate, or distribute third-party materials such as financial filings, research reports, earnings calls, and interviews. Check the source terms and applicable law. Before sharing a report or publishing a web page, review the original text, translations, charts, and any audio or video copied into the site. Share only what you have the right to distribute.

An agent or user can build a local website from the included source and [installation tools](src/website/README.md). The repository includes no deployed site, user accounts or personal research and offers no hosted investment research service. Third-party dependencies, models, and fonts retain their own licenses or terms.

## Protocol overview

These are entry-point descriptions. Each protocol defines its own scope, defaults, review requirements, and delivery conditions. Supporting rules and templates do not automatically constitute standalone tasks.

| Entry point | Purpose and principal outputs |
| --- | --- |
| [AGENTS.md](AGENTS.md) | Project-wide rules for sources and Raw data, calculation and review, citations, authorization, file lifecycle, and execution registration. |
| [Research principles](handbook/投研总纲.md) | The shared research framework: persistent demand, protection of returns from competition, returns on incremental investment, and how value reaches shareholders. |
| [Disclosure download](handbook/财报下载.md) | Find, download, and verify official disclosures and call materials; retain originals, source identities, coverage, and gaps. |
| [Financial extraction](handbook/财务数据提取.md) | Produce Raw, Normalize, and reading-note candidates in a unified review package. Submission, approval, storage, verification, and publication remain separate stages. |
| [Normalize](handbook/Normalize.md) | Identify and substantiate research adjustments while retaining reported data; record the issue, tax effects, attribution, periods, and factual gaps for review. |
| [Financial data reading](handbook/财务数据读取.md) | Select sources from published data, convert periods and share bases, apply applicable approved adjustments, and return traceable values with limitations. |
| [Derived financial calculations](handbook/财务衍生计算规则.md) | Shared metric formulas and period-window rules used by data reading, display, and portfolio workflows. |
| [Financial display](handbook/财务数据展示.md) | Maintain company mappings and adjustment applicability, calculate and review current derived results, save them through the controlled entry point, and adapt them for presentation. **Unfinished.** |
| [Earnings summary](handbook/业绩摘要.md) | Analyze important metrics and comparisons for a reporting period; explain operating, cash, investment, and shareholder consequences in an independent report. |
| [Qualitative company research](handbook/公司定性分析.md) | Assess sustained cash generation and its changes using business mechanisms, historical results, and risks, with evidence for the conclusions. |
| [Qualitative report template](handbook/定性分析模板.md) | Report structure, industry routing, and content switches used with the qualitative research protocol. |
| [Earnings calls](handbook/财报电话会议.md) | Prepare applicable bilingual transcripts and quarterly summaries, distinguishing official text, local transcription, and research interpretation. |
| [Bilingual event transcripts and web pages](handbook/活动双语译稿与网页.md) | Translate investor events and media interviews paragraph by paragraph and add new or existing transcripts to the local web library. |
| [Cross-quarter call research](handbook/电话会跨季度脉络.md) | Compare original call materials across periods and track management statements, actions, and outcomes to identify supported, weakened, or unresolved judgments. |
| [Valuation](handbook/估值.md) | Turn operating judgments and the user's adopted valuation assumptions into cash and share paths; deliver valuation, payback comparisons, and subsequent reviews while keeping forecasts distinct from historical facts. |
| [Portfolio management](handbook/portfolio管理.md) | Intended to consume financial and valuation outputs plus read-only account and market data, maintaining seven views, portfolio attribution, and user choices. **Unfinished; does not authorize trading.** |
| [Scheduled execution](handbook/schedudle.md) | Manage scheduled and manual triggers, dispatch, run ledgers, recovery, and parent-task delivery; business rules remain in individual task definitions. |
| [Patrol and guidance](handbook/巡查与指导.md) | Coordinate authorized tasks and check execution behavior, evidence, delivery milestones, and queue continuation. Patrol does not replace data review or user approval. |
| [Research website setup and maintenance](handbook/投研网站建设与维护.md) | Build the local research workspace from source or take over an existing installation. Develop, troubleshoot, deploy, and verify changes within the authorized scope. |
| [Comprehensive protocol review](handbook/协议全面审查.md) | Fix the reviewed versions, check file coverage, call relationships, and execution scenarios, and record findings and authorized maintenance. |

Scheduled task definitions cover [financial downloads](config/schedule/tasks/财报到期下载.md), [watchlist news](config/schedule/tasks/自选股票新闻.md), and [public event collection](config/schedule/tasks/公司公开活动资料收集.md). See the [tool workflow](src/research_tools/WORKFLOW.md) and [data-contract index](schemas/README.md) for engineering entry points and their actual capabilities.

## Investment research disclaimer

This project, its examples and generated results are for research and education only. They provide no personalized investment advice, recommendation to buy or sell securities, or guarantee of returns. Sources can be incomplete or outdated. Agents, OCR, transcription and calculations can introduce errors. Check key figures and quotations against original disclosures and assess how changes in valuation assumptions affect the conclusions.

Investing involves the risk of losing principal. Make your own decisions in light of your finances, objectives and risk tolerance. Seek qualified professional advice when appropriate.
