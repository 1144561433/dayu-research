# 命令行示例 / Command-line examples

[简体中文 README](../README.md) · [English README](../README.en.md)

## 简体中文

### 离线检索季报

安装 Python 依赖后，在项目根目录用[虚构季报](research_tools/examples/quarter.html)离线查找收入行。第一条命令建立索引，第二条命令查找包含 `Revenue` 的表格行。Windows PowerShell 请将 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`。

```sh
.venv/bin/python -m src.research_tools.source_index build --input src/research_tools/examples/quarter.html --format html --output orch/quickstart/index.json
.venv/bin/python -m src.research_tools.source_index query --input src/research_tools/examples/quarter.html --index orch/quickstart/index.json --kind row --text Revenue --full-records --output orch/quickstart/revenue.json
.venv/bin/python -c "import json; print(json.load(open('orch/quickstart/revenue.json', encoding='utf-8'))['matches'][0]['text'])"
```

最后一条命令从 `orch/quickstart/revenue.json` 打印 `Revenue 125 100`。对照原表的列标题和单位可知，2025 年第一季度和 2024 年第一季度分别为 **125 和 100**，单位均为百万美元。再次运行时请换用新的输出目录。检索只帮助定位原文，不会写入正式财务数据。

### 生成电话会中英对照静态站点

在项目根目录运行以下命令，用[示例配置](../config/web_transcript.sample.json)和[两篇虚构的中英对照稿](web_transcript/examples/)离线生成报告库。可按发言人或关键词搜索，也可切换中英文。无需网站账号、音频或服务器。

```sh
.venv/bin/python src/web_transcript/site.py demo
```

用浏览器打开 `orch/web/transcript-demo/index.html`。`demo` 始终使用示例。未指定 `--config` 且本机配置不存在时，`all`、`parse` 和 `render` 也使用示例。演示不会发布到网络。

更新本地活动报告库时，按[活动双语译稿与网页](../handbook/活动双语译稿与网页.md#构建与验收)传入已核 Markdown，验收预览后用原清单写回。带音频时使用 ffprobe 核对容器和时长。

另建独立示例站时，复制示例配置到 `orch/web/example.json`。将 `site.outDir` 改为独立的输出目录（如 `output/web/my-transcripts`），替换 `reports` 中的示例条目。按[站点配置契约](../schemas/web-transcript/v1.0.0/site-config.schema.json)填写 `sourceMd` 和可选的 `audio`，再执行完整构建。

```sh
.venv/bin/python src/web_transcript/site.py all --config orch/web/example.json
```

`parse` 只准备报告数据和音频。`render` 从已有[报告 JSON](../schemas/web-transcript/v1.0.0/report-data.schema.json)生成页面，仅内置示例会自动补建缺失的数据。构建器会复制配置的音频，分享前请核对整个输出目录的内容与分发权限。

## English

### Search a quarterly report offline

After installing the Python dependencies, run these commands from the repository root. They index a [fictional quarterly report](research_tools/examples/quarter.html) offline and find the table row containing `Revenue`. In Windows PowerShell, replace `.venv/bin/python` with `.\.venv\Scripts\python.exe`.

```sh
.venv/bin/python -m src.research_tools.source_index build --input src/research_tools/examples/quarter.html --format html --output orch/quickstart/index.json
.venv/bin/python -m src.research_tools.source_index query --input src/research_tools/examples/quarter.html --index orch/quickstart/index.json --kind row --text Revenue --full-records --output orch/quickstart/revenue.json
.venv/bin/python -c "import json; print(json.load(open('orch/quickstart/revenue.json', encoding='utf-8'))['matches'][0]['text'])"
```

The last command prints `Revenue 125 100` from `orch/quickstart/revenue.json`. Check it against the original column headers and units. You should find **125 for Q1 2025 and 100 for Q1 2024**, both in USD millions. Choose a fresh output directory for each run. The search locates evidence without adding figures to the formal data store.

### Build a bilingual earnings call site

Run this command from the repository root to build a searchable static library from the [sample configuration](../config/web_transcript.sample.json) and [two fictional transcripts](web_transcript/examples/). You can search by speaker or keyword and switch languages. No account, audio files or web server are required.

```sh
.venv/bin/python src/web_transcript/site.py demo
```

Open `orch/web/transcript-demo/index.html` in a browser. The `demo` command always uses the example. Without `--config` or a local configuration, `all`, `parse` and `render` also use the example. The build stays offline.

For the local activity library, follow the [transcript workflow](../handbook/活动双语译稿与网页.md#构建与验收). Preview the reviewed Markdown and apply the same plan. Audio validation uses ffprobe.

For a separate example site, copy the sample configuration to `orch/web/example.json`. Set `site.outDir` to a separate directory such as `output/web/my-transcripts` and replace the sample `reports`. Set `sourceMd` and optionally `audio` as described in the [site configuration schema](../schemas/web-transcript/v1.0.0/site-config.schema.json), then run the full build.

```sh
.venv/bin/python src/web_transcript/site.py all --config orch/web/example.json
```

Use `parse` to prepare only the data and audio. Use `render` to build pages from existing [report JSON](../schemas/web-transcript/v1.0.0/report-data.schema.json). Only the bundled example creates missing data during rendering. The builder copies configured audio files. Check the entire output directory and redistribution rights before sharing it.
