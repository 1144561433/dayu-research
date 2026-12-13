# 财报披露计划存取约定 v0.1.0

按 [schema.json](schema.json) 读写项目根目录的 `records/disclosure/财报披露计划.json`。每条记录对应一家公司的一个财务期间及资料或披露事件。准入、更新和退出见[计划披露记录](../../../handbook/财报下载.md#计划披露记录)。

| 字段 | 保存与读取要求 |
| --- | --- |
| `updated_at` | 文件最近更新时间，使用带时区的ISO日期时间 |
| `items` | 计划数组；没有计划时保存空数组 |
| `id` | 唯一且稳定的本地计划ID；改期、改名或更新状态沿用原ID |
| `company` | 公司全称、项目根目录相对的归档目录、证券代码与市场；证券代码使用字符串并保留前导零 |
| `period` | 实际财年、Q1/Q2/Q3/Q4/H1/FY及期间结束日；可用`label`补充公司原期间表述 |
| `target` | `category`使用R/P/M/F/filing/event，`name`具体区分公告、申报、活动、文字稿等目标；不同市场独立发布的同类资料在名称中区分披露市场 |
| `planned_release` | `date`保存官方日期或null；`time_text`保存官方时间原文或null；`timezone`保存官方时区表述或null |
| `status` | 当前计划使用待确认日期、待披露、到期待核查、已披露待取得、已取消之一；读取历史文件时兼容已完成，核实退出条件后从当前计划移除 |
| `last_checked_at` | 最近实际核查日或带时区时间；保留真实可得精度 |
| `references` | 保存官方URL及项目根目录相对的来源清单、底稿或已验证文件入口，至少一项 |
| `notes` | 保存必要原文、定位、限制及独立标明的执行假设；详细历史依据关联底稿 |

未知日期、时间及时区使用JSON `null`。禁止用“未知”、空字符串、零或估计日期替代。分别保存不同资料的计划，禁止将活动日期套给未核定日期的配套资料。

多地上市时，`company.securities` 保存证券身份；按 `target.name`、`notes` 及 `references` 核定本条目标的实际披露市场或共同事件。写入时保存该范围及官方依据；读取时范围仍有歧义的，只报告该条目的输入缺口。禁止将公司全部证券自动转为下载目标；同一文件在多个官方入口发布时保留入口关系并复用文件。

未知日期用 `null`，不能用它标记目标是否存在。把“约16:00”“盘后”等原文保存在 `time_text`。时区换算、市场时区假设及实际执行门槛留在调用方审核底稿，禁止把假设或查询时刻写成官方计划。

按`id`更新已有条目；新增前按公司目录、财年/期间、目标类别和名称查重。同一目标改名时沿用原ID。不同资料或事件分别保留。将“本次无待披露事项”的结论写入对应任务清单或底稿，禁止创建虚构计划条目。

## 并发提交

所有写者使用 [update.py](update.py) 提交本次已核条目变更，禁止直接覆盖共享计划。变更文件是数组，每项为 `{"id":"稳定ID","before":完整原条目或null,"after":完整新条目或null}`；新增的 before 为 null，删除的 after 为 null。按本次实际核查范围准备，禁止携带其他公司的内容或用空 before 绕过冲突。

```bash
.venv/bin/python schemas/disclosure-plan/v0.1.0/update.py \
  --plan records/disclosure/财报披露计划.json \
  --changes orch/workpapers/TASK/plan_changes.json --at '2026-11-02T10:00:00+08:00'
```

工具在同目录稳定锁 `.财报披露计划.json.lock` 内重读、逐 ID 比较 before、合并、校验、原子替换并读回。其他 ID 的并发更新原样保留；相同结果重送幂等，同 ID 内容已变则拒绝整批，先核对该条再提交。锁文件禁止删除或替换，进程退出自动释放锁。结构通过不替代日期、来源或删除条件核验。不预先协商人工写入窗口；无法核定的条目冲突按下载协议报告用户或其当前指定的协调者。

计划退出用 `after: null` 提交。提交前核实[退出依据和留存](../../../handbook/财报下载.md#计划披露记录)。

使用配套校验器完成JSON语法、日期格式、字段结构、重复键、重复ID和重复目标检查。结构校验通过后，执行者仍须核定官方依据、状态与实际取得结果。

```sh
.venv/bin/python schemas/disclosure-plan/v0.1.0/validate.py records/disclosure/财报披露计划.json
.venv/bin/python -m unittest discover -s schemas/disclosure-plan/v0.1.0 -p 'test_*.py' -v
```

程序可复用`parse_plan(bytes_or_string)`，失败抛出ValueError；`validate_plan(object)`返回错误列表。契约版本由本目录固定。示例见 [example.json](example.json)，公司与来源均为虚构。
