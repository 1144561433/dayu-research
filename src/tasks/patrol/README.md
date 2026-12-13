# 巡查通信与提醒工具

本目录实现可选的 Codex App Server／CLI 适配，现有通知及提醒命令要求相应环境。选用其他通信入口时，分别核验消息收发和自动提醒能力。

供 `handbook/巡查与指导.md` 的主 Agent 使用。先按协议核定授权、当前负责人、轮次及有效范围，在固定归属锁内建立或接续唯一控制记录；工具使用该记录，不创建业务任务或新的巡查控制台账。

主 Agent 采用本入口完成日常通知、收件核对及提醒。已有工具与接口版本仍适用时复用已验操作；接口变化、连接失败或工具未覆盖的操作，再核官方 App Server 文档及运行环境。业务协议中的授权、隔离、节点、技术恢复和停止规则由主 Agent 执行。

## 控制输入

`--control` 使用本项目 `records/patrol/` 下的唯一 JSON 控制记录；`--owner`、`--cycle` 显式传入本次已核负责人和轮次，不从历史默认值推断。保留当前记录的其他字段；工具只更新通信及提醒字段。最小相关字段：

```json
{
  "main_thread": "MAIN_THREAD_ID",
  "cycle_started_at": "2026-11-11T11:00:00+08:00",
  "lifecycle": "active",
  "companies": {"公司名": {"thread_id": "EXECUTION_THREAD_ID"}},
  "transport": {
    "kind": "codex_queue",
    "codex": "/ABS/VERIFIED/codex",
    "socket": "/ABS/RUNNING_APP_SERVER_SOCKET"
  },
  "scope": "本轮实际范围和授权边界",
  "resume_path": "/ABS/PROJECT/records/patrol/CURRENT/恢复与巡查.md",
  "enabled": false,
  "interval_seconds": 1800,
  "next_wake_at": null
}
```

示例值替换为实际输入。Codex 路径用当前环境核定的可执行文件；socket 从当前客户端或已验运行实例的连接记录取得，并核对实际可达性。只连接已运行的 App Server。底层使用 `websockets.sync.client.unix_connect` 完成 WebSocket 握手，随后 `initialize`、`initialized`；禁止向 Unix socket 直接写 JSONL。依赖已列于根 `requirements.txt`。

`companies` 的键与 `--company` 都指向同一个收件线程，消息中也写明该键。同一公司有多个任务时用公司名和任务 ID 区分，非公司任务用任务名和 ID。保留原通知对应的键和线程，接替线程使用新键，以便按原绑定回读。

### 控制记录写入

主 Agent 和工作器的所有控制写入使用同一 `schemas.file_transactions.locked(control_path)`；控制为 `timer.json` 时，数据锁为 `.timer.json.lock`。锁内重读并核对负责人、轮次及实际状态，仅合并本次字段，原子保存、读回后释放。日常更新使用以下入口；`update` 回调只处理当前字典，禁止在回调中调用网络或再次取得该锁：

```python
from src.tasks.patrol.core import Control

control = Control('/ABS/PROJECT/records/patrol/CURRENT/timer.json', 'MAIN_THREAD_ID', 'CYCLE_ISO')
control.update(lambda current: current.update(last_reminder_received={
    'wake_id': 'ACTUALLY_RECEIVED_ID', 'received_at': 'ACTUAL_RECEIPT_ISO'
}))
```

新建或更换负责人、轮次时，先持有项目固定 `records/patrol/patrol_owner.lock`，再取得上述控制数据锁；在锁内按用户实际指令重读并更改归属。已有控制可用旧负责人及旧轮次构造 `Control`，通过 `update(..., stopped=True)` 原子交接。全新控制在数据锁内用 `schemas.file_transactions.write_json` 创建。保留旧通知的负责人、轮次及消息身份。普通状态更新不取得归属锁；持有控制数据锁时禁止反向等待归属锁。工作器终身持有的 `timer.lock` 仅作单实例锁，禁止把它用作控制写锁。

## 主 Agent 单次通知

消息先保存为本公司通知文本；包含发送方主 Agent、公司/任务、来源主线程、轮次、实际节点及固定回报命令。禁止夹带跨公司名单或主控制记录入口。首次对接固定要求执行者使用：

```sh
/ABS/VERIFIED/codex queue --thread 'MAIN_THREAD_ID' --message '<本公司节点摘要及证据入口>' --resume
```

主 Agent 发送通知：

```sh
.venv/bin/python -m src.tasks.patrol \
  --control /ABS/PROJECT/records/patrol/CURRENT/timer.json \
  --owner MAIN_THREAD_ID --cycle 'CYCLE_ISO' \
  notify --company '公司名' --key 'TASK-contact-01' \
  --message-file /ABS/PROJECT/records/patrol/CURRENT/messages/company.txt
```

同一逻辑通知固定一个 `--key`。工具锁内登记负责人、轮次、目标、原文哈希、稳定 `clientUserMessageId` 和发送意图；同轮同 key 重调用返回已存状态，相同消息换 key 被拒绝。旧轮次记录保持原身份，新轮次使用新 key；禁止用旧接受回执证明新轮次已对接。核目标线程实际 cwd 属于本项目后，运行中使用绑定最新 `expectedTurnId` 的 `turn/steer`，在线空闲使用 `turn/start`；未加载或未知状态不发送、不自动 resume，不改模型或权限。失败或结果未知保留原记录，不自动重试。运行轮次可用 `--purpose contact` 或 `guidance`。控制记录确认该轮次已停止后，使用 `--purpose stop` 发送停止告知。

