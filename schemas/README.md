# 数据 schema

这里只存放可复用的结构契约、说明、虚构示例和校验工具，纳入 Git。官方原件放在 `1财报/`，入库数据放在 `data/`，来源清单放在 `records/source_manifest/`，已交审版本和必要依据按[持久记录白名单](../AGENTS.md#records-持久记录白名单)归档，缓存及运行日志放在 `orch/`，最终报告默认放在 `output/`。

- [公司当前登记 v0.1.0](company-registry/README.md)：七项操作的当前状态、日期、简短执行缺口及依据入口；替代 Markdown 登记。
- [研究数据存取 v0.2.0](research-data/v0.2.0/README.md)
- [JSON Schema](research-data/v0.2.0/schema.json)
- [估值结果 v1.2.0](valuation-result/README.md) 规定估值报告同版 JSON 的证券与报价口径、经营条件、主估值标记、敏感性测试、方法、每股回报和回本结果。兼容 v1.0.0、v1.1.0 旧结果。
- [旧草案 v0.1.0](research-data/v0.1.0/README.md)
- [Raw 入库资格 v1.0](raw-admission/v1.0/README.md)：完整原披露集合的分类、批准、限制附注与实际内容核对。
- [Normalize 判断 v0.2.0](normalize/v0.2.0/README.md)
- [读取附注 v0.1.0](reading-notes/v0.1.0/README.md)：`data/reading_notes/<公司简称>.json`，保存可独立读取的使用限制、口径变化、有效用户选值及来源公开依据。
- [登记公司停用设置与兼容股票列表 v0.1.0](watchlist/v0.1.0/README.md)：`config/watchlist.json` 的结构、读写约定及完整校验器。
- [财报披露计划 v0.1.0](disclosure-plan/v0.1.0/README.md)：`records/disclosure/财报披露计划.json` 的结构、读写约定及校验器。
- [股东大会到期下载跟进 v0.1.0](shareholder-meetings/v0.1.0/README.md) 仅跟进年度股东大会、临时股东大会及其会议资料，按场次独立于财报披露计划。
- [股东大会资料 v1.0.0](shareholder-meeting-catalog/v1.0.0/README.md) 对应财报任务交付的已核股东大会资料清单及 Markdown 视图。
- [公司公开活动资料 v1.0.0](ir-public-events/v1.0.0/README.md) 对应累计清单的场次身份、稿件与录音版本和 Markdown 视图。

版本目录标识各自 schema 的契约版本。研究数据按 `research-data` 保存，Normalize 判断按 `normalize` 保存，读取附注按 `reading-notes` 保存。三类文件均在 `data/` 增量保存当前内容。将读取所需的最终说明及有效用户选值保存在读取附注，保留决定所绑定的版本及必要依据于 `records/reviews/<任务ID>/`，过程草稿写入 `orch/`；`orch/` 不可用时，仍从 `data/` 返回原值、批注和有效选值。财报提取任务执行 [财务数据提取协议](../handbook/财务数据提取.md)；Normalize 判断执行 [Normalize 协议](../handbook/Normalize.md)。

按 [存取说明](research-data/v0.2.0/README.md#目录文件名与读取) 使用可读的对象目录和来源文件名；按数据包内的稳定 ID 识别、复用和增量更新数据。

新增原披露及其他研究数据使用 `research-data/v0.2.0` 的结构契约、校验器及增量候选包工具。将 `research-data/v0.1.0` 用于识别旧草案数据；旧包迁移按研究数据 v0.2.0 存取说明执行。

Normalize 当前判断使用 `normalize/v0.2.0`，保存到 `data/normalize/<公司简称>.json`。原披露数据读取及校验单独识别此目录，禁止将 Normalize 文件当作财报来源包。

读取附注使用 `reading-notes/v0.1.0`，保存到 `data/reading_notes/<公司简称>.json`。按对应公司完整原披露集合校验覆盖、主体及引用；禁止将读取附注当作原披露或 Normalize 数据包。

## 正式数据发布

业务文件保存统一使用 [受控保存入口](publication.md#受控业务保存) `publication.py save`，先对完整拟保存集合核定资格，再写入明确候选字节；禁止跳过入口直接写正式 Raw、Normalize 或读取附注。它与 `publish` 复用同一套资格规则，写入后仍保持待核查。

所有正式保存和读取遵循 [发布边界](publication.md)：写入前以共同入口标为待核查，完成实际保存核查后发布确切文件集合；普通读取仅使用发布记录与当前字节一致的版本。发布记录保存在 `data/publications/`，不作为原披露、Normalize 或读取附注包。历史库缺发布记录时按该说明复用既有完成证据补建，不自动认证。

## 记录冻结

原披露和 Normalize 的 `records[]`、读取附注的 `notes[]` 及 `source_availability[]` 支持可选布尔字段 `freeze`。省略或 `false` 表示未冻结，`true` 表示已冻结。按稳定记录 ID 识别冻结范围；公开时间依据按 `source_id` 识别。冻结状态属于保存控制信息，禁止作为财务口径、数据正确性或择源优先级依据。

- 仅按用户明确的冻结指令将指定记录设为 `freeze=true`。禁止因入库、审核通过或核查完成自动冻结。
- 修改、替换、删除冻结记录，或将其解冻，须先取得用户明确指令并核对实际操作和记录范围。禁止以纠错、补证、同步元数据或一般增量入库授权替代该指令。
- 修改冻结记录后保留 `freeze=true`；用户明确要求解冻时才设为 `false`。禁止通过省略字段、换 ID、删除整个包或改变共享主体/来源信息绕过冻结。
- 发现冻结记录有问题时，在底稿记录问题并报告用户，保留正式记录等待指令。增量新增其他记录时原样保留已有冻结记录。同步读取附注覆盖哈希时核对实际目标及内容，禁止借更新覆盖索引修改冻结附注。
- 在既有任务底稿记录用户原始指令入口、实际操作和记录 ID。写入或删除前重读正式文件，对完整候选运行下列冻结变更检查，再执行各契约的结构、引用及写后核查。只读查询保留冻结状态，禁止因读取而修改状态。

```bash
.venv/bin/python schemas/frozen_records.py \
  --current data/COMPANY/current.json \
  --candidate orch/workpapers/TASK/candidate.json
```

首次建包省略 `--current`；检查整包删除时使用 `--current` 和 `--delete-file`。存在用户明确指令时，对其实际授权记录逐一增加 `--user-authorized-id ID`，并提供 `--user-instruction-ref '用户原始指令入口'`。读取附注中 `notes.id` 与 `source_availability.source_id` 同名时，改用 `--user-authorized-record notes ID` 或 `--user-authorized-record source_availability ID` 逐项限定集合。执行者须核对原指令与操作范围；禁止把命令参数或检查通过当作用户授权。该工具只比较前后内容和授权 ID，用户指令真实性由执行者核验。原披露 `merge.py` 同时执行该检查；其候选生成后仍须在正式写入前重读当前包。
