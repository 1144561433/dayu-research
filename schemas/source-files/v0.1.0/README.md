# 来源文件机械记录 v0.1.0

`source_files.v1` 记录实际文件身份、派生引用及检查依据，用于新来源清单的文件部分或其明确映射。结构真源为 [schema.json](schema.json)，唯一结构读取入口为 `src.research_tools.source_files.validate_records`；实际文件检查使用 `check_records`。不改变各责任协议的来源、期间、覆盖、批准或交付要求，不统一改写历史清单。

顶层 `schema/path_base/files` 必填。`path_base` 是相对显式 project_root 的路径或绝对路径；文件 `path` 相对该基准或绝对路径。绝对路径记录实际文件，不作为公司或机器默认值。

每文件必填 `id/path/sha256/bytes/purpose/required_for_delivery`。`id` 是调用方分配的本地文件标识，不冒充官方编号；同包须唯一。`purpose` 为 source、machine_transcript、review_evidence 或 derived。`required_for_delivery` 由任务按实际交付核定，不由格式或目录名推断。

可选 `derived_from` 逐项引用同包文件 ID 及实际输入 SHA-256；可选 `checks` 保存 kind/status/evidence_ids，已执行的 passed/limited/failed 检查必须有可回查证据。证据文件也在 files 中，可引用原件自身；程序只核引用及文件，不认证检查内容真实完成。原件、输入、输出和解封装派生件分别记录哈希。

```json
{"schema": "source_files.v1", "path_base": ".", "files": []}
```

空包只表示没有提供待检查文件，不证明任务覆盖。实际文件及检查按实际填入，不用示例哈希冒充结果。

```sh
.venv/bin/python -m src.research_tools.source_files check \
  --input orch/workpapers/TASK/file-records.json --project-root . \
  --output orch/workpapers/TASK/file-check.json
```

返回缺文件、长度/哈希不符、重复 ID、引用缺失或冲突，以及必需交付文件/所引检查依据仍位于临时目录的诊断。临时目录包括项目 `orch/`、当前环境 `tempfile.gettempdir()` 解析的系统临时目录及调用方用 `--temporary-root` 逐项声明的其他任务临时根目录；库调用对应 `temporary_roots=[...]`，相对路径按 project_root 解析。核解析后的实际路径，符号链接不改变临时目录性质。显式放在系统临时目录内的项目不因该父目录而被整库判临时，其 orch 和额外声明仍生效；报告保留实际检查的目录范围。未列入文件和业务覆盖不在检查范围；`mechanical_checks_passed` 不表示来源官方、财务正确、已核听或任务完成。

`files` 中的每项均表示当前可回查文件；`required_for_delivery=false` 不豁免文件存在及身份核验。按协议已删除的原大文件，其历史身份、删除记录及留存产物关系沿来源清单的历史映射保存，不把不存在的原件填入本契约冒充当前文件。

旧清单由调用任务显式构建此文件部分，核字段含义及路径基准；程序不猜 documents/sources/items 等旧键，不修改旧文件。来源清单仍须携带责任协议要求的公司、官方身份、期间、来源、取得和校验信息。
