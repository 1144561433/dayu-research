# 调度固定工程资产

在项目根目录使用 `.venv/bin/python`，执行 [定时运行协议](../../../handbook/schedudle.md)。父调度 Agent 唯一维护配置、总 state、等待和派发；任务子 Agent 保存自己的业务记录与本 run 回执。内置 Agent 工具由父线程调用，`ledger.py` 负责账本和校验，`wake_once.py` 负责单次等待及 `codex queue`。

## 首次检出

在项目根按[安装说明](../../../README.md)准备环境。运行 `.venv/bin/python src/tasks/scheduler/ledger.py --help` 核对工具，运行 `.venv/bin/python -m unittest discover -s src/tasks/scheduler/tests` 做离线验证。这些检查不建立生产账本或启动定时任务。实际调度需要支持内置子 Agent 和 `codex queue` 的父线程，按调度协议开机。

按[调度协议](../../../handbook/schedudle.md)读取 [配置](../../../config/schedule/)，仅派发时加载本轮适用的业务输入。

## 状态与文件

- `records/scheduler/state.json`：父端机器状态，保留旧字段及 `parallel.version=1` 账本。
- `records/scheduler/运行记录.md`：父端维护的可读摘要，关联机器状态、run 和业务证据。
- `records/scheduler/runs/<run_id>/manifest.json`：父端 spawn 前发布的不可变派发记录，包含定义快照、规则身份与覆盖、预期 canonical handle、哈希及回执路径；从 state.codex 固定 parent_codex 绝对路径。
- 同 run 的 `receipt.json`：该子 Agent 按任务返回一轮后发布的不可变结果。
- 同 run 的 `completion_wake.json`：完成消息的回执身份、sending/queued/failed/unknown 状态及逐次尝试证据。
- `orch/workpapers/scheduler_logs/wake.log`：单次等待和消息入队结果。

规则身份由规范化的任务相对路径、Cron 表达式、时区和生效时间生成。新规则入账前核实可展开。旧规则无法展开时，observe 和 next-wake 报出该行并继续其他规则，父端按调度协议单独核对。每条规则独立保存 `observed_trigger` 和 `last_processed_trigger`：前者表示到期触发已经原子归入 pending 或 active，后者表示对应一轮已经按任务返回。覆盖的 first/last 是该规则在闭区间内的所有命中。Cron 以配置 IANA 时区和项目 `croniter` 计算；时间保留偏移。

每个 task 只有一个 active_run。状态依次为 `reserved → running → finished`；未知派发结果、崩溃或缺回执进入 `recovery_required` 并保持互斥。新到期触发继续合并进独立 pending。撤销或替换规则的未派发 pending 保存为 cancelled，保留原时刻及原因，禁止推进已处理水位。已有 run 继续关联原规则身份。

在 `parallel.manual_requests` 按稳定 `request_id` 保存目标 task、`scope`、实际请求时刻、pending/paused/reserved/finished/cancelled状态及run关联，在对应task的 `pending_manual` 保存未派发ID。同一ID重送时保留原记录；不同任务或范围占用同一 ID 时拒绝受理。将用户明确提出的新一次执行保存为新ID。ID使用1—128位ASCII字母、数字、下划线或连字符，首位为字母或数字。Cron规则删除或改频后保留独立手动请求；删除任务文件前取消该任务未派发的请求。

停止调度时，将已有未派发手动请求置为paused；明确启动后恢复pending。停止后新登记的手动请求保持pending，只派发这些请求并保持stopped。保留Cron/startup及paused请求。纯手动manifest的coverage和startup为空；混合轮只合并预留时已到期且仍合法的Cron/startup。预留后到来的请求留到下一轮。

暂停单个任务的自动触发时，由父端在crontab中为该任务全部Cron/`@startup`原行添加`# paused: `，沿用`reconfigure`提交剩余有效规则及完整`startup_tasks`，不新增账本操作。其未派发自动触发按用户暂停原因撤销留证；已有run、父端交付及独立手动请求保持原授权。恢复只去除目标任务的暂停标记，以恢复时刻建立规则，不补跑暂停期间或已撤销触发、不重跑startup；全局stopped不因单任务恢复而启动。具体维护和等待步骤见协议第二节。

