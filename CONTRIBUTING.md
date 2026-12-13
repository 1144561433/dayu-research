# 贡献指南 / Contributing

先阅读 [AGENTS.md](AGENTS.md) 和[协议导航](handbook/README.md)。发现凭据泄露或安全漏洞时，请走[私密反馈流程](SECURITY.md)，不要在公开 PR 中附上细节。

## 修改协议和数据契约

1. 写明要解决的问题、受影响的流程、输入、输出和交付终点。区分原始披露、研究判断与派生结果，保留审核、批准及发布边界。
2. 修改协议时检查调用它的协议、[数据契约](schemas/README.md)、实现和示例。说明已有记录如何继续读取、哪些结果需要重算或复核。变更字段含义或移除字段时，说明兼容性、版本选择与迁移办法。
3. 用虚构数据展示一个正常案例和一个应被拒绝的案例。修复缺陷时先添加可复现的回归用例。不要为通过测试改写历史审批或真实财务记录。

## 提交代码

- 在独立任务分支和 Git worktree 中修改，按目的拆分提交。只暂存相关路径，用 `git diff --cached --check` 和 `git diff --cached` 检查实际提交内容。不要强制加入忽略文件。
- 可复用代码放在 `src/`，契约与校验器放在 `schemas/`。新增依赖时更新相应 requirements 清单并核对[第三方许可](THIRD_PARTY_NOTICES.md)。个人设置只提供空白或虚构的 `*.sample.json`。
- PR 说明动机、行为变化、影响范围、兼容性和验证结果。列出实际执行的命令、平台及跳过或未验证的场景。涉及协议时链接具体章节。提交内容应有权按 [Apache License 2.0](LICENSE) 提供。

## 本地验证 / Local checks

在项目根目录使用 Python 3.11。以下安装命令分别适用于 macOS 和 Linux，选择一组执行。Linux 上安装 Chromium 系统库可能需要管理员权限。

**macOS**

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python -m playwright install --only-shell chromium
```

**Linux**

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-linux.txt
.venv/bin/python -m playwright install-deps chromium
.venv/bin/python -m playwright install --only-shell chromium
```

**两个平台 / Both platforms**

```sh
.venv/bin/python -m pip check
.venv/bin/python -m src.ci schemas
.venv/bin/python -m src.ci core
```

[GitHub Actions](.github/workflows/ci.yml) 在推送、PR 和手动触发时运行相同检查。`schemas` 检查 JSON Schema 定义、虚构自选股样例及各版本契约测试。`core` 覆盖披露资料下载、PDF 与 HTML 取证、索引、审核包、估值、财务展示、网站、电话会静态站点构建、新闻及通知等选定测试。无需个人配置、真实账户、模型权重或公司资料。

修改其他模块时另跑相关测试。需要模型、外部服务、真实设备或系统权限的功能，请说明验证环境和限制。自动化测试不能替代财务审核、用户批准或生产部署验收。

## English

Read [AGENTS.md](AGENTS.md) and the [protocol guide](handbook/README.md). Use a dedicated branch and worktree. Keep commits focused and review the staged diff for private data. Submit only material you can contribute under [Apache 2.0](LICENSE). Report security concerns [privately](SECURITY.md).

For protocol changes, describe the inputs, outputs, approval steps and affected callers. Update the contracts, examples and implementation together. Explain version compatibility, migration and any required recalculation or review. Use fictional fixtures and include success and rejection cases.

Run the commands above for your platform from the project root. The Linux system dependency step may require administrator privileges. Run additional tests for changed modules outside the core suite. In your PR, summarize the behavior change, link the affected protocols, and list platforms, commands, results and untested cases. Passing CI does not authorize data publication or deployment.
