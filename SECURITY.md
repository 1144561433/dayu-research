# 安全政策 / Security policy

## 私密报告安全问题

在 GitHub 仓库中打开 **Security → Report a vulnerability**。如果该仓库已启用[私密漏洞报告](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)，请通过表单提交脱敏报告。

如果没有这个按钮，请通过维护者公开指定的私密渠道联系。没有可用渠道时，可以在公开 Issue 中仅写「请提供私密安全联系渠道」。在确认安全渠道之前，请保留技术细节，不要在 Issue、PR、讨论区或 CI 日志中披露漏洞或个人数据。

报告请包含受影响的版本或提交、操作系统和 Python 版本、触发条件、预期与实际行为、影响范围及使用虚构数据的最小复现步骤。请删去凭据、身份信息、真实研究记录、绝对路径和截图中的敏感内容。

## 保护本机资料

- 不要提交 API 密钥、密码、Cookie、令牌、认证数据库、线程 ID、socket 路径、收件号码或 `.website-control/`。
- 不要公开本机设置、自选股、公司来源表、通知设置、公司展示映射和调整规则。注意 `src/tasks/watchlist_news/sources.json` 也能暴露研究范围。共享配置请使用虚构样例。
- 不要上传原始财报、音频、个人研究数据、审批记录、运行缓存或完整日志作为复现材料。检查附件、提交历史及 Actions 输出。`.gitignore` 无法清除已提交的内容。

## 已发生泄露时

立即撤销或轮换受影响的凭据，必要时终止相关会话。限制受影响文件、日志和构建产物的访问。私下提供泄露位置、时间范围及已采取的措施，无需转发原始秘密。与维护者协调清理历史和后续核查。只删除当前文件无法使已泄露的凭据失效。

## English

Use **Security → Report a vulnerability** on GitHub when available. Otherwise use a private contact published by the maintainer. If none is listed, open an issue asking only for a private reporting channel. Withhold details until you have one. Keep vulnerabilities and sensitive data out of public issues, pull requests, discussions and CI logs.

Include the affected commit, OS and Python version, preconditions, expected and observed behavior, impact and a minimal reproduction with synthetic data. Redact secrets, account details, local paths, thread IDs, watchlists, company source tables, private research, logs and screenshots.

If a secret has been exposed, revoke or rotate it immediately, invalidate affected sessions and restrict access to exposed artifacts. Privately report the location, exposure window and actions taken without sending the secret. Coordinate any history cleanup with maintainers. Removing a file or adding it to `.gitignore` cannot invalidate a leaked credential.