每个已接纳 run 另存 `delivery`，逐项关联 receipt.parent_delivery 的原声明、稳定 delivery_id、pending/unknown/completed 状态、真实 task_result 和证据事件。业务 finished 可以同时存在未结父端交付；业务 active 释放和新 pending 保留，后续业务轮是否受交付影响按对应任务定义判断。

## 固定账本接口

首次建账先按[调度协议](../../../handbook/schedudle.md)排除旧运行和未决副作用。仅在确属首次时，用下列 Python API 初始化，后续命令均读取已存在的状态。

1. 准备 `thread_id`、`timezone`、带时区的 `started_at`、`status`、`rules`、`startup_tasks`。获准启动时用 `running`，各规则包含 task、expression、effective_at（同 started_at）、last_processed_trigger（null）。仅手动时用 `stopped` 和两份空列表，started_at 只供等待进程核对本次控制记录，不触发启动任务。
2. 调用 `state = ledger.migrate(initial, thread_id, fresh_start=initial["status"] == "running")`，以 `ledger.write_json(path, state, exclusive=True)` 发布。读回核对归属、启动身份及状态后再操作。已有状态或写入冲突时按原账本核对，禁止覆盖或重新启动。

父端调用：

```text
.venv/bin/python src/tasks/scheduler/ledger.py <operation> \
  --state records/scheduler/state.json \
  --thread-id <已核定本线程ID> --input <操作参数JSON>
```

每个父端参数 JSON 须包含 `expected_state_sha256`，值为读取的完整 state 经 `ledger.digest` 计算的哈希。父端在同一线程串行提交状态操作；子 Agent 禁止使用父端接口。操作前后检查完整 state 哈希，发生变化则重读、核对后重新准备。命令输出新 state 哈希；reserve 同时输出 run_id、manifest 路径及预期 handle。

| operation | 参数 JSON 中的其他字段 | 执行规则 |
| --- | --- | --- |
| `migrate` | `fresh_start` 可选，默认 false | 原规则须具备生效时间和已处理水位；默认只加账本，保留全部旧字段，禁止重跑 startup。全新启动状态传 true，规则须尚未处理且生效于 started_at；已有交付声明但缺独立状态的旧 run 添加 unknown，保留已有字段和状态；重复迁移幂等 |
| `observe` | `now` | 收集截至带时区 now 的新到期事项，保持已处理水位 |
| `next-wake` | `now` | 运行中有active、pending、pending startup或可派发手动请求时，输出最近未来Cron与15分钟后核查时刻的较早者；无Cron而仍有这些业务时输出60秒后核查。业务全部返回且无待派发业务时只返回未来Cron，无Cron则null；未结父交付不单独产生等待。停止时仅为可派发手动请求或含手动请求且尚未返回的active run输出60秒核查，其余返回null。接口只计算唤醒，不写状态或产生业务触发 |
| `request-manual` | `task`、`request_id`、`now`、`scope` | 新请求归入 pending，运行中同时收集到期 Cron。仅旧待派请求补录缺失范围时附 `restore_evidence` 指向原授权 |
| `check-manual` | `request_id`、`now`、布尔 `ready`、`basis` | 仅核定原范围能否执行。`false` 时保留请求，排除出预留与唤醒。恢复须有新依据，不能改变请求或解除停机暂停 |
| `cancel-manual` | `request_id`、`now`、`reason` | 仅取消pending/paused请求并保留原因；重复取消幂等。已预留请求保留原run，按协议处理明确终止指令 |
| `reconfigure` | `rules`、`now`、`reason`；`timezone`、`startup_tasks` 可选 | rules 是全部有效 `{task, expression}`；先收集旧规则到期，保留未变规则；按当前启用的 task/表达式/时区核对全部 pending，包括旧代 carried pending，失去授权的转 cancelled 并记录原因。新规则从 now 生效；配置维护时传完整 startup_tasks |
| `reserve` | `task`、`now`、`definition_path`、`parent_agent_path`、`run_root`；可选 `run_id`、`task_context`、`manual_ids`、`include_automatic` | definition_path 须指向 task 对应的同一文件，按 task 路径读取定义快照。仅有合法pending或可派发手动请求的空闲task可预留；再次核对当前授权和请求绑定。停止时仅取手动pending。先独占发布manifest，再原子保存reserved；run_root使用上述runs相对目录，parent_agent_path使用本父线程canonical task_name。task_context保存本任务旧记录入口、输入口径及工程版本记录要求 |
| `bind` | `run_id`、`child_agent_id` | child_agent_id 使用内置工具实际返回的 canonical task_name，须精确等于 manifest 中预期 handle |
| `accept` | `receipt_path`；`supplements` 可选数组 | 核对身份、绑定、manifest哈希、Cron/startup覆盖、手动请求ID/时间/run及结果；真实返回一轮才结清对应请求和实际覆盖水位、释放active，并初始化父交付。已发布回执遗漏交付时，以supplements在同一次state保存中补入已核定事项；任一补充校验失败则不保存接纳。重复回执保留已有交付进度 |
| `deliveries` | 只有 expected_state_sha256 | 查询所有 run（含业务 finished）的 pending/unknown 交付，返回 run_id、task 和步骤状态及证据 |
| `delivery` | `run_id`、`delivery_id`、`status`、`now`、`evidence`、`reason`；`task_result`、`retry_safe` 可选 | 固定父端交付记录接口；动作前落盘 unknown，按任务回执返回后记 completed 及真实 task_result；unknown 恢复 pending 须明确 retry_safe=true 并给出任务证据 |
| `supplement-delivery` | `run_id`、`receipt_sha256`、`supplement_id`、`declaration`、`now`、`authorization`、`evidence`、`reason` | 只向已接纳run追加经当前授权及原副作用核定的遗漏父端交付，保留原回执和业务状态；同补充ID同内容幂等，冲突或已有相同声明拒绝，禁止换ID重发 |
| `recover` | `run_id`、`reason` | 保留原 run、覆盖及互斥，记录恢复原因 |
| `stop` | `now` | 先保留当前到期，再停止Cron/startup新派发；已有run和pending保留，未派发手动请求置为paused |
| `start` | `rules`、`startup_tasks`、`now`、`reason`；`timezone` 可选 | 用户明确启动已核定停止的调度时，建立新规则周期并只登记一次startup；保留未变任务停止前的pending和旧active run，将paused手动请求恢复pending |