完整记录位于控制的 `communications[key]`，发送尝试另留 `communication_receipts/<clientUserMessageId>.json`，即使轮次被替换仍保留回执。服务端接受只记 `server_accepted_pending_receipt`。

```sh
.venv/bin/python -m src.tasks.patrol \
  --control /ABS/PROJECT/records/patrol/CURRENT/timer.json \
  --owner MAIN_THREAD_ID --cycle 'CYCLE_ISO' readback --key 'TASK-contact-01'
```

`readback` 在原线程、原轮次分页查实际消息，优先按 `clientId` 匹配发送身份。候选没有 ID 时，读完所有页且完整原文仅有一处匹配才可据文确认。ID 冲突或无法区分时保留待核，禁止自动重发。运行中投递结果未知时，使用发送前绑定的 `expectedTurnId` 核查，未命中仍保留原状态。空闲线程启动结果未知且未确认轮次时，先核实实际轮次。消息进入上下文后记录 `received_pending_agent_confirmation`。主 Agent 从实际关联的回复或节点报告确认承接。

工具不会迁移既有队列、恢复业务或重新派发。需处理此类情况时，主 Agent 按巡查协议核对原消息、当前状态和具体授权；接口缺能力时保留复现及回执，按实际授权扩充工具，不删除发送记录或换 key 绕过未确认状态。

## 单实例提醒

沿用唯一控制及相邻 `timer.lock`（控制文件为 `timer.json` 时），先确认原实例已停止或复用仍正常的实例。主 Agent 锁内将当前轮次的 `enabled=true`、`next_wake_at` 设为带时区的短时自检时间，并设置：

```json
{
  "startup_probe": {"id": "NEW_UUID", "status": "pending"},
  "startup_acceptance": {"verified": false, "state": "awaiting_real_receipt"}
}
```

在已获许可的后台运行环境执行下列工作器，使用当前轮次独立日志并记录实际启动 PID；例如通过环境提供的后台进程管理方式启动该命令：

```sh
.venv/bin/python -m src.tasks.patrol \
  --control /ABS/PROJECT/records/patrol/CURRENT/timer.json \
  --owner MAIN_THREAD_ID --cycle 'CYCLE_ISO' remind
```

工作器持有单实例排他锁，写入实际 PID 和轮次，只用 `codex queue --resume` 发给绑定的主线程；不发公司任务。发送前在控制的 `reminder_delivery` 持久保存负责人、轮次、计划时点、稳定提醒 ID 和 `sending` 意图，才调用发送命令。成功返回后保存回执，并按 `interval_seconds`（默认由主 Agent 设1800）安排下一次。`wake.jsonl` 保留各次结果；控制分别记录 `last_send`、`last_enqueued`、实际收件及实际巡查完成。

重启遇到未决 `sending`、发送超时或异常时，将该意图保留为 `send_result_unknown`；失败或未知均记录提醒异常、清空 `next_wake_at` 并退出工作器，保持巡查 `lifecycle`。主 Agent 核对原 ID、原消息及发送回执，禁止自动重发该到期提醒。已核入队的意图记 `queued`；证实未发送的意图记 `not_sent_confirmed`，保存核对证据后才可安排一次新的自检。结果仍未知时保留原意图，不通过新 ID、另一进程或渠道绕过。修复并安排未来提醒后，对原轮次重新验收；禁止补执行漏过的公司巡查。权限不足按环境审批，不建立第二实例。

主 Agent 实际收到 probe 后，核负责人、轮次和 lifecycle，保存提醒 ID、实际收件时间，核对进程身份、单实例锁、正式发送渠道和下一次时间，再标记 `startup_acceptance.verified=true`。仅入队时保持待收件验收；禁止从队列列表推定主线程实际收到。自检不触发公司巡查。

停止时按协议在控制中写明停止依据，将 `lifecycle=stopped`、`enabled=false`、`next_wake_at=null`。工作器等待期间每至多15秒检查当前轮次和状态；发送期间等本次命令返回或45秒超时后检查并退出。主 Agent 核对原进程退出及锁释放。旧轮次或旧负责人结果不会覆盖新轮次；已排队提醒仍须按其原轮次忽略。

## 验证和异常

验证命令：`.venv/bin/python -m unittest discover -s src/tasks/patrol/tests -v`。测试覆盖负责人/轮次隔离、项目边界、在线状态、同通知去重、超时不重发、分页收件核对、queue方向、停止与轮次竞态。

通知 CLI 的退出码0仅表示本次通知已有服务端接受或收件记录，完整状态以输出及控制记录为准；退出码1表示未发送、结果未知或运行错误。实际承接由主 Agent 核定。提醒工作器退出不能单独证明巡查已停止，启停以控制中的指令依据为准。

接口依据：[官方 App Server 协议](https://learn.chatgpt.com/docs/app-server#protocol)、[运行中投递](https://learn.chatgpt.com/docs/app-server#lifecycle-overview)。接口升级时复核本工具并记录实际版本及验收，不让公司执行者自行摸索通信。
