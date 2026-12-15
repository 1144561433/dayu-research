# 股东大会资料 v1.0.0

[财报到期下载](../../../config/schedule/tasks/财报到期下载.md#股东大会核查)将核实的会议资料登记到 `output/股东大会.json`，从同一份数据生成 `output/股东大会.md`。按 [JSON Schema](schema.json) 和[固定入口](../../../src/tasks/financial_reports/README.md#股东大会累计清单)核验。Python 入口为 `from src.tasks.financial_reports.meeting_catalog import read_catalog`，调用 `data, checks = read_catalog()` 读取已核版本。

- `events[]` 每场一项。`event_id` 复用[股东大会跟进](../../shareholder-meetings/v0.1.0/README.md)的键，按登记名 `company`、实际当地召开日 `event_date`、性质 `meeting_kind` 和会议名 `title` 反查。多证券、补件或迁址沿用原 ID。同日不同场分开。交接沿原身份核对，两份现行清单不得重复使用同一 ID，跟进及历史回执可引用原 ID。
- `latest_added_date` 为最近实际取得会议资料的北京时间日期，倒序，未知填 null 排末。迁址、转码、修订或补登记不刷新新增日。`updated_on` 为清单更新日。公开入口用 `source_url` 和 `source_label`，禁止写凭据或会话地址。注明资料提供方及 `limitations`，未知不推定。摘要、注记和展示链接不替代场次记录。
- 按 `review_paths` 回查身份、实际覆盖与验收。逐件登记 `materials[]` 的阅读稿 reading、录音 audio 和会议附件 attachment，保留实际来源、版本、项目根相对路径及文件 SHA-256。阅读稿的 `audio_sha256` 仅绑定同场对应录音，未核定则留空。`preferred` 为 true 时写明优先依据，false 指次选，null 指不适用或待核。不得将材料收录解释为全场已核清、已翻译或已发布。
- 仅在接续已有归档且没有跟进键时，用 `history_receipt` 指向 `review_paths` 内已核历史接续 JSON。其中 `historical_meetings` 以稳定 ID 保存 `company`、`kind`、`title`、`meeting_date` 及 `files` 路径到 SHA-256 的映射。核对原来源和迁址关系，保留经核的历史原址。后续纳入正常跟进时沿用该 ID，按下载协议核定目录，移除该字段并保留原依据。禁止用此方式跳过正常轮的核查或触发补下载。
- 先提交跟进并释放锁。两份清单的写入端先取公开活动 Markdown 的稳定锁，再按本清单 Markdown、JSON 顺序取尚未取得的锁，核对基线、跨清单 ID、实际文件和链接。逐文件原子替换，JSON 最后提交。读回时重新渲染，逐字节核对 Markdown。跨文件中断按固定入口恢复，不交付不一致的版本。
