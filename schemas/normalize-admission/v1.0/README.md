# Normalize 入库资格清单 v1.0

本契约用于保存前核对和发布核对。业务分类及批准要求执行 [Normalize 协议](../../../handbook/Normalize.md)；正式判断字段执行 [Normalize 存取契约](../../normalize/v0.2.0/README.md)。审核清单留在任务底稿，不作为下游财务输入。

仅在满足[原披露上下文更正](../../publication.md#原披露上下文更正)全部条件时，在确认依赖不受影响且 Normalize 字节完全不变时，沿用并复核已发布凭证。

按[保留判断同步改期](../../publication.md#保留判断同步改期)更正时，只对受影响的直接关联判断提交本清单，逐条绑定已核准的判断版本及原披露依赖，其他判断保持不变。

## 输入

准备待保存的完整 Normalize 包、同公司完整 Raw 集合及本清单。清单可以包括暂不保存的审核条目；逐条明确类别、核定版本、必要 Raw 依赖和实际批准入口。禁止从 `adjust`、金额或现有正式文件自动推断审核分类或批准。

| 字段 | 要求 |
| --- | --- |
| `schema_version` / `kind` | 固定 `1.0` / `normalize_admission` |
| `subject_id` | 与 Normalize 及全部 Raw 包的主体 ID 相同 |
| `timezone` | 必填有效 IANA 时区，采用本次资格核查任务确定的时区，例如 `Asia/Shanghai` |
| `review_ref` | 本轮资格核查及具体审核材料入口 |
| `records[].id` | 稳定 Normalize 判断 ID；每个 ID 只出现一次 |
| `category` | 按下表填写审核分类 |
| `record_sha256` | 对实际核定的完整 Normalize 记录作规范 JSON SHA-256；尚未形成记录的留审条目可为 `null` |
| `raw_dependencies` | 列明目标记录及判断成立所依赖的其他实际 Raw 记录，包含 `record_id`、`record_sha256`、`status`；目标必须出现且每个 ID 唯一 |
| `approval_ref` | 对该版本及实际保存范围生效的用户批准入口；未获批准填 `null` |

| 审核类别 | `category` | 可进入正式集合的条件 |
| --- | --- | --- |
| 建议调整 | `adjust_complete` | 已批准，正式 `adjust=true`、`fact_status=complete` |
| 建议保留 | `retain_complete` | 已批准，正式 `adjust=false`、`fact_status=complete` |
| 建议调整但有事实缺口 | `adjust_gap` | 已批准，正式 `adjust=true`、`fact_status=gap` |
| 建议保留但有事实缺口 | `retain_gap` | 已批准，正式 `adjust=false`、`fact_status=gap` |
| 事实缺口，研究建议尚不能形成 | `unformed` | 留审，禁止保存为 Normalize 判断 |
| 待裁决的研究取舍 | `pending_choice` | 留审，裁决形成明确判断并获批后重新核定类别及版本 |

`raw_dependencies[].status` 使用 `confirmed` 或 `pending`，表示实际取数核定结果。待保存判断的全部依赖必须为 `confirmed`，存在于本次实际 Raw 集合且内容哈希相符。必要 Raw 尚未确认时保留该判断在审核包；不撤出其他独立、已核的 Raw 或已获批准判断。

核对时点目标时，Raw 的纯日期保持原日；带时区日期时间按清单 `timezone` 换算成日后，与 Normalize 的 `period.instant` 比较。禁止截取时间戳前十个字符代替时区转换。保持 Raw 原值和时间戳不变；累计/单季仍按实际起止日期核对。缺失或无效时区直接拒绝清单。

规范 JSON 使用 UTF-8、`ensure_ascii=False`、按键排序、无多余空白、禁止非有限数。调用 [normalize_admission.py](../../normalize_admission.py) 的 `digest(record)` 生成判断哈希；Raw 依赖使用 `raw_digest(packet, record)`，计算对象为 `{"subject": packet.subject, "source": packet.source, "record": record}`，绑定来源身份及上下文。任何内容变化后核定实际影响和批准范围，再更新清单；禁止仅重新计算哈希冒充重新审核。

## 检查与发布

保存前运行只读预验：

```bash
.venv/bin/python schemas/normalize_admission.py \
  --normalize orch/workpapers/TASK/normalize_to_save.json \
  --raw orch/workpapers/TASK/raw/*.json \
  --review orch/workpapers/TASK/normalize_admission.json
```

代码接口为 `check(normalize_package, raw_packets, review_manifest, *, reported_source_ids=None)`。预验混合来源时，用 `--reported-source-ids ID...` 传入 Raw 入库资格清单独立核定的原披露来源；仅有补充来源时传空列表。省略该范围的调用须事先确认目标包均属原披露。判断目标须是已核原披露来源内的 `origin=source` 记录。补充来源可以作为该判断的其他已核依赖。发布时直接采用本次 Raw 资格凭证中的原披露来源范围。

按清单检查漏存。前四类中，判断版本和本次保存批准均已核定，且必要 Raw 依赖非空、全部确认并与当前集合版本一致的条目，应当进入完整保存集合。暂缓或排除的条目将本次 `approval_ref` 留空，历史意见在原审核底稿保留。检查通过返回规范化输入哈希及计数，失败时抛出 `ValueError`。

发布调用 [publication.py](../../publication.py) 时，将清单对象作为 `normalize_review` 参数。存在 Normalize 文件的每次发布均强制重读实际完整 Raw 和 Normalize，重复执行资格核对；缺清单或内容不符则保持 `pending`。无论有无 Normalize 文件，发布还必须按 [Raw 入库资格清单](../../raw-admission/v1.0/README.md) 核对实际完整 Raw 集合；本清单中的 Raw 依赖声明不替代该独立门槛。

发布记录保存 `normalize_admission` 凭证，绑定审核清单哈希、实际 Normalize 内容哈希、核定/保存计数及完整发布文件集合哈希。正式读取验证凭证与 `data/` 实际已发布集合、Normalize 内容哈希和记录数量一致，不读取外部审核清单。缺少凭证或内容/计数不符的 Normalize 集合不能作为正式读取输入。

本检查能识别所声明分类、批准入口、版本和保存内容之间的不一致，不能证明分类事实真实、依赖清单完整或引用中的用户确已批准。执行者按协议核定这些事实，禁止把程序通过解释为研究裁决或财务审核通过。已核 Raw 和客观事实限制按其自身资格与批准范围保存，禁止通过读取附注包装留审研究判断。
