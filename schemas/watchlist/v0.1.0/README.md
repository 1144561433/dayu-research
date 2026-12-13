# 登记公司停用设置与兼容股票列表 v0.1.0

[自选股票新闻](../../../config/schedule/tasks/自选股票新闻.md)和[公司公开活动资料收集](../../../config/schedule/tasks/公司公开活动资料收集.md)默认覆盖全部[登记公司](../../company-registry/README.md)。只需在本机 `config/watchlist.json` 列出要同时停用的登记名。财报下载不读取这项设置。[样例](../../../config/watchlist.sample.json)默认不排除任何公司。

```json
{"disabled": ["示例甲", "示例乙"]}
```

- 逐项精确匹配 `company.name`，即登记文件名去掉 .json。使用名称字符串，不填路径、代码或简称。不允许重复或首尾空白。重新启用时从数组移除。
- 配置缺失或 `disabled` 为空时没有按名称停用的公司。未匹配名称列在 `unmatched`，不创建登记。损坏、不可读或校验失败时报告错误，不按空设置继续。
- 在项目根运行 `.venv/bin/python -m src.tasks.company_scope` 只读预览。Python 调用 `from src.tasks.company_scope import select`，`select()["companies"]` 每个登记主体一行，取 `enabled` 为真的行。保留登记身份原文，证券提示可能不完整。每轮使用同次读取生成的快照，登记身份摘要为 `registry_sha256`，停用文件摘要为 `config_sha256`，缺失时为 null。运行中修改下轮生效。
- [schema.json](schema.json) 同时接受网站已有的 `companies`，可与 `disabled` 并存。旧 `enabled=false` 按登记名或证券身份核对后也停用，无法确定主体时先核实并改用登记名。解除停用需同时清除相应旧停用。旧 `enabled=true`、新增或删除股票行不会扩大登记范围，也不能覆盖 `disabled`。读写一项须保留另一项。以下为旧格式字段，仅用于兼容。

| 字段 | 约定 |
| --- | --- |
| `companies` | 有序数组，允许为空；每家公司一条记录 |
| `company_id` | 唯一且稳定的小写本地ID，字母开头，后接小写字母、数字或下划线 |
| `display_name` | 非空公司名称，仅供显示，不作为唯一键 |
| `enabled` | 必填布尔值；停用用false，重新启用保留原ID |
| `securities` | 至少一个证券，同公司多地上市合并在此数组 |
| `market` | 大写市场代码；现用US、HK、SH、SZ；其他代码须先明确含义 |
| `ticker` | 字符串，保留前导零；HK为5位、SH/SZ为6位数字；US为大写符号，允许点和连字符 |

所有对象拒绝额外字段。证券身份由 `(market, ticker)` 决定，全名单唯一，停用记录也参与查重。同一公司不因显示名或市场变化更换company_id；读取方不能把ID前缀当作唯一上市地。Schema只校验结构，不核定公司、证券和上市地对应关系。

标准JSON Schema不能表达任意数组内指定属性的全局唯一性。因此完整校验需同时检查结构、company_id唯一性和跨公司证券唯一性；配套 `validate.py` 已包含这些规则，还会拒绝重复JSON对象键。可直接复用 `validate_watchlist(data)`（返回错误列表）或 `parse_watchlist(bytes_or_string)`（失败抛出ValueError）。不要用uniqueItems代替公司ID查重。

在项目根目录运行：

```sh
.venv/bin/python schemas/watchlist/v0.1.0/validate.py config/watchlist.json
.venv/bin/python -m unittest discover -s schemas/watchlist/v0.1.0 -p 'test_*.py' -v
```

在项目环境中使用根requirements.txt中的jsonschema。校验器只读，不补零、不改名、不删除重复项，也不改写配置。

所有名单写入方在提交时使用同一个稳定锁 `config/.watchlist.json.lock`，以 `fcntl.flock` 取得排他锁；可复用 [file_transactions.py](../../file_transactions.py) 的 `locked` 和 `write_json`。锁内重读最新名单，只合并本次获准的停用、公司和证券变更，保留其他条目与顺序；核对本次涉及的条目自准备修改以来是否变化，结果相同则复用，发生不相容变化时保留原文件和候选，核清该项后再提交，不能用旧副本覆盖。对合并后的完整名单校验，以同目录临时文件原子替换并读回校验后释放锁。锁文件保留，不删除或替换；锁只覆盖短时提交，不跨查源、研究或用户等待。

读取方每次新运行读最新文件，不用跨轮缓存；同一次读取的字节用于本轮范围、快照和哈希。
