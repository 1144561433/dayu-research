# 第三方许可 / Third-party notices

本项目原创协议和代码采用 [Apache License 2.0](LICENSE)。上游组件保留自己的版权与许可。本清单适用于只发布源码和依赖声明的情形。安装时下载的第三方包、浏览器、字体、模型和研究资料均不随仓库分发。

Original protocols and code use [Apache License 2.0](LICENSE). Third-party components retain their copyrights and licenses. This review covers source distribution with dependency declarations. Downloaded packages, browsers, fonts, models and research materials are outside the repository.

## Python 直接依赖 / Direct Python dependencies

下表按 macOS arm64、Python 3.11 的实际安装版本列出直接依赖，包括嵌套清单和可选组件。通用及 Vision 使用新环境，MLX 使用已有环境。链接指向各版本的上游发布页。版本仅用于说明核对范围，安装约束见根目录各平台清单。

The table identifies the direct dependencies reviewed on macOS arm64 with Python 3.11, including nested requirements and optional features. Core and Vision versions come from a clean installation. MLX versions come from an existing environment. Links point to the reviewed releases. The platform requirements files determine installation constraints.

| 范围 / Scope | 组件 / Package | 版本 / Version | 主许可 / Main license |
| --- | --- | --- | --- |
| 通用 / Core | [beautifulsoup4](https://pypi.org/project/beautifulsoup4/4.15.0/) | 4.15.0 | MIT |
| 通用 / Core | [bleach](https://pypi.org/project/bleach/6.4.0/) | 6.4.0 | Apache-2.0 |
| 通用 / Core | [croniter](https://pypi.org/project/croniter/6.2.4/) | 6.2.4 | MIT |
| 通用 / Core | [fastapi](https://pypi.org/project/fastapi/0.168.0/) | 0.168.0 | MIT |
| 通用 / Core | [fonttools](https://pypi.org/project/fonttools/4.69.1/) | 4.69.1 | MIT |
| 通用 / Core | [httpx](https://pypi.org/project/httpx/0.29.0/) | 0.29.0 | BSD-3-Clause |
| 通用 / Core | [huggingface-hub](https://pypi.org/project/huggingface-hub/2.3.0/) | 2.3.0 | Apache-2.0 |
| 通用 / Core | [ijson](https://pypi.org/project/ijson/3.6.0/) | 3.6.0 | BSD-3-Clause AND ISC |
| 通用 / Core | [jinja2](https://pypi.org/project/jinja2/3.1.6/) | 3.1.6 | BSD-3-Clause |
| 通用 / Core | [json5](https://pypi.org/project/json5/0.13.0/) | 0.13.0 | Apache-2.0 (code) |
| 通用 / Core | [jsonschema](https://pypi.org/project/jsonschema/4.26.0/) | 4.26.0 | MIT |
| 通用 / Core | [lxml](https://pypi.org/project/lxml/6.2.1/) | 6.2.1 | BSD-3-Clause |
| 通用 / Core | [markdown-it-py](https://pypi.org/project/markdown-it-py/4.3.0/) | 4.3.0 | MIT |
| 通用 / Core | [opencc-python-reimplemented](https://pypi.org/project/opencc-python-reimplemented/0.1.7/) | 0.1.7 | Apache-2.0 |
| 通用 / Core | [openpyxl](https://pypi.org/project/openpyxl/3.1.5/) | 3.1.5 | MIT |
| 通用 / Core | [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | Apache-2.0 OR BSD-2-Clause |
| 通用 / Core | [pdfminer.six](https://pypi.org/project/pdfminer.six/20260107/) | 20260107 | MIT |
| 通用 / Core | [pdfplumber](https://pypi.org/project/pdfplumber/0.11.10/) | 0.11.10 | MIT |
| 通用 / Core | [pillow](https://pypi.org/project/pillow/12.3.0/) | 12.3.0 | MIT-CMU |
| 通用 / Core | [playwright](https://pypi.org/project/playwright/1.66.0/) | 1.66.0 | Apache-2.0 |
| 通用 / Core | [pypdf](https://pypi.org/project/pypdf/6.21.4/) | 6.21.4 | BSD-3-Clause |
| 通用 / Core | [pypdfium2](https://pypi.org/project/pypdfium2/5.14.0/) | 5.14.0 | Apache-2.0 / BSD-3-Clause + third-party notices |
| 通用 / Core | [python-docx](https://pypi.org/project/python-docx/1.2.0/) | 1.2.0 | MIT |
| 通用 / Core | [rapidfuzz](https://pypi.org/project/rapidfuzz/3.14.6/) | 3.14.6 | MIT |
| 通用 / Core | [reportlab](https://pypi.org/project/reportlab/4.5.1/) | 4.5.1 | BSD-style |
| 通用 / Core | [requests](https://pypi.org/project/requests/2.34.2/) | 2.34.2 | Apache-2.0 |
| 通用 / Core | [sherpa-onnx](https://pypi.org/project/sherpa-onnx/2.0.0/) | 2.0.0 | Apache-2.0 |
| 通用 / Core | [uvicorn](https://pypi.org/project/uvicorn/0.56.0/) | 0.56.0 | BSD-3-Clause |
| 通用 / Core | [weasyprint](https://pypi.org/project/weasyprint/69.0/) | 69.0 | BSD-style |
| 通用 / Core | [websockets](https://pypi.org/project/websockets/16.1.1/) | 16.1.1 | BSD-3-Clause |
| 通用 / Core | [xlrd](https://pypi.org/project/xlrd/2.0.2/) | 2.0.2 | BSD-style |
| 通用 / Core | [yt-dlp](https://pypi.org/project/yt-dlp/2026.12.06/) | 2026.12.06 | Unlicense |
| macOS Vision | [ocrmac](https://pypi.org/project/ocrmac/1.0.1/) | 1.0.1 | MIT |
| macOS Vision | [pyobjc-framework-quartz](https://pypi.org/project/pyobjc-framework-quartz/13.1/) | 13.1 | MIT |
| macOS Vision | [pyobjc-framework-vision](https://pypi.org/project/pyobjc-framework-vision/13.1/) | 13.1 | MIT |
| MLX ASR | [mlx-audio](https://pypi.org/project/mlx-audio/0.6.9/) | 0.6.9 | MIT |
| MLX ASR | [mlx-whisper](https://pypi.org/project/mlx-whisper/0.4.3/) | 0.4.3 | MIT |
| MLX ASR | [transformers](https://pypi.org/project/transformers/5.24.1/) | 5.24.1 | Apache-2.0 |

## 另行分发运行环境 / Redistributing a runtime

- [Pyphen](https://github.com/Kozea/Pyphen) 是 WeasyPrint 的间接依赖，代码提供 GPL-2.0-or-later、LGPL-2.1-or-later 或 MPL-1.1 许可选择。随附断词词典有各自的许可和署名要求。certifi、fqdn 及 tqdm 的部分内容涉及 MPL-2.0。json5 的基准测试数据另有声明。
- 若分发虚拟环境、容器、冻结网站或可执行文件，须按实际平台和构建逐项核对第三方声明、源码提供义务及再分发条件。特别注意 FFmpeg 的编译选项、yt-dlp 的独立二进制、Playwright 下载的浏览器、PDFium、原生推理库、OCR 语言包、模型权重和字体。公开原始财报、研报、音频或转录稿前另核资料权利与使用条款。

- [Pyphen](https://github.com/Kozea/Pyphen), installed through WeasyPrint, offers GPL-2.0-or-later, LGPL-2.1-or-later or MPL-1.1 for its code. Its hyphenation dictionaries carry individual terms and credits. MPL-2.0 applies to certifi, fqdn and parts of tqdm. json5 benchmark data has separate notices.
- Before distributing virtual environments, containers, frozen sites or executables, check the actual builds for notices, source availability obligations and redistribution terms. Review FFmpeg build options, standalone yt-dlp binaries, Playwright browsers, PDFium, native inference libraries, OCR language data, model weights and fonts. Check rights and terms separately for financial filings, research reports, audio and transcripts.

## PDF 组件许可副本 / PDF component license copies

| 组件 / Component | 核对版本 / Reviewed version | 上游许可 / Upstream license | 许可副本 / License copy | 源码 / Source |
| --- | --- | --- | --- | --- |
| pdfplumber | 0.11.10 | MIT | [MIT](licenses/pdfplumber-MIT.txt) | [jsvine/pdfplumber](https://github.com/jsvine/pdfplumber) |
| pdfminer.six | 20260107 | MIT | [MIT](licenses/pdfminer.six-MIT.txt) | [pdfminer/pdfminer.six](https://github.com/pdfminer/pdfminer.six) |
| pypdfium2 | 5.14.0 | Apache-2.0 / BSD-3-Clause；依赖另有声明 / dependencies carry additional notices | [Apache](licenses/pypdfium2-Apache-2.0.txt)、[BSD](licenses/pypdfium2-BSD-3-Clause.txt) | [pypdfium2-team/pypdfium2](https://github.com/pypdfium2-team/pypdfium2) |
| PDFium | 以安装 wheel 的 `PDFIUM_INFO` 为准 / identified by the installed wheel | BSD-style 及随附第三方声明 / BSD-style and accompanying third-party notices | [PDFium](licenses/PDFium.txt) | [PDFium](https://pdfium.googlesource.com/pdfium/) |

许可副本逐字节来自以上本机安装版本的 wheel 许可目录；PDFium 副本来自本次验证的 macOS arm64 wheel。PDFium 二进制包含更多第三方组件，其完整许可随实际安装的 wheel 提供；平台／构建变化时以对应 wheel 为准，不将此处副本当作所有二进制的完整许可清单。pypdfium2 的非程序资料另有 CC-BY-4.0 等声明，详见其上游 REUSE 清单。若另行打包分发运行环境，须保留实际分发组件的完整声明。

License copies are byte-for-byte from the reviewed installed wheels; the PDFium copy comes from the macOS arm64 wheel used here. PDFium binaries include additional third-party components, whose complete notices accompany the actual wheel. Different platforms and builds must retain their corresponding notices; these copies are not a complete inventory for every binary. Non-code pypdfium2 materials have additional notices, including CC-BY-4.0; see its upstream REUSE inventory. A separately distributed runtime must preserve the full notices for the components actually bundled.
