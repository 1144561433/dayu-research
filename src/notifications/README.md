# 通知工程资产

通用的本机通知交付 API：按稳定身份持锁、发送前落盘、保守防重、脱敏回执及 iMessage 传输适配。只使用标准库和项目 `schemas/file_transactions.py`；运行项目 `.venv/bin/python`。不依赖新闻模型、名单、研究状态或 `research_tools`。

通知是可选能力，仅在明确授权的通知任务中接入本模块；未启用时不影响研究和产物交付。`IMessageTransport` 仅用于 macOS；选用时核验实际权限、当前 `imessage` 函数及返回状态，按实际送达证据登记通知结果。其他系统可不启用通知，或显式接入符合 `Transport` 的其他实现。

## 调用方的责任

调用方决定通知是否获授权、接收人、用途、正文和业务完成条件。`authorized=True` 是调用方对已有授权的明确声明，程序不能凭布尔值创造授权。收件人只能从本任务已授权上下文在内存取得，不从联系人、其他线程或磁盘会话历史猜测。

选用 iMessage 时，调用前按原任务要求核对当前 `imessage <to> <text>` 函数接口及已审核结果；其他传输核对其实际接口。传入实际已核验产物的 SHA256。新模块核对文件字节，不审核研究或财务语义，也不认定入库、冻结或交审完成。不得在 key、store、产物路径、日志或异常信息中放收件人；不以号码或号码哈希当去重身份。

稳定的 `store + key` 共同标识一次通知：同一运行、同一通知用途必须始终使用同一个组合，恢复时也如此。key 以 ASCII 字母开头，其余为字母、数字、下划线、短横线和点，最长128字符。例如 `news-20261106T080000-completion`；不要用随机新 key 重试。

## Python API

在项目根目录调用。以下为业务适配函数，**不会自行执行发送**；只有原任务实际获准通知时，由该任务调用：

```python
from src.notifications import IMessageTransport, read_receipt, send_once

def submit_result_notification(*, store, stable_key, message, recipient,
                               reviewed_artifacts, notification_authorized):
    # reviewed_artifacts: {已审核产物的绝对Path: 已核定SHA256}
    receipt = send_once(
        store, stable_key,
        message=message,
        recipient=recipient,  # 仅内存；禁止记录此调用的实参
        artifacts=reviewed_artifacts,
        transport=IMessageTransport(timeout=60),
        authorized=notification_authorized,
    )
    return receipt  # 按 status 分支；函数返回不等于发送或送达成功

def reconcile_notification_status(store, stable_key):
    # 业务展示或父端交付更新失败时，可反复读取，不再发消息。
    receipt = read_receipt(store, stable_key)
    return None if receipt is None else receipt['status']
```

`send_once` 要求至少一个 `{path: sha256}` 结果产物，第一次发送和获准重试前核对文件可读及字节一致。身份绑定 key、传输名、消息 SHA256 和规范化的产物路径/SHA256；同一 key 的身份变化报错，保持原回执。终态恢复核对记录身份并返回既有状态；追查状态调用 `read_receipt`。

`read_receipt` 返回已校验回执或 `None`。它使用同一个持久锁，可能创建存储目录及锁文件，但不调用发送、不改通知状态、不写业务 state。

## 状态和恢复

回执：`<store>/<key>.json`。稳定锁：同目录 `.<key>.json.lock`，不要删除或替换锁文件。存储依赖支持 `flock`、原子替换及 fsync 的本机 POSIX 文件系统；不承诺分布式文件系统或恶意外部写入者下的防重。

| status | 含义 | 再次调用 |
| --- | --- | --- |
| blocked_missing_recipient | 未调用传输；缺少收件人 | 原授权仍有效、补齐收件人后可尝试 |
| sending | 已持久记录发送意图；可能仍在发送，也可能中断 | 返回原回执，禁止自动再次发送 |
| submitted | 适配器确认已提交请求 | 返回原回执；不等于送达 |
| unknown | 超时、未知异常、确认不完整或无效适配器返回 | 返回原回执，禁止自动再次发送 |
| not_sent | 适配器明确确认调用前失败 | 默认返回原回执；经调用方核实和纠正后，显式 `retry_not_sent=True` 最多重试一次 |