参数 now 和结果 finished_at 都须为带时区 ISO 8601。原状态缺失、线程不符、旧规则时间缺失或版本不支持时，保留原文件并核定记录。配置语法、任务 Markdown 入口及用户授权由父端按协议先行核对；仅把有效规则传入账本，暂停行及错误写入运行记录。

Python API 对应同名函数，`recover` 对应 `recovery_required`，`delivery` 对应 `record_delivery`，`deliveries` 对应 `unfinished_deliveries`；`reserve` 返回 `(新state, manifest)`。通过固定组件计算 state 哈希：

```text
.venv/bin/python -c 'from src.tasks.scheduler.ledger import digest, read_json; print(digest(read_json("records/scheduler/state.json")))'
```

### 手动范围与触发时刻

`scope` 填已核的授权文字或固定版本入口。整项请求用 `whole`。任务须唯一指向现有文件，首次建账沿协议处理。

```json
{
  "expected_state_sha256": "<读取的state哈希>",
  "task": "config/schedule/tasks/<已有任务>.md",
  "request_id": "manual_<稳定唯一ID>",
  "scope": "<按本次授权固定对象、截止、用途和限制>",
  "now": "<实际带时区请求时间>"
}
```

`reserve` 默认取全部就绪手动请求和运行中已到期的自动触发。合并含受限请求的多个身份时，核对兼容性后显式传 `manual_ids` 数组。空数组仅取自动触发，`include_automatic=false` 仅取手动请求，其余保持待派。旧在途或已返回轮沿原 manifest 和回执核对，不补写字段。

需要逐个 Cron 时刻时，运行 `.venv/bin/python src/tasks/scheduler/ledger.py triggers --input <manifest.json>`，按输出 `triggers` 顺序传参。该操作按冻结规则和时区展开闭区间，按绝对时刻去重，不改原规则水位。手动 ID 和 startup 时刻分别取自原 manifest。

## 派发与回执

