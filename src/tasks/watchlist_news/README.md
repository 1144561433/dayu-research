# 自选股票新闻固定工程资产

遵循任务定义 `config/schedule/tasks/自选股票新闻.md`。在项目根目录用 `.venv/bin/python src/tasks/watchlist_news/run.py` 调用。将代码、媒体来源表、[虚构公司来源样例](sources.sample.json)、模板和测试纳入 Git。本机 `sources.json` 按接续后的 `company_id` 维护，不纳入 Git。缺失时按名单名称检索，官方入口留空并标为待核实，禁止将样例作为正式来源。禁止将工程代码复制到运行目录。保留历史运行中的旧脚本，禁止调用或覆盖旧脚本。

启动本机 Chrome／Chromium 前（含自动回退），须按[本机浏览器启动与恢复](../../research_tools/BROWSER_RUNTIME.md)核对已验证的环境条件及浏览器复用范围。

## 每轮调用

1. 原父线程重读任务及最新配置，取实际截止时间及调度覆盖的触发身份。按[冻结触发](../scheduler/README.md#手动范围与触发时刻)传参。Cron使用 `run.py init --cutoff <固定带时区时间> --timezone <manifest.timezone> --trigger <触发时间>`；手动使用 `run.py init --cutoff <固定带时区时间> --timezone <manifest.timezone> --manual-request-id <request_id>`。同类多项重复传对应参数，混合轮同时传两类参数；至少传入一类。本任务禁止startup。纯手动的scheduled_triggers保持为空，手动ID另存manual_request_ids并沿finalize结果保留，禁止将请求时间伪造成Cron。返回本轮绝对路径，下文记为 `<run>`；父端读回run_id、run_path、cutoff及timezone，与manifest.task_context.news_run一致后派发。已成功初始化后，恢复时直接使用原路径和固定时间口径，禁止再次init、使用后来配置覆盖原轮时区或换ID绕过去重。仅初始化中断时可用完全相同参数重试init：工具先在临时目录完成快照，再发布运行目录并登记活动状态；若最后登记中断，只在原身份、输入快照、工程资产和写前状态均未变化时补登记，保留原目录及研究内容。不同状态、较新活动轮、不完整旧目录或升级前资产不自动接管，应核对原失败证据；`.init-*`残留目录不能作为业务运行使用。初始化快照当前登记身份和停用结果、公司来源表、媒体来源表 `media_sources.json`、旧覆盖状态和工程资产哈希。
2. `run.py collect --run <run>` 在共同任务锁内重叠运行RSS与独立官方入口，双方结束后返回；需要单阶段恢复时继续使用 `rss` 或 `official`。RSS按本轮策略先查近期，再执行有限历史批次，中英文广搜及媒体约束均保留。近期查询达到100条时保留原查询并按日补查；历史批次直接按日执行，仍截断时保留缺口。官方入口 headless 优先、页面失败自动普通 Chrome 重试，已确认的启动权限拒绝遵循公共运行说明，默认并发分别为4和1。两者恢复时跳过已完成尝试；页面记录complete=false时自动接续未完成尝试，已存headless失败后直接继续normal。需要明确重试已完成的失败目标时传 `--retry-failed`。每次原件使用唯一名称，不覆盖旧尝试。
3. 审阅 `workpapers/leads.json`、`rss_access.json`、`media_discovery_coverage.json` 及官方访问记录；将定向媒体、RSS实际标注媒体及聚合提供方分开核对。检索词与公司身份不符时更新本机 `sources.json` 并记录依据。在当前run的 `workpapers/sources.json` 记录本轮采用的修正。新公司未登记入口时，记录覆盖缺口，禁止标为无新闻。RSS达到100条、窗口很长或结果异常时，按较小日期窗口补查并记录实际范围。逐源记录失败、未消除的日查询截断及正文受限，未补齐的范围写入公司 `gaps` 并设为partial。禁止仅凭搜索空白认定公司没有新闻。
4. 选中正文、查找补充来源时，仅写 `workpapers/article_targets.json` 数据列表，例如 `[{"company_id":"us_example","key":"article-1","url":"https://example.org/news","kind":"article"}]`。执行 `run.py pages --run <run> --targets <targets路径> --name articles`。补查用不同 stage 名保留历史。访问成功但语义上正文不完整时，用同一目标文件、不同 `--name` 加 `--normal-only` 重试普通浏览器。禁止把字数或HTTP成功当内容审核通过。
5. 执行 `run.py packet --run <run>`，提取候选原文入口、日期原值及各段JSON-LD，按公司生成分段审核索引。先读返回的主索引及相关公司索引，再按capture_id读取日期候选和带源行号正文。由Agent核定日期与文章的对应关系，完成筛选、事实核对及投资判断，填写 `workpapers/judgments.json` 和 `audit.md`；执行 `run.py assemble-review --run <run> --judgments workpapers/judgments.json` 组装未批准的review。完成正反向审核后，Agent亲自设置review的approved及reviewed_at。新轮组装时自动把实际查询覆盖版本和采用的官方原件写入 `discovery_evidence`。采集或依据变化时先保留原审核，复核变更并重新组装、审核，禁止只改哈希。旧轮沿原身份核查，缺少原索引依据且尚未固定终审时保留缺口。禁止将未经审核的候选标为已核实。每轮调用固定入口并编辑数据和底稿；修改固定工程资产时遵循任务定义中的维护条件。禁止按轮重新编写采集、生成或状态更新代码。
6. 完成数据审核后执行 `run.py finalize --run <run>`，校验审核状态、公司范围、日期、引用原文、哈希及历史事件去重。将已采纳事实、必要来源和覆盖状态保存在 records/news，在 `output/news/<run_id>/` 仅生成 `自选股新闻汇总.md`。调用固定 `digest.py`，按任务的“汇总阅读格式”展示有采纳新闻公司的全部事件；禁止列出无采纳新闻的公司。每条显示具体标题、摘要、可能影响、后续关注及原文链接。开头使用可读的截止日期时间和时区，保留影响阅读的覆盖缺口；精确时间戳、覆盖计数和审核入口写入文末HTML注释。渲染后检查注释隐藏且事实限制可见。禁止将结构校验通过标为数据审核通过。保留失败公司的成功覆盖时间及所有待补窗口。已完成运行再次调用时，核对返回状态并结束本阶段，禁止重复生成产物。
7. 由原调度线程调用 `run.py notify --run <run>`。缺少本机 `config/schedule/news_notifications.json` 时使用[默认关闭的通知样例](../../../config/schedule/news_notifications.sample.json)，不读号码也不启动发送程序。配置须明确布尔值 `enabled`，可选 `skip_cron_time` 使用 `HH:MM`。入口按原轮时区把最近一个已覆盖Cron与该时间比较，纯手动轮沿用发送规则。全局停用或时段命中时，父端传空标准输入，入口分别记 `skipped_disabled` 或 `skipped_schedule`，保存同次配置哈希，时段跳过另记匹配的触发及其时区。符合发送条件时，核对本机 imessage 函数与授权接口，固定入口仅复用[通知传输适配器](../../notifications/imessage.py)经标准输入传入授权号码和正文，按函数回执判定提交，禁止将号码写入文件、脚本、环境或日志。缺号时记录阻塞。`notification.json` 是权威回执，入口在共同任务锁内幂等同步到state。已有 `sending`、`submitted`、`unknown`、`not_sent`、`skipped_disabled` 或 `skipped_schedule` 回执时只对账，配置变化不重开已跳过的旧轮。同一业务run的iMessage最多尝试发送一次；失败或未确认也禁止重发，不得重跑研究或换身份绕过。Shell未启动的`not_sent`也保留原回执，不再重试；`--retry-not-sent`仅兼容旧调用，不能解锁终态。缺号但未尝试发送时，取得原授权号码后可首次发送。`submitted` 表示已提交，送达状态仍待确认。代码测试只用模拟通知。

原调度线程创建或选定本轮run；委派研究子任务时，仅传入任务规则、本轮范围、固定截止/时区及研究路径。按 [任务的父子交接与通知回执](../../../config/schedule/tasks/自选股票新闻.md#父子交接与通知回执) 在预留manifest时固定 `task_context.news_run`，以固定入口的 `cutoff.astimezone(ZoneInfo(timezone)).strftime('%Y%m%dT%H%M%S%f%z')` 核定业务run_id，run_path为项目内 `records/news/runs/<业务run_id>`；父端随后init并读回核对。研究子任务完成检索、正文核对、审核及finalize，返回研究状态、缺口、产物入口和一项 `notify_news_completion` 父端交付声明，字段遵循任务定义。通知及涉及当前线程私密上下文的交付由原调度线程执行；禁止向研究子任务下传通知授权或私密上下文，研究子任务禁止调用notify及读取通知接口。父端先接纳并持久化交付，再按notification.json对账；研究已完成不等于通知已交付，缺号或未知通知状态不能触发研究重跑。

## 取消研究轮

原父线程先核对用户明确终止指令、本轮业务run与调度manifest的对应关系，确认执行者已停止或尚未创建，核清副作用。对当前researching且尚未写入研究结果的run，保存取消依据JSON并执行 `run.py cancel --run <run> --cancellation <取消依据JSON>`。全部字段如下，按实际身份、时点、范围及证据填写：

```json
{
  "run_id": "本轮实际业务run_id",
  "cancelled_at": "实际带时区取消时刻",
  "user_instruction": "用户原始终止指令",
  "completed_scope": "实际完成范围；没有则写明无",
  "cancelled_scope": "本轮取消范围",
  "evidence": ["原调度manifest、执行者身份与停止及副作用核查的证据入口"],
  "no_active_executor": true,
  "side_effects_resolved": true
}
```

工具在共同task锁内将run.json设为cancelled并保存cancellation，随后仅解除该run的active占用、将本轮未完整验收窗口加入逐公司pending_gaps；原资料、审核稿、成功覆盖及事件去重记录保留。读回两处状态后，将业务取消记录作为调度close-cancelled的证据。工具不终止执行者，也不替父端证明授权或副作用已核清；已有研究结果或finalized运行按原结果和交付对账。

run.json已取消而state尚未同步时，以同一取消JSON重试；下一次init也先从该取消记录补齐状态，再创建新轮。已取消run拒绝采集、审核组装、finalize及notify，重复取消仅接受完全相同的原依据且不改较新run。调度收尾中断时保留原调度身份继续对账，禁止恢复已取消业务轮、改写取消依据或推进其成功覆盖。

## 采集等待、恢复及计时

### 近期优先及历史批次

- init 冻结全部业务 `windows`，同时快照 `discovery_policy.json` 及哈希。默认先查截止前24小时，再从更早的日窗口中选至多140个公司/来源/语言/日期工作项；预算含缓存复用项。近期截断拆日仍先完成。策略修改只在新轮生效。没有策略快照声明的旧run沿原完整窗口恢复。
- `discovery.py` 在同一 `.task.lock` 内维护 `records/news/discovery.sqlite3`。SQLite事务同时冻结每轮每个查询范围的计划和最后选中序号；预算对从未选过与最久未选中两组各分一半，奇数余量跨轮交替，某组不足时由另一组补足，同序按日期及公司/来源排序。持续新增历史日期也不能饿死已选但未完成审核的候选。`workpapers/rss_plan.json` 是当轮物化视图，同轮恢复使用原批次，不增加预算。证券、别名或媒体身份变化产生新的查询身份。
- 查询取得只证明索引响应。已过迟到索引宽限期的成功查询可复用缓存，仍须审核候选。未过宽限期的历史项重新查询。已核范围按下文承接，不消耗下一轮查询预算。
- 原响应的复用缓存写 `orch/news/rss_queries/`；自定义base时用其父目录下 `orch/news/rss_queries/`。缓存缺失或哈希不符记 `CheckpointCacheMissing`，保留缺口，不自动重取。执行者核清原因后用原run的 `rss --retry-failed` 恢复。检查点和批次计划不得随缓存清理丢失。
- `media_discovery_coverage.json` 列实际查询、失败、截断和暂缓。新轮按原名单、语言、媒体、窗口和采集日志核对。标完整时逐公司核实 `official_access.json`，缺少可用入口或以其他途径核实时，在公司审核项的 `official_evidence` 提供以 `originals/` 或 `workpapers/` 开头的本轮规范相对路径 `path` 和 `sha256`，指向有实际查源依据的材料。无法核实保留 `partial`。
- 仅在部分完成且已核清部分历史查询时，可在对应公司审核项填 `history_review`。用 `query_ids` 列出 `rss_plan.json` 中本公司已选、成功、未截断、达到宽限期的查询 ID，`coverage_sha256` 绑定上述索引报告，`basis` 定位已核候选正文、日期和取舍，空结果也须说明查证范围。未核完的查询留待补。后续按原缺口回查终审、底稿及实际计划，`reviewed` 关联复用项与原轮。检索条件变化、证据失效或仍需刷新时重核受影响项。
- RSS逐条通过公共工程模块 `src/tasks/append_journal.py` 追加并同步 `rss_access.jsonl`，再提交查询检查点。恢复修整未完成的末行，完整行损坏报错；检查点提交中断从原日志修复。首次从旧rss_access.json原子导入，阶段结束才物化同格式汇总。finalize把未引用日志与候选缓存移到orch，历史回执不改字节。

### 浏览器与阶段计时

- 用 `--headless-workers 1—8`、`--normal-workers 1—2` 控制official及pages的并发，默认4和1；普通浏览器保持小并发。依[公共运行说明](../../research_tools/BROWSER_RUNTIME.md)在同批停止已确认受阻的启动，其他页面失败按下文回退，目标失败继续其他目标。逐attempt保存原件、正文、链接、取得及结束时间、elapsed_seconds；每次attempt完成立即落盘。不同stage和明确重试分别保留记录。
- 在页面目标数据中按实际页面填写 `ready_selector`，动态正文或日期较晚出现时填写 `ready_timeout_ms`（750—10000，默认2500）和 `ready_stable_ms`（250—1500，默认500）。按正文候选容器及日期元数据的有界稳定性检查等待；缺省查找article/main，缺少容器时等满有界窗口再保存body候选。聚合跳转按redirect_timeout_ms（500—10000，默认2500）等待；仍停留Google聚合页时保存失败原件并普通重试，跳过对该聚合页的重复正文稳定性等待。显式选择器未出现或选中容器仍变化时记录失败并普通浏览器重试。稳定性、HTTP状态和字数均只用于技术采集，Agent继续核对正文、日期及完整性；语义不足时另建stage执行normal-only补查。
- 对每次evaluate应用剩余ready_timeout_ms的真实外层截止；DOM正常响应但窗口自然结束时保留已有selected/stable状态及body候选，evaluate耗尽截止时记readiness超时并直接结束该attempt，进入normal回退。用目标数据attempt_timeout_ms（1000—120000，默认60000）限制整次浏览器启动、建页、导航、正文/标题/链接取得；逐项保存已取得的HTML、正文及哈希，后续调用超时保留先前原件和failure_phase/missing_capture_fields。缺HTML或正文的partial capture只保留为采集缺口，extract跳过正文提取，packet公司索引保留access_evidence及lifecycle_evidence入口，禁止将跳过视为已审核。
- 对page.close、browser.close及Playwright退出分别应用3秒清理上限，Playwright启动应用15秒上限。在对应stage_lifecycle.json保留调用、结束、elapsed、成功或error_type；清理失败保留attempt原结果并记录close_error_type，禁止让清理异常覆盖原始采集结果。核定属于浏览器启动或运行环境限制时，使用工具支持且已授权的可用运行环境恢复原run/失败目标并保留旧尝试；禁止将任意TargetClosedError一律判为沙箱问题，将启动失败写为来源无新闻，或绕过来源访问限制。
- 在 `workpapers/stages.jsonl` 按stage_id配对started与finished，核对实际开始、结束、elapsed_seconds及completed/failed；只有started的调用记为中断且耗时未知。init完成后写入实际起始及结束时间并标recorded_after_init。分别报告采集阶段、人工研究整理及整轮耗时，旧日志缺少结束记录时保留无法精确归因的限制，禁止将局部采集提速写成整轮已提速。
- collect是RSS和official的实际外层区间，子阶段耗时存在重叠；统计采集墙钟时间使用collect，不将其与两个子阶段重复相加。独立调用rss/official的阶段仍按各自实际区间核对。

## 分段审核包及人工判断组装

- 用 `packet` 更新 `workpapers/review_packet/index.json`，按其公司入口读取lead/capture分段（每段最多40条）；主索引只保留公司、数量及路径。逐capture详情保存原件入口、哈希、完整日期候选及独立JSON-LD，完整正文保存在originals及带源行号的lines.txt。extract的article_candidates保存body_path/body_sha256，不嵌入重复body_raw；按原件身份复用提取缓存，继续核对原件哈希。新增或停用公司从本轮名单快照动态生成。
- 用 `run.py packet --run <run> --capture-id <CAP标识> --lines 20:70` 读取最多120行原文。数字前缀只是显示行号；填写quote_raw时逐字引用原文，禁止把前缀当正文。正文较长时分段读取并核定完整上下文；禁止仅看主索引或摘要判断事实。
- 从固定 `templates/judgments.json` 取得事件及来源字段，packet首次生成本轮judgments并按名单填入待审核公司；已有人工文件保留原值。将_event_template复制到events后逐项填写，major由人工填写布尔值，空模板不提交为事件。在judgments填写全部逐公司状态、缺口及人工核查字段；事件按下节review契约填写全部业务判断、原页日期及date_basis。sources每项只填写capture_id、人工核定的provider/title/source_type/published_raw、body_lines、quote_raw、locator及date_evidence。date_evidence填写所选capture的HTML或正文相对path及逐字quote_raw；原页日期未知时写 `{"status":"unknown","reason":"具体核查缺口"}` 并将published_raw设为未知。禁止以RSS时间或无关JSON-LD日期代替原页日期。
- 由assemble-review从所选capture取得URL、取得时间、原件和正文路径/哈希及本地来源ID，保留人工判断原值及日期证据。组装入口检查公司范围、capture归属、路径、正文行与引文，并记录输入判断哈希及组装结果哈希。存在未补齐索引缺口的公司保持partial；缺少人工判断时先补判断，禁止自动补事实、投资结论或完成状态。
- 将组装后的review保持approved=false、reviewed_at为空，完成实际正反向审核并写audit后再由Agent亲自批准。组装保留旧未批准草稿；已批准review及finalized运行拒绝覆盖。补抓后重新packet，更新人工判断并复核；禁止绕过原finalize审核门。

## 媒体发现规则

- 在固定 `media_sources.json` 中维护 Reuters、AP、财联社、第一财经、证券时报的媒体身份、域名、`enabled`、适用 `language` 和访问局限。使用 `google_news_rss_site_query`，将公司别名整体分组后附加 `site:` 域名限制和日期窗口。按来源配置控制启用状态和语言，禁止绑定某一轮公司名单。
- 使用本轮 `workpapers/media_sources.json` 快照执行定向发现，核对run元数据中的 `media_sources_sha256`。恢复缺少该快照的旧run时仅按既有广搜范围及查询格式继续，保留 `configuration_status=legacy_without_media_snapshot`；禁止静默读取当前媒体表扩大旧run范围。
- 将 RSS 响应字节及哈希保存到originals，将查询、目标媒体、实际RSS publisher和聚合提供方保存到 `rss_access.json`、`raw_news.jsonl` 及线索 `discoveries`。同URL合并线索时保留全部发现路径；目标媒体不等同于已核定报道提供方。将RSS标题、摘要及时间标为聚合线索，所有 `date_requires_review` 保持true，时间解析成功仅表示RSS格式可解析。本轮查询取得的线索即使RSS时刻在业务窗口外也保留，回查原页日期后再判定窗口及排除理由。
- 从线索选择实际报道，使用pages及extract保存正文和日期候选，再由Agent核对实际媒体、署名、原页发布日期、正文范围及转载归属。Google摘要不能充当正文；原页受限、跳转停留聚合页、日期未知或正文不完整时记录真实缺口并依任务规则普通浏览器重试。禁止绕过付费、登录或访问限制，禁止将RSS成功、`returned_index_leads` 或 `empty_in_index` 写为该媒体已完整覆盖。
- 在 `media_discovery_coverage.json` 核对每家公司/语言/来源的实际查询、失败和截断；`incomplete` 表示存在失败查询或仍截断的日查询，`body_coverage=not_established` 表示该记录只证明索引发现。将重试及正文访问结果一并纳入Agent数据审核，程序记录不能代替审核。

## 审核数据契约

将 `review.json` 的 `companies` 与本轮名单逐项核对，仅在完全一致时提交；禁止遗漏公司或增加名单外公司。每家公司填写覆盖范围、身份核查、新闻搜索、官方核查、正向/反向审核、去重、财务检查范围及证据入口。将 `status` 设为 `completed_with_stated_scope` 或 `partial`；存在缺口时设为partial。在审核底稿记录原文与Raw data一致性、日期及单位、来源间差异、排除及映射、财务检查适用范围。由执行者完成数据审核后设置 `approved=true` 并填写 `reviewed_at`；禁止将该审核状态作为用户批准。

`events` 每条包含：

- `company_id`、跨运行稳定 `event_id`、布尔值 `major`；同事件多来源合并一条，新进展另设稳定ID并在 `dedup_note` 关联旧事件。使用旧状态及旧底稿的ID，不另造ID绕过去重。
- `title`（概括具体事件的中文标题）、`category`（新闻分类，如并购及人才）、`fact`（详细摘要，通常2—4句，按来源补足背景、具体安排、进展、适用条件及范围）、`investment_readthrough`（执行者判断）、`next_check`、`verification`（官方披露/媒体报道/未核实线索）、`dedup_note`。在fact中保留媒体、第三方观点及未核实事项的归属与限制；禁止为扩写添加无依据事实或重复句。
- `event_date`（未知则写未知）、`published_at`（带时区ISO或null）、`date_precision`（timestamp/day/unknown）、`date_basis`。只能用核定的原页发布日期，不用RSS转载时间替代。仅日期时在 `date_basis` 说明“时刻未知”及解释时区；同日仅有日期的新闻，须在标注日期内且不晚于截止时刻取得该事件的全部对应原页，或在事件中填写已核的带时区公开上界 `public_by` 和依据 `public_by_basis`。上界不晚于截止时刻，不能将上界写成准确发布时间。无法核定时只列未核实线索并将公司标为 `partial`。未知日期只列未核实线索，不能据此确认本轮新增。
- `sources` 列表：每个来源填写 `source_id`（标为本地标识）、`provider`、`title`、`source_type`、`url`、`published_raw`、`retrieved_at`、`path`、`sha256`、`text_path`、`text_sha256`、`quote_raw`、`locator` 和 `body_lines`。将path/text_path填写为run内originals相对路径。使用 `body_lines=[起行,末行]` 指定text_path中已审核的正文范围，从1开始并包含末行；排除导航、广告及页脚，调用固定程序按行提取。核对引文逐字出现在该正文范围中；正文未核实时标为未核实线索。在底稿保留财务数据的实际单位、期间、币种和核查范围。

`exclusions` 保存被排除线索ID、理由及相关证据；摘要不能加入review中未记录的手工结论。手动数据纠错先更新审核底稿再生成。finalized后禁止静默重写原审核数据。用户要求按既有已审核事件重排汇总时，执行 `.venv/bin/python src/tasks/watchlist_news/digest.py --run <run>`，保留原汇总及事件输入哈希。用户要求依据已有原文扩写摘要时，在 `workpapers/digest_revisions/` 新建独立审核JSON及底稿；逐项核对原文后执行 `digest.py --run <run> --revision <审核JSON>`。原始资料、历史审核、覆盖及通知状态保持原值；禁止发送维护通知。新增新闻、改动事件范围或更正研究结论时，另建关联运行并执行完整审核。

为摘要扩写审核JSON填写 `approved=true`、`reviewed_at`、`base_ledger_sha256`、run内相对 `audit_path` 和 `events`。events与原审核事件逐项一一对应；每项填写 `company_id`、`event_id`、`title`、`fact`、`investment_readthrough`、`next_check` 和 `evidence`。evidence逐条保存该事件原文文本的run内相对 `path`、`sha256` 及逐字 `quote`，在底稿将新增细节关联到相应证据。保留原标题、来源URL、日期和原事件ID于既有审核数据；禁止通过扩写文件增删事件或替换来源。固定入口保存已启用审核文件的路径和哈希；后续重排复用该审核版本，禁止静默回退旧摘要。

## 输入、状态及版本

- init 调用[共用范围入口](../company_scope.py)，从 `records/companies/*.json` 读取登记身份，按[停用设置](../../../schemas/watchlist/v0.1.0/README.md)筛选。每次新轮重新读取，同轮接续只用 `originals/watchlist.json` 和 run.json 的 `watchlist_sha256`。快照包含登记身份、配置哈希、停用及未匹配名称和新闻 ID，不含公司操作记录。
- 登记名关联原新闻 ID。首次接续先按证券匹配历史 ID，必要时按各 ID 最后一次已核快照的证券或别名对照登记，冲突须核清。无历史匹配才使用对应来源表键或按登记名生成稳定 ID。保留 identifiers 原文，结构化证券提示不替代官方身份核验。来源表只维护别名和候选入口，不能增删研究主体。入口受限或身份待核实时记录缺口，保留查源依据。
- 按任务书“自选股维护请求”调整停用，禁止把输出快照写回配置。
- 在 `records/news/state.json` 保存跨运行状态，在 `records/news/runs/<run_id>/` 保存输入快照、原始网页、RSS、Raw data、审核底稿和日志。分别保存失败范围与成功覆盖；将已报未核实线索ID单独记入 `seen_unverified_event_ids`，与 `seen_event_ids` 合并查重，禁止将其标为已核实。删除或停用公司时保留历史记录。恢复同轮时使用名单快照，新一轮读取最新名单。
- 在 `output/news/<run_id>/` 仅保存最终 `自选股新闻汇总.md`。将已采纳原文、Raw data、逐公司审核结果及状态保存到 records/news；解析和调试日志留 orch。禁止生成与汇总并列的 `summaries/` 或 `news/` 子目录。维护既有输出时，将这两个目录移入对应run的 `workpapers/retired_outputs/`；保存路径映射和字节哈希，更新历史兼容链接的目标。
- 模板及代码哈希写入run.json，每阶段记录实际资产哈希。工程更新按调度协议核定已有授权及具体差额，在获授权的固定目录就地修改、验证，不另建每轮版本目录。修改依赖同步根requirements.txt。
- 所有CLI入口沿同一任务排他锁执行。collect只在该锁内并行两个独立采集输出，RSS回执和检查点由一个写入者提交；official写自己的访问记录，共享阶段日志使用进程内互斥。双方结束后再返回或传播异常，cancel/finalize及第二个CLI不能穿过任务锁。调度仍由同一线程按handbook/schedudle.md管理。

执行离线验证：`.venv/bin/python -m unittest discover -s src/tasks/watchlist_news/tests -v`。测试仅使用临时目录、合成资料和模拟通知。禁止在测试中联网、写生产状态或发送消息。

## 维护验证

验证采集或索引性能改动，或用户要求性能验证时，执行离线基准：`.venv/bin/python src/tasks/watchlist_news/benchmark.py --output orch/workpapers/<本次验证目录>/performance --repeats 3`，将占位目录替换为本轮实际路径。需要对照历史运行时，确认本次授权及其适用性后增加 `--baseline <已核定的运行目录>`。保留模拟场景、输入、结果及限制，分别报告模拟采集耗时和主索引字符／字节体量；生产token与端到端耗时按实际运行测量。

## 审核依据与缓存

`records/news/` 只保存跨轮状态、run 身份、通知回执、已采纳事件及其必要原文／审核依据。执行中候选沿 run 工作结构保存；canonical records/news 入口在 finalize 后将未采纳抓取原件、raw_news、解析索引、review_packet 和阶段日志移到 `orch/news/cache/<run_id>/`，不迁走音频或审核实际引用的原文。自动 finalize 清理只处理已完成研究的运行。自定义 --base 的清理由调用方按相同边界完成。其它预览和调试日志使用 `orch/news/`，不将其作为最终汇总的唯一事实来源。已发布回执及审核文件原字节保持，清理缓存不获得重新发送授权。