若 not_sent 后又缺少收件人，保留原 not_sent 及尝试历史，不重置重试次数。未经授权调用、非法入参、坏 JSON、重复 JSON 键、未知版本/字段/状态、身份冲突和产物不匹配均拒绝，不调用传输。

每次可能产生发送副作用前，将 `sending` 原子写入并 fsync；随后记录返回状态。发送后回执写入失败可能留下 `sending`，恢复时继续阻断，不能推定没有发送。KeyboardInterrupt、进程被终止等也可能留 `sending`。本版本不提供 `force`、重置、解锁后重发或 unknown 自动重试入口；确需消除不确定性时由原调用方查明实际外部事实，另行明确操作，不手改状态绕过保护。

通知回执是本模块唯一状态真源。业务展示和调度父端交付只是投影，由调用方读取回执更新；更新失败不影响回执，也不触发重发。`created_at/updated_at` 与每次 `started_at/finished_at` 各自记录实际阶段，不作为送达时间。`delivery_confirmed` 始终为 false。

## 传输和隐私

`IMessageTransport` 在非 macOS 系统上直接返回 `not_sent/interface_unavailable`，不启动 shell。macOS 上使用当前本机 `/bin/zsh -ic` 中的 `imessage` 函数，外层 argv 只有固定程序和进程标签。收件人和正文通过 NUL 分隔的 stdin 传入，拒绝输入中的 NUL；不把用户文本拼成 Shell 程序。回执不保存收件人、收件人哈希、正文、原始 stdout/stderr 或异常文本。

固定 wrapper 仅将 `imessage` 调用自身的返回码0及成功短语 `已提交 iMessage 发送请求` 转换为 `submitted`，普通启动输出不作确认。缺少函数、Popen 创建失败为 `not_sent`；**进程启动后的通信错误（包括 OSError）**、超时及其余未知响应为 `unknown`。异常/取消时只清理本适配器创建的进程组，限时等待；不操作 Messages 应用。不推断超时或清理意味着已提交消息没有送达。

外层改用 stdin **不保证用户自定义函数及其内部 AppleScript/子进程也不使用 argv 或日志**。由获授权调用方核查实际接口。工具不承诺消息送达。

可通过 `Transport` Protocol 提供其他测试替身或适配器，使用 `TransportResult` 报告传输事实。`not_sent` 只能用于能证明未提交的调用前失败，不能用于网络超时或无确认。现行接受的 status/reason 配对见 `transport.py`、`core.py`；返回不符或抛普通异常一律视为 unknown。本包管理回执时统一使用持锁的 `send_once`。

## 从原入口复用的边界

通知入口和回执由调用任务指定。已有持锁、发送前落盘和防重的固定入口时，只能在原入口和原回执下复用传输适配器。禁止另建发送身份、并行发送或迁移原轮。

接入前检查原通知记录及调度交付状态。已发送、sending、unknown 的旧运行禁止换 store/key 重新发送；已有旧流程的运行继续按其原回执处理。本包不把“新 store 没记录”解释为旧任务没发送。接入业务 state 时从本包回执同步真实状态，不把 submitted 改成 delivered，不因显示 pending 而调用旧入口补发。原任务配置禁用时调用方跳过发送。

对子任务完成的 Codex queue 唤醒，保留 scheduler 现有独立机制。其 receipt 接纳/入队可重试规则与用户消息不同，本模块不接管调度、不建立 timer。

## 验证

```text
.venv/bin/python -m unittest discover -s src/notifications/tests -v
```

测试使用临时文件、合成收件标记、替身发送，涵盖线程和进程并发、持久化失败、取消/超时、重试上限、损坏回执、身份及产物冲突、脱敏和业务状态对账。wrapper 测试使用 `/bin/zsh -dfc`，禁用 rc 文件并现场定义假的 imessage 函数；没有真实消息、网络或 AppleScript。
