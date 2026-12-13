# Raw 入库资格清单 v1.0

保存前及发布时，按[提取协议](../../../handbook/财务数据提取.md#用户意见与入库范围)检查完整 Raw 集合的分类与保存资格。清单保存在任务底稿，正式 Raw 结构不增加审核字段；下游不读取本清单或历史审核包。

仅在满足[原披露上下文更正](../../publication.md#原披露上下文更正)全部条件时，只对本批更正逐条提交清单，未变范围由基线凭证和完整差分核对。

## 分类与范围

| `category` | 含义 | 实际保存条件 |
| --- | --- | --- |
| `uncontested` | 无异议的数据，来源、取数和必要口径已核实 | 本版本已获批准、`disposition=save`，不夹带未承接的逐记录限制 |
| `use_limited` | 取数已核实，带四类使用限制中的一项或多项 | 同上，且限制随正式读取附注保存；重大程度不影响入库资格 |
| `pending` | 提取协议定义的待判断事项 | 禁止入库，保留在审核包 |

`disposition` 单独表达实际保存范围：`save`、`hold`（暂缓）、`exclude`（排除）。分类不能替代批准或保存范围。已核事实但暂未获准保存的记录仍留在 `hold`，不伪称待判断；`pending` 即使填入批准入口及 `save` 也不会通过。

## 清单

根字段：`schema_version="1.0"`、`kind="raw_admission"`、`subject_id`、`review_ref`（实际分类审核入口）、`source_roles` 和 `records`。

`source_roles` 按完整实际来源 ID 逐项记录 `role=reported/excluded`、独立核定的 `basis` 及 `source_sha256=raw_source_digest(packet)`（绑定主体和来源身份）。公司原披露与仅补充证据分别核定；用户输入、第三方、派生来源不能标为 reported。不得由附注覆盖或展示选值反推来源角色。excluded 仅排除原披露附注覆盖，不豁免其中记录的分类与批准检查。

逐条包含：

- `id`：稳定 Raw ID，同一清单仅一次。
- `category`、`disposition`：按实际核定填写，禁止根据有数值、结构通过、已在 data 中自动推断。
- `record_sha256`：`raw_digest(packet, record)`，绑定完整 `subject`、`source` 和记录；留审未定版本可为 `null`。
- `approval_ref`：对实际版本及保存范围生效的用户批准入口，未批准为 `null`。
- `limitations`：`[{"note_id": "实际附注ID", "note_sha256": "digest(note)"}]`。无异议为 `[]`；有使用限制必须非空，可绑定多个类别，不把同一记录重复计数。

限制必须在本次正式读取附注中，属于现行四类，内容哈希与核定版本相同，且明确关联本记录；仅来源级限制须关联本来源且 `record_ids=[]`，保留来源级作用范围，不自动认定影响该来源每条记录。已明确列入附注 `record_ids` 的四类限制必须完整承接；不能把这些记录重新标成无异议以漏存限制。独立用户选值（空分类）不能充当四类限制。

检查完整计划保存集合，包含原有未变记录。每条实际保存记录须有合格清单条目，每条 `save` 也须在实际集合，避免多存或漏存。`hold`/`exclude` 可以留在清单中而不进入实际集合。原有批准可按真实版本复用，不由工具自动补造。金额、单位、期间、主体、来源及冻结字段变化均会改变版本；核定影响和授权后更新清单，禁止仅刷新哈希冒充复核。

## 检查、发布与读取

```bash
.venv/bin/python schemas/raw_admission.py \
  --raw orch/workpapers/TASK/raw/*.json \
  --review orch/workpapers/TASK/raw_admission.json \
  --reading-notes orch/workpapers/TASK/reading_notes.json
```

`--reading-notes` 在没有需要承接的限制时可省略。只读对象 API 为 `check(raw_packets, review_manifest, reading_notes=None)`，核分类和附注绑定；CLI 与发布还调用附注完整校验器，对完整实际集合核对字节哈希和引用，并以独立核定的 reported 范围验证附注覆盖。文件只读一次，解析、资格及附注检查共用该次输入。哈希采用 UTF-8、排序键、无多余空白的规范 JSON，禁止非有限数；调用 [admission_common.py](../../admission_common.py) 的 `digest`、`raw_digest`、`raw_source_digest`。

按[发布边界](../../publication.md)，每次 `publish` 都须传入完整 `raw_review` 清单对象，包括仅增补附注或冻结标记的事务；未变核验依据按实际版本复用。发布从本次实际文件重读检查，失败保持 pending。空记录包仍需清单，不通过删除最后一条记录规避资格核对；完全撤出 Raw 文件时仅可使用没有 `save` 条目的清单。Normalize 的依赖确认不能替代 Raw 的独立分类检查。

发布保留 `raw_admission` 凭证，绑定清单哈希、完整 Raw 内容哈希、核定/保存计数、已核 `reported_sources` 及全发布文件集合（含限制附注）。普通读取校验该凭证与实际文件，并承接已核原披露来源范围；展示选择可以缩小本次使用范围，不改变附注覆盖范围，也不能把已排除来源改当 Reported。不回读审核清单；无凭证、不一致的集合不能用于正式读取。不自动兼容或认证旧库。

程序验证声明与实际集合是否一致，不能证明原件真实、取数正确、分类正确、批准真实或限制清单完整。这些仍须执行者按协议核验；通过校验不等于完成财务审核或用户批准。

来源身份兼容检查共用原披露校验模块的已知非公司类型规则：`user_input`、`third_party`、`third_party_research`、`derived`、`research_output`（忽略首尾空白及大小写）禁止声明为 `reported`。其它自定义类型仍须独立核对实际提供方及身份依据，不能因未命中这些类型就认定为公司披露。单条记录的 `origin` 与整份来源身份分别核定；官方来源内的派生记录仍不得作为基础 Reported 输入。
