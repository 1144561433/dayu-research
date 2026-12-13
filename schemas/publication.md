# 正式数据发布边界

公司目录名不得与 `normalize`、`reading_notes`、`publications`、`_derived` 这些保留目录重名，比较时忽略大小写。`data/_derived/` 只保存衍生结果，不进入原披露、Normalize、读取附注或正式发布集合。

在 `data/publications/<公司简称>.json` 维护本公司原披露、Normalize 和读取附注的唯一发布记录，声明已完成保存核查的确切文件集合。发布前核对用户批准和实际财务审核证据；按 `freeze` 控制记录修改。禁止将发布记录传入三类业务包的结构校验器，禁止以发布状态代替批准或财务审核。

通过 [publication.py](publication.py) 操作该记录。全部业务内容变更遵循同一入口，包括新增、修正、撤出、附注补存和用户明确要求的冻结/解冻。禁止在业务记录中增加发布字段或直接编辑发布记录；除下文限定的[已发布原字节恢复](#已发布原字节恢复)外，禁止绕过待核查状态写正式文件。

## 写入和发布

下文默认使用完整资格清单。仅当显式选用[原披露上下文更正](#原披露上下文更正)且满足全部条件时，以下述基线凭证和本批清单共同核对完整集合。保存、读回、发布和变更留痕步骤相同。

保存与发布各自的一次集合检查内，Raw、读取附注和 Normalize 共用内容指纹绑定的 Raw 结构校验会话；内容变更重新校验，集合身份、资格、批准及依赖检查仍逐次执行。缓存不跨保存／发布调用保留，不承接财务审核或批准结论。独立资格检查入口默认仍完整校验，显式传入的 `raw_validation_session` 仅供同次操作复用。

1. 核对本次保存批准及冻结操作授权；保留本批写前文件和原发布记录到既有底稿。保存 Raw 时，按 [Raw 入库资格清单](raw-admission/v1.0/README.md) 核定完整集合的分类、保存范围、批准入口、来源角色、实际内容及限制附注，运行只读预验；保存 Normalize 时，按 [入库资格清单](normalize-admission/v1.0/README.md) 核定完整待保存集合的审核分类、批准入口、实际内容及 Raw 依赖，运行保存前只读预验。用 `snapshot` 取得公司目录下全部 JSON、`data/normalize/<公司>.json`、`data/reading_notes/<公司>.json` 的相对路径和字节 SHA-256。包括已有研究包，不能只列本次改动文件。
2. 在首次业务文件写入前调用 `begin`。参数 `expected_files` 是上述写前集合，`authorization_ref` 是实际适用指令入口。工具在公司发布记录的共同锁内核对当前已发布版本及写前集合，再持久化 `status=pending` 和唯一 `transaction_id`。另一写者遇 pending 必须停止，不能超时夺取或并行开新事务。锁文件不删除。未成功落盘 pending 时禁止开始业务写入。
3. 调用下文 `save` 串行保存，传实际事务 ID、当前完整版本、明确候选及完整资格清单；禁止以复制文件或任务自写脚本替代该入口。资格和冻结检查全部通过后才写入业务文件，保存保持 pending。核查期间暂停写业务文件，按适用协议完成正反向核查及仅 data 读取验收。核查者必须明确拿到本事务 ID 和输入范围，此时读待核查文件是验收，不得作为已发布研究输入交付。记录实际核查输入的完整路径/哈希集合，未变文件复用已核依据，禁止在核查后另取一套最新哈希冒充核查输入。
4. 全部适用核查通过后调用 `publish`，传入 `transaction_id`、`audited_files`（核查输入集合）、`checks`，其中 `forward`、`reverse`、`data_only` 分别是通过证据入口。每次发布须传入完整 `raw_review` 清单对象，即使本次仅改附注、仅有 Raw 或 Raw 已全部撤出；工具按清单中独立核定的完整来源角色区分原披露与仅补充证据，逐记录双向核对计划与实际集合，拒绝待判断、暂缓、排除、缺批准、缺限制附注、漏存或版本不符。实际集合包含 Normalize 文件时，还须传入完整 `normalize_review` 清单对象；工具强制重读实际 Raw/Normalize 并核对入库资格，缺清单、未决判断、未确认依赖、分类或版本不符均禁止发布。有读取附注时复用其完整校验器，按已核原披露来源检查覆盖、实际字节哈希及引用，禁止过期或悬空附注通过发布。工具核对事务及当前完整文件集合与核查输入完全相同后原子发布 `status=published`。证据真实性及适用性由执行者负责，命令不审核财务事实。发布失败仍按待核查处理，不宣称入库完成。

资格检查读取每个业务文件时，先核对该次读取的字节 SHA-256 与 `audited_files` 相等，再严格解析同一份字节。检查完成后重新核对完整文件集合，禁止用检查前后相同的快照替代实际处理输入的字节绑定。

仅冻结标记等有限变更，复用原保存核查，检查实际授权、前后差分、未受影响字段及读取结果；在三路证据中说明复用范围和本次检查，不重做无关财务核验。Raw 和实际包含的 Normalize 仍分别核对本次完整资格清单，未变批准依据按确切版本复用。正常发布保留 `transaction_id`、授权入口、开始/发布时间、`files` 和 `checks`；同时保存绑定实际完整 Raw 内容、计数、已核原披露来源范围及全文件集合的 `raw_admission` 凭证；包含 Normalize 时另存绑定完整发布集合的 `normalize_admission` 资格凭证。过程及历史版本放在原任务底稿。

失败或中断后保留 pending，普通读取继续阻断。确认原写者不再写入后，沿原事务和实际授权核清部分写入，修正并复查受影响范围，再发布；恢复之前核对身份与既有结果，禁止新开事务冲掉旧状态。撤销本次写入也须核对恢复操作的授权，恢复原已核文件并核查后以原事务发布，不仅把状态改回 published。仍有未核差异时保持 pending。

## 受控业务保存

`publication.py save` 是 Raw、Normalize 和读取附注的共同保存入口。Python 接口为 `save(data_root, company, transaction_id, expected_files, replacements, raw_review, normalize_review=None, removals=(), freeze_authorizations=None)`。CLI `--input` 提供除 data_root/company 外各参数的 JSON 对象（不包括 CLI 已提供的 data_root/company）；可选参数按需省略。

| 参数 | 内容 |
| --- | --- |
| `transaction_id` | 本公司当前 pending 事务 ID，必须与已成功 begin 的回执一致 |
| `expected_files` | 调用前核定的完整当前相对路径→字节 SHA-256，包含未变文件；变化后重读并核影响，禁止盲刷新 |
| `replacements` | 目标相对路径→`{"path":"/ABS/本轮候选.json","sha256":"候选字节的64位小写SHA-256"}`；仅列明确新增/替换的完整包。候选路径使用绝对路径；相对路径按进程当前目录解析 |
| `raw_review` | 当前完整 Raw 资格清单对象；不是清单路径或由数值是否存在猜出的分类 |
| `normalize_review` | 拟保存集合含 Normalize 文件时必填完整清单对象，包括未变判断；无该文件时不传 |
| `removals` | 明确要删除的当前业务文件相对路径列表，默认空；不能与 replacements 重复。未列文件保持原样，不按清单缺项自动删除 |
| `freeze_authorizations` | 按实际变更文件相对路径绑定 `{"authorized_ids":["实际ID"],"instruction_ref":"明确冻结变更指令入口"}`；读取附注中跨集合重名的 ID 必须在 `authorized_ids` 中按 `{"collection":"notes","id":"实际ID"}` 或 `{"collection":"source_availability","id":"实际ID"}` 分别授权。无相关操作时省略。不得用一般入库批准冒充冻结授权 |

目标路径仅允许本公司的 `COMPANY/**/*.json`、`normalize/COMPANY.json` 和 `reading_notes/COMPANY.json`，禁止跨公司、越界及符号链接。清单、批准与冻结指令的真实性仍由执行者核定。

已有目标必须以其实际路径列入当前快照，禁止将大小写等拼写别名当新增文件覆盖；每次落盘前再次检查，防止同批新增路径互为文件系统别名。后续目标冲突时保持 pending 并保留前面已保存的合格内容，不覆盖它们。

工具在同一公司锁内重读事务和完整当前集合，对候选一次读取并核指定哈希；以未变文件与明确变更组成完整拟保存集合。结构、资格、实际 Raw 依赖、读取附注覆盖及冻结检查全部通过，并确认当前版本未变后，才保存先前核验的同一份候选字节。不会重序列化候选而破坏附注源文件哈希。

三类禁止内容的机械映射为 Raw `pending`、Normalize `unformed`/`pending_choice`；即使有整批批准或 `adjust=false` 仍拒绝。未确认 Raw 依赖、漏清单、缺批准、错版本及未获授权的冻结变更同样拒绝。资格失败不会写入任何业务文件；不自动过滤错误，执行者须明确留审范围并重新提交合格集合。留审条目可留在资格清单里，但不得混入实际拟保存包；无关的已核 Raw 和获批判断不因此被排除。

成功返回 `status=pending`、同一事务 ID、实际完整 `files`、写入/删除路径及资格回执；它不是入库完成或发布成功。仍须做正反向核查及仅 data 验收，再调用 `publish` 复核实际集合。`save` 与 `publish` 使用同一资格校验，禁止分别维护不同准入规则。

多文件写入不是原子事务。I/O失败可能保留部分合格文件，发布状态仍为 pending，普通读取受阻；保留现场，沿同一事务核清当前内容后重建 expected_files 并重验，再调用 save。禁止新开事务覆盖失败状态或直接发布未经核查的中间结果。[已发布原字节恢复](#已发布原字节恢复)仍沿下文严格限定的例外，不用于保存新内容。历史发布补建不改业务文件时，无须虚构 save 操作。

## 原披露上下文更正

适用于已验证发布基线上的无异议更正。只允许已批准的原披露记录修改 `context` 中的 `period`、`table`、`dimensions`、`row_headers`、`column_headers`、`source_notes`，同步读取附注相应来源的覆盖哈希。不得增删或重排记录、修改冻结记录、原值、单位、来源、附注正文或 Normalize。须先人工复核期间、列义和选源变化对限制、引用及判断的影响，包括未按 ID 明示的依赖。程序另查直接引用。影响未核清或有依赖时停用此路径。

1. 逐项核对本次明确批准范围，保留写前版本及未恢复的历史依据缺口。未变范围通过原发布凭证及完整差分核定，不重建历史逐条清单或追加批准。无有效发布凭证时不能启用。
2. 在常规 `begin` 输入中加 `context_update` 对象。传原 `base_transaction_id`、本批 `replacements`、仅含实际变更记录及对应来源的 `raw_review` 和 `dependency_review`。每条须为 `uncontested`、`save` 且 `approval_ref` 等于本事务 `authorization_ref`。依赖复核按候选的 `path`、`sha256` 格式指定持久 JSON，其中 `status` 为 `unaffected`，`basis` 写明依据，`base_transaction_id` 绑定基线，`raw_review_sha256` 为 `admission_common.digest(raw_review)`。进入 pending 前校验并固定整套输出、资格及复核版本。
3. `save` 传同批替换和清单，禁止删除或冻结授权。部分写入后只接受逐文件与写前或预验输出相同的版本。三路核查后 `publish` 传相同清单。两步都省略 `normalize_review`，复验未变 Normalize 凭证及全部来源、附注覆盖和实际集合。发布记录保留 `context_update`，Raw 凭证的 `review_sha256` 绑定该对象，包含基线凭证、本批清单摘要、依赖复核身份、实际更正数和文件集合摘要。整库计数包含沿用范围。

## 发布变更记录

`begin` 在同一发布锁内从实际写前字节建立记录指纹索引，将 `before_index`、前次发布事务及变更记录引用与 pending 一并保存。`publish` 沿既有批准、入库资格和保存核查完成后，以实际写后字节生成 `data/publications/<公司>/<transaction_id>.json`，按[变更记录schema](publication-changes/v1.0/schema.json)保存；当前发布记录用 `change_log:{path,sha256}` 绑定。变更记录位于发布控制区，不计入Raw、Normalize、读取附注的业务文件集合。

变更记录包含前后事务及完整文件哈希、上一批记录引用，按文件保存记录集合的 `added/modified/removed` ID。Raw和Normalize比较`records`；读取附注分别比较`notes`、`covered_sources`、`source_availability`，其余包字段按指纹比较。记录使用稳定ID与规范JSON内容指纹，文件仍绑定实际字节；格式变化不伪装成记录修改。变更记录只描述入库差异，不决定历史选源或下游财务影响，不复制财务值，不引用orch作为正式变更输入。

日志先保存并读回，再提交当前published记录；只消费已发布版本绑定的日志。已发布事务重试返回原绑定，禁止改写已发布日志。同一事务仍pending、日志尚未被发布绑定时，完成必要修正及重新核查后可重建该事务的孤立日志，再按原事务发布。保留已发布链中各批记录，禁止用最终净差掩盖中间修改或撤出。

`verify` 核对当前声明的日志身份、字节及发布集合。`publication.changes_since(data_root,company,baseline,current)` 按当前绑定向前校验各批，返回基线之后的有序变化；基线须含实际事务和文件集合。旧发布没有日志仍按原边界读取；首次新版发布可连接该旧事务。缺少可达历史时返回无连续链，调用方按完整流程处理；已声明日志缺失、损坏或版本不符时报具体错误。旧pending缺少写前索引时按原事务完成保存，不补造历史；其后新事务从实际已发布版本建立留痕。

### 已发布原字节恢复

原发布记录仍可核定且为 `published`，业务文件因损坏、缺失或旁路变动而与原 `files` 不符时，停止普通读取；`begin` 仍须拒绝该异常基线。仅在取得本次恢复的明确授权，并能提供与原发布集合逐路径、逐字节哈希一致的原文件时，允许恢复原字节的例外操作：

1. 在既有底稿保留原发布记录、当前异常集合、可取得的异常字节及差分，核定恢复范围和原文件依据。恢复目标必须是原发布的完整集合，不是重新计算的业务值。
2. 持有 `schemas.file_transactions.locked(publication_path(data_root, company))` 的同一公司发布锁，锁内重读并核对原记录未变、状态仍为 `published`，确认没有活动写者。出现 `pending` 时转回原事务恢复规则。
3. 在锁内仅将不符或缺失文件恢复为经原 `files` 哈希验证的字节；异常新增文件按恢复授权移出正式集合并保留证据。发布记录、事务 ID、原批准、资格凭证及冻结内容保持原样，不调用旧事务 `publish`，也不重写发布哈希来接纳新内容。
4. 对恢复后的完整集合运行 `verify`，记录实际恢复动作及验证结果后释放锁；通过后才恢复普通读取。该操作恢复原已发布状态，不产生新业务批准或新发布事务。后续真实内容变更再按正常 `begin` 流程执行。

缺少可验证的原字节、原发布记录不能核定或恢复后仍有差异时，保持正式读取阻断，保留异常证据并报告恢复缺口；禁止将当前异常集合作为首次保存重新认证。此分支不授权重建财务值、修改冻结内容或绕过正常写入资格。

## 读取

普通读取在读取业务值前运行 `verify`，保存返回的事务 ID 和完整文件哈希表；实际读取的字节须与表中哈希相同。所有正式读取先验证 `raw_admission` 凭证与实际完整 Raw 内容、计数及全文件集合相符，附注覆盖承接凭证中的 `reported_sources`，不随本次展示选源缩减；缺失或不一致时停止正式读取。集合含 Normalize 时，再验证 `normalize_admission` 凭证与完整文件集合、实际 Normalize 内容哈希及记录数一致；凭证缺失或不符时停止正式读取。资格凭证及财务输入均从 `data/` 取得，禁止为补凭证回读审核包或自动认证旧集合。交付前再次 verify，核对事务 ID、完整集合及哈希与本次输入一致；变化时重读并复核受影响结果。仅检查文件自身前后未变不够，必须同时检查发布记录。

发布记录缺失、pending、身份错误或文件集合/哈希不符时，暂停本公司正式数据读取，报告发布缺口。不能降级为读取未列入发布的包，也不能用 freeze、文件存在或结构校验代替发布状态。仅 data 验收按上文明确事务范围执行；候选预验不宣称正式读取。

从 `data/` 中的发布记录及实际业务文件判定发布状态，从正式读取附注取得业务说明。发布核验不替代附注覆盖、结构、事实及择源检查。

## 首次保存与历史数据补建

尚无发布记录时，`begin` 必须明确 `initialize=true`。新公司从空集合开始。历史正式数据缺发布记录时，先从既有保存完成证据确认其确已核查，并逐文件将证据哈希与当前实际文件对应；完整一致的范围复用旧审核，不重跑无关财务。无法取得或不能对应的范围保持未认证，不能仅凭当前哈希补为已发布。历史补建只写发布控制记录，不修改业务数据、冻结状态或旧回执；按实际授权执行。工具或协议更新本身不自动认证历史库。

## 命令

以下 COMPANY 和 TASK 为占位符。`snapshot` 只列当前字节，不代表审核通过；begin/save/publish 的输入 JSON 字段见上文。

```bash
.venv/bin/python schemas/publication.py snapshot --company COMPANY
.venv/bin/python schemas/publication.py begin --company COMPANY --input orch/workpapers/TASK/begin.json
.venv/bin/python schemas/publication.py save --company COMPANY --input orch/workpapers/TASK/save.json
.venv/bin/python schemas/publication.py publish --company COMPANY --input orch/workpapers/TASK/publish.json
.venv/bin/python schemas/publication.py verify --company COMPANY
```

所有读写工具的结构校验或候选转换成功，均不能单独作为正式读取许可。此发布门只保护遵循共同入口的写者；正式文件仅按正常写入流程或上述受控原字节恢复分支处理。
