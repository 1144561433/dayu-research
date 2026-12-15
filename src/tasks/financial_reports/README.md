# 财报到期下载固定工程资产

通用下载使用[公共采集入口](../../research_tools/README.md#官方入口采集)和[文件与申报拆件](../../research_tools/README.md#下载文件与申报拆件)。

启动本机 Chrome／Chromium 前（含自动回退），须按[本机浏览器启动与恢复](../../research_tools/BROWSER_RUNTIME.md)核对已验证的环境条件及浏览器复用范围。

## 财报到期下载任务的调度与执行

同一调度任务内，`meetings.py` 选择两类股东大会的核查范围，`run.py` 只选择财报计划条目。选择结果不证明资料已取得。按[任务书的验收与返回](../../../config/schedule/tasks/财报到期下载.md#验收与返回)核对公司、原场次及计划 ID、实际处理结果和未决工作，再决定能否返回。

执行财报到期下载任务时，遵循任务定义 `config/schedule/tasks/财报到期下载.md`。按 `handbook/财报下载.md` 下载、核验和归档。将可重复执行的代码和测试维护在本目录，将计划与逐项跟进保存到 `records/disclosure/`，必要审核凭据保存到 `records/reviews/`，临时底稿留 `orch/`。

### 股东大会选择

每个正常轮及包含会议的手动轮，在项目根使用本轮首次核查时间执行只读预检。仅限指定公司的手动轮逐个追加 `--company <登记名>`，按实际授权进一步限定场次。纯财报定向请求不调用本入口。

```text
.venv/bin/python -m src.tasks.financial_reports.meetings --at <本轮带时区时间> --timezone <调度IANA时区> --lookback-days 7 --overlap-days 2 --upcoming-days 30
```

按[股东大会核查](../../../config/schedule/tasks/财报到期下载.md#股东大会核查)将输出固定到 `records/scheduler/runs/<调度run_id>/meetings.json`，在本轮证据中记录其 SHA-256。独立调用沿同一请求的 `records/reviews/<任务ID>/task.json`。关联原触发身份、实际采用的工程及契约版本。恢复沿原快照，复核副作用和最新同场记录后只补未完成部分，不复跑预检替换范围。

- `companies` 仅用登记身份。`discovery` 给出逐公司起日及旧依据，`upcoming_until` 为未来排期查找上限。均以本轮调度时区表示。按实际核查时间与用户限定截止取适用范围，不以未来排期推定资料已公开。定向手动补件只查指定主体和场次，不推进全公司发现截止。首次或 `inventory_required=true` 时核实存量和历史状态，不能仅凭文件缺失重做业务。
- `review` 为应核场次，`waiting` 为门槛未到。发现窗口内的变更优先核定，补查不受发现窗口起日限制。人工复核公开活动的 `ir_leads`，按 ID 回查原记录；历史标题匹配仅提示查证。同场 `linked_event` 已有跟进时按 `evidence_sha256` 比较本场原记录，缺少旧摘要则回查原依据。差异仅提示核实，不能推定新增。`ir_error` 表示交接输入受阻，保留缺口，继续独立查源。没有公开活动记录也要查官方来源。
- 由执行 Agent 核定真实会议性质和发布情况，复用 `src.research_tools.capture` 及[下载工具](../../research_tools/WORKFLOW.md#download)，逐场执行[下载协议](../../../handbook/财报下载.md#年度股东大会与临时股东大会)。据实际审核按[股东大会跟进契约](../../../schemas/shareholder-meetings/v0.1.0/README.md)提交变化。会议选择和状态不得作为 `run.py --previous`。

### 股东大会累计清单

按[清单契约](../../../schemas/shareholder-meeting-catalog/v1.0.0/README.md)维护 `output/股东大会.json` 和 `output/股东大会.md`。以当前 JSON 及其 SHA-256 为基线，按场次 ID 合并本轮核定的变更，完整候选放在 `orch/workpapers/<run_id>/`。复用[共用清单模块](../material_catalog.py)，在项目根执行。仅在有变化时用第一条，交付方和调度父端分别用第二条核验。

```sh
.venv/bin/python -m src.tasks.financial_reports.meeting_catalog --publish "$candidate" --base-sha256 "$base_sha256"
.venv/bin/python -m src.tasks.financial_reports.meeting_catalog
```

返回两份哈希、公司、场次、资料和链接数。确认从未交付且两份均不存在才用 `new`。冲突先重读核差，禁止只换哈希重提。中断时核对原候选、现有版本和原审核，已写完仅核验。仅 Markdown 已切换且旧 JSON 基线未变时用原候选完成 JSON，初次写入中断用已核同版 Markdown 哈希。其余差异先查明，已有文件缺失不自动重建。清单维护不改变实际查源时间、跟进截止或调度水位。

### 财报披露计划选择

首次运行且缺少逐项审核JSON时，按任务规则核定待核查条目、执行适用核查并保存逐项审核JSON。已有逐项审核JSON时，每轮先用固定入口核对可否复用上次已审核选择：

```text
.venv/bin/python src/tasks/financial_reports/run.py --previous <上次逐项审核JSON> --at <实际带时区时间> --timezone <本轮调度IANA时区> --trigger <覆盖触发时刻> --output orch/<本轮>/selection-check.json
```

按[冻结触发](../scheduler/README.md#手动范围与触发时刻)逐项传 `--trigger`、`--startup-at` 和 `--manual-request-id`，无该身份省略。纯手动财报轮另传重复的 `--item-id` 指定获准条目，或在授权覆盖全部计划时传 `--whole-plan`。自动轮核查全计划，不接受手动筛选参数。

```text
.venv/bin/python src/tasks/financial_reports/run.py --previous <最新已审核选择JSON> --at <实际带时区时间> --timezone <本轮调度IANA时区> --manual-request-id <request_id> --item-id <稳定计划ID> --output orch/<本轮>/selection-check.json
```

每次预检使用新的 `--output`。先核本次命令成功产出的 JSON、实际输入、身份、范围和状态，再解释退出码。参数错误也返回 2，但没有本轮结果，禁止沿用旧文件。按[任务定义](../../../config/schedule/tasks/财报到期下载.md#固定工程资产与每轮产物)另存已审核选择并读回。历史预检若占用正式路径，保留原件并注明最终版本。

父端在 task_context 固定手动或启动轮正式路径，多个手动请求按首个 ID 命名。保留覆盖的实际身份，`covered_triggers` 只存 Cron，无触发填空数组，`manual_request_ids`、`startup_times` 仅在有对应请求时填入。触发和启动时刻须带时区且不晚于 `--at`。旧审核记录沿用原身份。

- `skipped` / 退出码0：核对输出中的当前计划SHA、未来时间门槛和未知条目的本日核查记录；记录跳过，禁止重复查源或下载。
- `needs_review` / 退出码 2，按原授权处理原因及所选条目，缺基线或计划变化时也不得扩大范围。只有范围内的配套资料可联查。
- 其他错误：输入异常，记录阻塞，禁止默认为跳过。

计划入口为 `records/disclosure/财报披露计划.json`，按 `schemas/disclosure-plan/v0.1.0/README.md` 读写。`run.py` 每次先校验实际时间、调度时区及JSON结构、日期和条目唯一性，再按实际读取字节计算哈希。输入无效时暂停财报计划部分的选择；有效空计划或仅含已取消条目时该部分返回 `skipped`。两种情况都继续适用的股东大会核查。历史已完成条目进入留证退出核查，已披露待取得条目进入下载核查。

调度调用显式传入本轮 `--timezone`，禁止依赖CLI缺省值代替调度配置。逐项审核JSON保存 `actual_check_at` 和 `timezone`；旧审核缺少时区或时区与本轮不同时返回 `needs_review`，按已有实际核查时间重算调度日并核定依赖时区的门槛，复用仍适用的查源证据。下载截止日及公司登记交接按任务定义传递。

全计划审核以当前计划 SHA、时区和全部有效 ID 为基线，逐项保存 `item_id`、`target` 和带时区 `eligibility_at` 或 `last_date_check_day`。`--previous` 只传最新已审全量版。定向请求沿用全量校验，限定实际处理及退出，保留 `selected_item_ids`。基线失效时按任务书在授权内恢复各项证据和门槛，未核项保留原状态。定向输出不得作全量基线。

计划变化按[计划披露记录](../../../handbook/财报下载.md#计划披露记录)处理。核对新计划哈希，按稳定 ID 复用适用的门槛和当日查源依据。工程改动遵循[公共工程授权与工作树](../../../AGENTS.md#公共工程授权与工作树)。

## SEC 配置与请求约定

遵循[公共 SEC 配置与请求约定](../../research_tools/README.md#sec-配置与请求约定)。平台登记另按[登记与注册](../../../handbook/财报下载.md#登记与注册)执行。

## 未知日期的官方入口采集

按[官方入口采集](../../research_tools/README.md#官方入口采集)将本轮待查目标写入底稿目录的 `targets.json`，从项目根执行以下命令。

```text
.venv/bin/python -m src.research_tools.capture --targets <targets.json> --output <本轮日期核查目录>
```

按 `access.json` 复用已尝试目标。语义审核发现正文不完整时记录缺口并核查原页面。核对实际来源身份、目标期间、页面完整性、日期及资料链接，将原文保存为 Raw data 并完成正反向审核，禁止将采集成功标为日期已核定或资料已披露。

记录实际使用的公共实现版本。可用 `.venv/bin/python -m unittest src.research_tools.tests.test_capture` 及 `.venv/bin/python -m unittest discover -s src/tasks/financial_reports/tests -v` 离线验证。

共享披露计划只通过 [统一提交入口](../../../schemas/disclosure-plan/v0.1.0/README.md#并发提交) 保存，禁止脚本或执行者直接覆盖整份旧候选；同条目冲突重读核对后再提交。