账本仅校验回执结构、身份与调度覆盖。父端调用 `accept` 前按[首次接纳核查](../../../handbook/schedudle.md#首次接纳核查)独立核验证据。

1. 父端扫描未结回执，observe 到期事项，按可用容量 reserve。每个 manifest 使用唯一 `schedule_<run_id>` 作为子 Agent 局部 task_name；预期 handle 为 `<父canonical task_name>/schedule_<run_id>`。先把 manifest 及 reserved state 持久化。
2. 父端计算并安排下一等待，核对已记录的单次等待存活及身份，随后逐个调用内置 spawn_agent，固定 `fork_turns="none"`。初始指令带完整 manifest 路径与哈希、AGENTS.md 入口、task 范围、已有本任务记录、适用协议、父端交付边界和回执要求；本任务旧记录及已核定工程授权的范围/依据通过 task_context 传入，没有工程授权时在engineering_authorization明确记录未提供，按协议第三节处理具体差额。禁止向子 Agent 传入其他任务状态。不同 task 可并行，同 task 受 active_run 限制。
3. 父端以实际返回的 canonical task_name 执行 bind。子 Agent 可直接在初始指令中取得预期 handle，先发布的回执在父端绑定后再接纳。派发返回不明时保留 reserved，使用 list_agents 在当前父子树内精确核对唯一 handle 与原 manifest，恢复原 run；禁止另建同 task run 规避未知状态。
4. 子端符合返回条件后提交以下 result。`evidence` 必须非空。证据和 `parent_delivery` 的每项为非空文字或对象。同类交付按真实对象或步骤身份区分。只有核清无父端交付事项时才可用示例中的空数组。

```json
{
  "manifest_path": "records/scheduler/runs/<run_id>/manifest.json",
  "child_agent_id": "/root/schedule_<run_id>",
  "result": {
    "round_finished": true,
    "outcome": "partial",
    "finished_at": "2026-10-26T12:30:00+08:00",
    "summary": "本轮实际完成范围与剩余事项",
    "evidence": ["本任务底稿入口"],
    "artifacts": ["本任务产物入口"],
    "blockers": ["实际缺口及受影响范围"],
    "parent_delivery": []
  }
}
```

5. 子 Agent 只调用回执接口，参数 JSON 保存到自己的 run 目录：

```text
.venv/bin/python src/tasks/scheduler/ledger.py receipt --input <本run结果参数JSON>
```

该接口从 manifest 取得 receipt 路径，独占原子发布完整回执；重复调用只接受完全相同内容。发布后立即调用 `codex queue --thread <manifest.parent_thread_id> --message <完成消息>`，在本 run 的文件锁内保存入队证据；使用 manifest.parent_codex，旧 manifest 缺此字段时从 PATH 查找 codex。消息只携带 run_id、canonical handle、manifest 哈希及 receipt 入口。

子 Agent 核对接口输出的 completion_wake 状态。queued 返回码为0；failed 或 unknown 返回码为1，原业务回执保持已发布。使用原结果参数 JSON 重试失败或未知的完成回报，保留原 finished_at；禁止重跑业务或改写回执。queued 的同一回执重复调用直接返回既有记录。子 Agent 最终答复返回 run_id、canonical handle、manifest 哈希、receipt 入口及入队状态。父端收到完成消息立即对账、执行已授权交付并汇报，保留仍有效的未来等待；禁止延至下一次 Cron。消息只作为核查入口，禁止以入队成功代替 durable receipt 接纳或交付确认。

6. 每个父端回合（含服务重启及上下文恢复）扫描所有未结run的receipt，并调用deliveries查询所有run（包括业务finished）的未结交付；无有效回执的active run按[在途子任务核查与重启恢复](../../../handbook/schedudle.md#在途子任务核查与重启恢复)核对原canonical Agent实际状态和任务进度，不能把账本active当作运行证据。核对完成回报失败或未知的原回执与入队记录，按同一身份恢复回报并保留去重；等待目标使用next-wake的当前状态结果。有效回执以accept提交原manifest覆盖并结清对应手动请求，后续pending保留；业务partial/blocked的一轮结清后，后续Cron按任务自己的重试规则运行。
7. 缺Agent句柄、缺回执、绑定不符或业务轮副作用不明时保留原active并记录recover；核对已有canonical handle、原manifest、任务进度及副作用，恢复同一run。终止子任务须按用户明确请求，逐项核对handle、run_id和manifest；停止调度后保持Cron/startup派发关闭，仅按手动核查条件继续等待。

## 父端交付记录

父端按任务声明、当前授权及任务自己的回执条件执行各 delivery_id。步骤尚未尝试时保留 pending；任何可能产生副作用的动作前，先调用 delivery，将状态记为 unknown 并原子保存动作意图及证据。参数示例：

```json
{
  "expected_state_sha256": "<读取的state哈希>",
  "run_id": "<run_id>",
  "delivery_id": "<deliveries返回的步骤ID>",
  "status": "unknown",
  "now": "2026-10-26T12:31:00+08:00",
  "evidence": ["本任务动作意图及回执记录入口"],
  "reason": "动作前持久化"
}
```

动作后核对任务自己的回执和返回条件，使用 completed 并提交非空 task_result 对象，保留该任务真实返回状态及确认事实。completed 表示步骤已按任务返回；任务允许的 submitted 等返回可以结清该步骤，禁止据此改写真实外部确认状态。后续补证以 completed 事件追加，禁止回退状态或再次执行已结步骤。

父端中断后，pending 表示账本尚未进入动作阶段；unknown 表示副作用待核清，先按原任务证据恢复，禁止自动重复动作。只有任务证据证明原动作未生效且仍获授权时，才记录 pending、retry_safe=true、原因和证据；下一次实际动作仍须先落盘 unknown。记录接口保存逐步事件，相同事件幂等，未知状态和其他任务的结果分别保留。单个交付缺口保留独立状态，后续研究轮按任务自己的规则执行。

### 遗漏交付的补核入口

父端先按协议核定原轮已返回、确有遗漏、当前授权仍覆盖，以及原通知/登记副作用。`authorization` 保存已有授权的原话或证据入口，`evidence` 保存遗漏及原副作用核对入口；程序不能用这些字段创造授权。未核清副作用、缺少授权或仅收到迟到消息时，保留阻塞，禁止新增步骤重发。已做完的动作只补登记真实结果。

`supplement_id`沿用手动请求ID字符规则，标识同一遗漏，重送保持身份和内容。`declaration`是含非空action的任务对象，不包含私密号码。原回执尚未接纳时，将每项 `supplement_id/declaration/now/authorization/evidence/reason` 放入accept的 `supplements` 数组；run_id和receipt_sha256由固定入口从该receipt取得，接纳及全部补充一次性保存。已接纳时单独调用supplement-delivery，显式传原run_id及已接纳receipt_sha256。相同补充的重送不回退已完成交付，不重写首次补核时间。

补充记录附在原run.delivery，delivery_id为 `supplement_<supplement_id>`，初始pending，保留原回执哈希及补核依据。按现有delivery接口先unknown再completed并记录真实task_result。`deliveries`包含这些步骤，当前父回合按授权立即处理可执行交付；未结补充交付不单独产生核查等待，后续正常Cron、用户输入或父线程接续时继续对账。保持原启停状态、Cron/startup水位和业务执行状态。补充不允许复活cancelled或未接纳的run，不改任何manifest/receipt文件。

## 单次等待与验证

直接复用 `wake_once.py`，依次传入带时区触发时间、当前线程 ID、Codex 绝对路径和续跑消息。父端以项目 Python、项目根目录工作目录和 `start_new_session=True` 启动，stdin 为 DEVNULL，stdout/stderr 追加 wake.log。新等待同时传`--state <state绝对路径> --epoch <原started_at>`，两个参数成组；现存四参等待沿原身份运行至结束。每次至多一个本线程等待；保存 PID、启动时间、完整参数及脚本哈希并核对进程身份。每个进程按最长60秒间隔等待，调用 `codex queue`（30秒超时）一次后退出。

发送前guard只读账本，沿现有`next_wake`校验版本和停止/手动核查语义。不同所有者/周期，或已登记不同目标与不同非空PID的替代等待时取消旧等待；状态为 stopped 且 `next_wake` 返回空时也取消。替代身份须由父端在成功启动、核对存活和完整参数后保存。结清但仍是唯一等待，或目标变化却无替代PID时仍入队，让父端补建未来Cron。缺失/坏账本或依赖不可用时日志报错并仍入队原线程；不把缺失当完成。guard不写state、不读业务产物、不调用Agent。取消的日志明确“未入队”；queue失败仍抛出并保留退出信息，不自动重试或标任务完成。

`next-wake`的15分钟核查上限由固定账本计算；内置Agent核验、恢复及进度判断仍由父端执行，等待脚本不调用Agent或执行业务。完成回调优先立即处理；兜底消息注明在途核查，收到后仍只由observe收集真实Cron；不把唤醒时刻登记为业务触发。仍有待执行或在途业务时，已有等待只有在身份/存活有效且目标不晚于当前next-wake结果时才可保留，远于核查上限的原Cron等待须核验后重排。最后一轮业务接纳且无待派发业务后，父端处理当前可执行交付，核验并终止尚未到期的核查等待，切换到下一真实Cron；无Cron则停止等待。未结pending/unknown交付仍可查询，不因它们继续周期唤醒，也不伪造结清。父端在切换前中断时，既有唯一timer仍可唤醒一次恢复未来Cron；迟到消息不延续核查链。

例行或迟到核查沿协议轻量路径：只查未结run的receipt和所有run未结delivery、原canonical实际进度及真实Cron到期，不逐轮重哈希已接纳且交付结清的历史材料。无变化仅记必要运行记录；新回执和异常仍按原条件验收和汇报。guard与queue间的竞态不能撤回已入队消息，由父端按当前状态去重；不把核查目标当业务水位。

保留历史运行目录中的旧脚本，调用固定工程入口启动新等待。工程资产纳入版本控制；状态、日志和产物按协议保存到运行目录。

```text
.venv/bin/python -m unittest discover -s src/tasks/scheduler/tests -v
```

测试使用临时目录、模拟时钟、假Agent handle及替换的queue调用，检查迁移、并发资格、同task互斥、pending合并、回执与交付幂等、完成回报恢复、规则维护、停止、startup去重和单次等待（含四参兼容、guard取消、唯一等待结清恢复、坏账本仍唤醒）。另核对手动请求重送、忙时排队、与Cron合并、停止时单次执行、取消、旧回执精确哈希及CLI完整回执链路。

## 已终止运行收尾

`close-cancelled` 是父端操作，仍须 `--state`、`--thread-id`、`--input` 和 `expected_state_sha256`。参数为：`run_id`、已绑定的 `child_agent_id`、`manifest_sha256`、带时区的 `now`、`user_instruction`（原话及入口）、`evidence`（身份/停止/副作用证据数组）、`completed_scope`、`cancelled_scope`、`child_stopped=true`、`side_effects_resolved=true`。未完成任何内容时 completed_scope 明确写“无”。布尔值及工具成功不代替父端核实。

此操作不停止 Agent，只在已停止且副作用已核清后将当前未完成 run 记为 `cancelled`，保留取消证据并清除 active_run；绑定手动请求记 cancelled，原 Cron/startup 覆盖留在取消历史，不推进 last_processed_trigger，不回填 receipt。之后的 pending 不动。相同收尾幂等；不同收尾拒绝，finished run 不可改为 cancelled，取消后的 bind/accept 拒绝，recover 不复活它。若已有合法完成回执应先按正常流程核对，禁止以取消绕过应处理的交付。


已预留但经证据确认从未派发或从未创建子任务时，使用同一操作，传 `child_agent_id=null`、`child_not_created=true`、`child_stopped=false`，仍须 `side_effects_resolved=true` 及原 run/manifest 身份、用户原话和实际未创建证据。原实际子身份保持 null，不得为收尾虚构 bind 或 receipt。两个分支只能选一个；已有实际子任务必须先核定实际身份并绑定、确认停止，再使用 child_stopped 分支。仅有未绑定、线程列表未显示或 spawn 报错，均不能证明从未创建；结果未知仍保持互斥。参数不替代父端对调用记录、创建结果和副作用的核查。

旧已发布 manifest／receipt 的路径属于原身份，迁移不改其字节或哈希；固定入口通过 `schemas.persistent_paths.record_path` 将既有持久地址解析到 records，且不回读旧 orch 副本。新派发的 run_root 直接使用 `records/scheduler/runs`。该解析不改变停止／取消／发送状态，不触发重派或重发。
