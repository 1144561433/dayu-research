# 音视频与本地转录（试用候选）

调用方提供明确的本地音视频、模型及输出路径，按下列接口准备媒体、转写并导出候选。禁止改写原件或历史审核结论；来源身份、公司范围、登记和交付由执行者按任务协议核定。

## 能力与边界

先按实际任务选择运行适配器及必要步骤，分别保存机器产物与业务审核状态。

执行财报下载时，按[音频压缩与临时文件规则](../../handbook/财报下载.md#音频压缩与临时文件)选择留存音频及处理临时 WAV。文中 `/ABS/TEMP/TASK/` 表示由当前运行环境的系统临时目录接口取得、为本次任务独立创建的目录。双路编排、`audio_pipeline run` 的工作目录及 `prepare/clip/clip-many` 输出放在该目录。逐路留存有效结果和必要回执，进程结束后清理大体积中间文件。工具不自动清理。

## 音频压缩候选

`media.compress(source, output_dir, mode=..., stream_index=..., channel=..., mono=..., attenuate_db=0, expected_sha256=..., timeout=...)` 只处理明确的本地来源与所选音轨。沿现有源字节快照、SHA 核对和不覆盖输出规则运行，固定工具从当前环境 PATH 查找，使用通用 FFmpeg 原生编码器。

- `mode="encode"`：AAC-LC、目标 64,000 bit/s、M4A，保留源采样率；实际平均码率从产物读取，目标值与实测值分列。已知有损音轨码率不高于64,000时拒绝重编码；有损码率未知时也拒绝，保留原件。PCM及已识别的无损编码可转换。
- `mode="remux"`：仅将已有 AAC 音轨复制封装为 M4A，不改变编码、码率、采样率或声道。其他低码率有损格式按责任协议原样留存，不为换后缀再编码。
- 编码默认不调整音量。确认编码引入削顶时，可从原件另选输出目录，以 `--attenuate-db 1` 等参数小幅降低全部声道电平。该参数只用于编码，取 0 到 6 dB，实际滤镜记在 `commands.convert`。按解码结果复核相对原件的电平、峰值及语音，衰减量不代表实测峰值余量。
- 多音轨必须提供 `stream_index`（全局编号），每次只输出这一轨，回执列出未处理音轨。默认保留该轨所有声道；`channel` 显式取一个从0开始的声道，`mono=True` 显式混合为单声道，二者互斥且仅用于 encode。调用方先核语言及声道内容，必要时分次处理全部所需音轨／声道。`mono=True` 按探测声道数等权平均下混（各声道 1/N 系数，单声道源直接保留），同内容声道合并前后电平保持中性；不使用 FFmpeg `-ac 1` 默认矩阵，其浮点管线为功率归一，会把逐样本一致的双声道抬升约 3 dB 并推高峰值。实际采用的下混表达式记录在回执 `commands.convert`。

```sh
.venv/bin/python -m src.research_tools.media compress \
  --input /ABS/source.mp4 --stream-index 1 --mode encode \
  --expected-sha256 '<源文件SHA256>' --output /ABS/TEMP/TASK/compressed
# 已有低码率 AAC 仅需封装时使用 --mode remux。
# 下载留存保留原声道，不传 --mono 或 --channel。
```

输出为新目录的 `audio.m4a` 和 `receipt.json`，回执 schema 为 `media_compression_receipt.v1`，不属于只描述16kHz PCM的 `media_receipt.v1`。保留源／输出身份、实际音轨元数据、选择及编码参数、命令和工具版本。前后各完整解码一次，以16kHz PCM样本计数核对实际时长，容许差值0.25秒并记录真实差值；头部时长不作为唯一通过依据。此计数用的临时WAV由系统临时目录接口创建，成功或异常退出均清理，不随产物归档。

实际输出还核AAC类型、encode时的LC profile、采样率、声道及已知语言标签。未通过时抛出错误，已建立工作目录则记录 `failure.json`；部分M4A不代表成功，重试使用新目录。CLI沿媒体入口返回0（机械完成）或2（失败）。源码和原件均不在此入口被替换、删除或写正式登记。

同两次解码在下混和重采样前用 FFmpeg `astats` 测量逐声道电平。`channel_levels.source/output` 分别列出各自从 0 开始的声道编号、全程 `rms_dbfs` 和采样峰值 `peak_dbfs`。静音的负无穷记为 `null`，超满幅的正值照录。峰值升高或过零分贝需结合源音频和对应片段判断是否新增削顶，不据全程统计推断局部时间对齐。

削顶判断、内容、核听和时间映射均为 pending。调用方按下载协议核内容、编码延迟、声音辨认及引用映射，再归档并决定原大文件清理。已有合格产物直接复用，禁止把已压缩版反复作为 encode 输入。

## 双路编排与恢复

`media prepare`、`clip` 和双路编排的准备步骤会把所选音轨混为单声道。先核实语音可合并。各声道承载不同内容或不能确认时，从留存音频分别解码到临时单声道 WAV（例如 FFmpeg 用 `-af "pan=mono|c0=c1" -ar 16000 -c:a pcm_s16le` 取第二声道），每份独立送入双路识别，记录源轨、声道和时间映射。

`audio_dual.run_dual(job, output_dir, runtime=...)` 为一场明确音频准备一次 WAV，顺序执行 Whisper 与 Qwen 的独立识别和既有导出。单路失败保留结果，另一条路继续；跨场并发由调用任务配置，不假定主机、内存或固定槽位。内置适配器可按[本地模型识别](#本地模型识别)说明首次下载指定模型。编排不写公司档案、不裁决文字、不核听、不删除原件。

编排依赖 `ASRRuntime` 接口，不依赖特定芯片：适配器提供 `runtime_id`、`normalize_options(engine, options)`、`model_identity(engine, options)` 和 `run(canonical_job, output)`。选项规范化由该运行适配器负责，模型内容身份须来自实际使用版本，不能仅用标签或路径；run 负责识别期间的输入/模型变化、取消及超时，写 `transcription_result.v1` 并返回同一结果。结果包含准确 job、音频身份、model_files、原始结果及 segments，内容与核听保持 pending。改变适配器语义时改变 runtime_id；禁止给独立复转灌入既有稿件作为识别答案。

当前内置 `LocalMLXRuntime` 复用已有本地 MLX 引擎，要求 Apple Silicon/macOS 及可访问 Metal 的推理环境；这些要求限于该适配器。CLI 通过 `--runtime` 显式选择实现：`mlx` 保持已有默认行为；`可信Python模块:无参数工厂` 加载满足 `ASRRuntime` 的实现。该参数由执行者在命令行提供，job 不决定可执行模块；工厂返回值须包含非空 `runtime_id` 和三个接口方法。按当前环境选择适配器，不自动降级或替换模型。工作目录锁使用 Unix `flock`。公共 job 不保存主机型号、固定用户目录或并发经验值。

Python 依赖按实际平台使用根目录 `requirements-macos.txt`、`requirements-linux.txt` 或 `requirements-windows.txt`，均复用公共 `requirements.txt`；MLX 适配器另安装 `requirements-asr-mlx.txt`。其他 ASR 实现按其实际后端准备依赖，不因安装平台清单就认定推理可运行。

job 的 schema 为 `audio_dual_job.v1`，必填 input/input_sha256/title/source_description/models；models 恰有 whisper/qwen 两项，选项由所选适配器核定。可选 runtime_id（须与适配器一致）、stream_index、media_timeout_seconds。内置适配器的各 model 选项为 model_dir/model_id/model_revision/language/parameters/timeout_seconds，沿下文 transcription 契约；路径由调用任务显式提供，相对路径按调用进程工作目录解析，入请求回执后固定实际位置。恢复在同一工作目录执行；跨机器迁移先固定新位置及版本，用新工作目录，不以相同模型名承接旧审核。

```sh
.venv/bin/python -m src.research_tools.audio_dual \
  --job orch/workpapers/TASK/dual-job.json --output /ABS/TEMP/TASK/dual-run \
  --evidence-root records/reviews/TASK/asr
# 其他环境：先准备实际支持 Whisper/Qwen 的可信适配器，并在 job 固定其 runtime_id。
.venv/bin/python -m src.research_tools.audio_dual \
  --runtime my_asr_runtime:create_runtime \
  --job orch/workpapers/TASK/dual-job.json --output /ABS/TEMP/TASK/other-runtime-run
```

可选 `--evidence-root`（Python 参数 `evidence_root`）在工作目录之外按准备回执 SHA-256 分目录保存 `request.json`、`media.json`。每路识别通过机器校验后立即保留原字节 `whisper.json` 或 `qwen.json`，同名同哈希复用，冲突报错。回执 `evidence_dir` 给出位置。可直接用机器稿做[机械对照](#机械对照候选)。目录存在不证明双路完成，这些文件也不替代运行检查点。

工作目录含 request.json、prepare/、两路 asr/export 的独立编号 attempt 及 runs/ 每次回执。工作目录排他锁不删除。已有成功 checkpoint 逐文件核哈希，ASR 另核实际选项与模型内容，才可复用。失败/中断 attempt 保留，重试新建。未完成导出可接续成功 ASR，不重复识别。改变请求、适配器或成功结果所用模型时使用新目录。已有成功产物被改写/缺失时报告失败，不静默重跑覆盖证据。

CLI 0 为机器完成待核，1 为完成带诊断待核，2 为失败，130 为中断；返回 comparison_review/content_review/listening_review 均 pending。不能把导出或某次 run 回执当作整体下载完成。按责任协议将实际采用的两路稿、时间定位及必要依据归档，工作目录本身仍可清理。

主线程运行期间将 SIGTERM 转为中断，沿适配器取消路径等待识别子进程退出、保存 interrupted 回执再释放锁，结束后恢复原信号处理器。非主线程库调用由宿主负责取消；SIGKILL、断电等不可捕获终止不能保证清理与回执，接续前先核实际进程，不把锁可取单独当作旧计算已退出。

`media.read_receipt(path, expected_sha256=..., verify_output=True)` 从 producer 读取 `media_receipt.v1`，兼容既有无 schema 但字段相同的回执；音频路径/哈希/时长取 output_audio，拒绝缺时长及不一致样本计数。verify_output 会核实际 WAV 字节和样本元数据。独立导出按回执绑定核对，临时 WAV 已清理时仍可执行。模型运行保留父进程前后内容哈希，worker 重核本地形状/配置，不再额外读一遍全部权重。

### 明确批量派发

`audio_batch.run_batch(request, output_dir)` 只派发显式单场 job。请求使用 `schema="audio_dual_batch.v1"`，提供正整数 `workers` 和非空 `jobs`；每项恰有 `job`（绝对路径）、`sha256`（实际文件哈希）、`workspace`（单场系统临时工作目录的绝对路径）。各 workspace 与批次输出目录不得重叠或嵌套。调用方按实际资源选择并发数，工具不扫描公司、不自动估计硬件槽位。

```json
{
  "schema": "audio_dual_batch.v1",
  "workers": 1,
  "runner": ["/ABS/PYTHON", "-m", "src.research_tools.audio_dual", "--evidence-root", "records/reviews/TASK/asr"],
  "jobs": [{"job": "/ABS/dual-job.json", "sha256": "替换为实际64位SHA256", "workspace": "/ABS/TEMP/TASK/dual-run"}]
}
```

```sh
.venv/bin/python -m src.research_tools.audio_batch \
  --request orch/workpapers/TASK/batch.json --output orch/workpapers/TASK/new_batch
```

派发前核 job 字节身份并保存输入快照。默认 runner 为当前 Python 的 `src.research_tools.audio_dual` CLI，单场相对路径按项目根目录解析。上例将 `/ABS/PYTHON` 替换为实际解释器路径，可在同一批次逐路留存。自选 runner 接收 `--job` 快照路径及 `--output` workspace，须沿单场契约处理输入身份、恢复、取消、子进程退出及退出码。派发器不向 shell 拼接命令，也不递归调用自身。

运行中调整后续派发时，在批次输出目录原子写入或替换 `workers.limit`，内容为 1 到请求 `workers` 上限之间的整数。降低上限后等待在途任务自然结束，复查负载后可提高或移除该文件恢复原上限。每项回执的 `worker_limit` 记录启动时的限制。无效值暂停新派发，若在途任务结束后仍无效则报错退出。

单场失败继续派发其他任务，记录逐项进程退出码及日志；复跑时使用新批次输出目录、原单场 workspace，由单场入口核定 checkpoint 是否可复用。批次 `finished` 只表示派发进程已结束，实际识别阶段、输入／模型身份及结果读各单场回执。批次内容及核听状态始终 pending；CLI 汇总退出码为 0（各项均 0）、1（含 1 且无失败）、2（有失败），中断为 130。中断停止新派发，终止本次仍活动的 runner 并等待退出，保留 interrupted／not_started 状态；异常中止记 aborted。单场 runner 须响应终止并清理所属识别进程，不能用进程名称批量终止其他任务。不可捕获终止的限制沿单场说明，恢复前核实际进程。

### 机械对照候选

`transcript_compare` 对同版音频的两路 canonical ASR 结果及可选 UTF-8 参考文字生成一次词流对齐。输入均绑定 SHA；参考文字的官方性、来自哪份原件及提取关系由调用方另核。保留全文、字面字符范围、对应机器段/块时间范围及插删替换，不截断为前若干差异。标点和中日韩等文字按实际 token 处理；空白保留在全文但不参与 token 匹配，频繁词采用 SequenceMatcher 启发式，匹配不是准确率或原音证据。超出显式 token 上限先核定分段输入；不输出财务纠错或“复核通过”。

```sh
.venv/bin/python -m src.research_tools.transcript_compare \
  --whisper <Whisper结果.json> --whisper-sha256 <实际SHA256> \
  --qwen <Qwen结果.json> --qwen-sha256 <实际SHA256> \
  --reference <已核来源的UTF8文字.txt> --reference-sha256 <实际SHA256> \
  --output orch/workpapers/TASK/comparison.json
```

相同块也须按协议核关键数字、专名、否定和限定条件。未匹配、ASR 时间诊断和粗粒度 Qwen 分块范围不得解释为精确逐词定位。

原始 `raw_result.text` 与拼接的 `segments.text` 分别保留并核对；两者不同时返回明确诊断、源内对照及两种表示各自的跨稿对照，不静默选一份消除差异。段时间和字符范围只对应 `segment_text`，不能套到未对齐的原始全文；原始全文缺失时显式标明回退与限制。

整场对照用 `iter_alignment_blocks(comparison, alignment_index)` 按顺序一次遍历所有块，单块用 `locate_alignment_block(comparison, alignment_index, block_index)`。先按 left、right 定位来源对。有对应分段对照时使用默认集合 segment_alignments，否则指定 `collection="alignments"`。下标只在选定集合内有效。直接使用各侧返回的 `text` 和相交的完整 `segments`，避免重新拼接时遗漏换行或把两路段号当作对应关系。原始全文与段文本不同时，原始全文块保持 `unmapped_text_basis`，参考文字和空侧不生成时间。返回的 `segment_check`、粗分块时间及时间轴限制继续由调用方核定。

长稿使用 `align_sections(left, right, sections, max_tokens=30000)`；每项明确两份完整输入的 `left_chars/right_chars`，采用左闭右开字符区间，必须从零起、顺序相接、覆盖至各自末尾。缺段、重叠、尾部遗漏或单段超上限均拒绝；空侧可表达插删。输出保存全文与计划，块字符范围回到完整输入坐标，token 范围仍属本段。`literal_coverage_complete` 只证明输入字符分配无遗漏，不证明两边章节配对正确或原始会议完整。调用方按实际内容核定分段，禁止按时长／字符比例自动假定对应，或因零秒起始、空白裁剪丢失原文。

## 单步骤能力

| 入口 | 实际工作 | 需要执行者另行判断 |
| --- | --- | --- |
| `media probe` | 探测本地文件的容器、音轨、编码和头部时长 | 来源身份、会议覆盖、头部时长是否准确 |
| `media compress` | 所选音轨编码为AAC-LC 64kbps或AAC无损封装，检查格式及前后实际解码时长 | 复用资格、声道语义、声音辨认、时间映射及原件替换 |
| `media prepare` | 选定音轨完整解码为 16 kHz、单声道、PCM16 WAV | 音轨语言、混音是否合适、是否取得完整会议 |
| `media clip` | 按解码后的实际样本裁剪明确区间，保存原区间与派生文件身份 | 目标原话是否在片段中、是否已核听 |
| `media clip-many` | 同版来源只完整解码一次，按多个明确区间生成独立片段及既有格式回执 | 每段时间定位及内容核验范围 |
| `transcription run` | 用明确的本地 Whisper 或 Qwen3-ASR 模型识别准备好的 WAV；保留 Parakeet 接口兼容 | 语种、文字、专名、数字及发言人是否正确 |
| `transcription check` | 检查已提供段落的时间戳、空文本、重复、重叠与区间并集 | 无文字区间是静音、音乐还是漏识别 |

所有转录结果均为从音频派生的机器稿，`content_review` 和 `listening_review` 保持 `pending`。两个模型一致、进程退出 0、时间戳覆盖完整，均不等于原音核听或译文审核通过。工具不推断发言人、不自动改数字、不据相似度删除重复段落。

## 媒体准备与回听片段

在项目根目录运行。使用已安装的 `ffmpeg` 和 `ffprobe`；不存在时明确报错，不自动安装或改系统。只接受本地常见独立媒体文件，禁用网络协议，拒绝 HLS/播放列表等引用式输入。输入先流式复制到私有快照，源 SHA 与实际解码字节相同。

```sh
.venv/bin/python -m src.research_tools.media probe \
  --input /ABS/source.mp4 --output /ABS/trial/new_probe.json
.venv/bin/python -m src.research_tools.media prepare \
  --input /ABS/source.mp4 --stream-index 1 \
  --expected-sha256 '<已选定原件SHA256>' --output /ABS/TEMP/TASK/new_audio
.venv/bin/python -m src.research_tools.media clip \
  --input /ABS/TEMP/TASK/new_audio/audio.wav --start 20.25 --end 35.5 \
  --expected-sha256 '<准备后WAV的SHA256>' --output /ABS/TEMP/TASK/new_clip
```

`stream-index` 是 ffprobe 给出的全局音轨编号。只有一条音轨时可以省略；多音轨必须明确选择，不能默认将第一条当所需语言。视频轨或不存在的编号会被拒绝。

`prepare/clip` 输出新目录内的 `audio.wav` 和 `receipt.json`。回执保存原件及派生文件 SHA、选中音轨、真实 PCM 样本数、工具版本和实际命令。头部时长与解码样本时长分别记录。不存在成功回执的目录不能视为完成；运行失败可能留下 `failure.json` 或部分文件，重试使用新的输出目录。

同一来源需多个片段时，用 `media.clip_many(source, output_dir, intervals=[{"start": 0, "end": 20}, ...], ...)`，其他来源身份、音轨及超时参数沿 `clip`。CLI 为 `media clip-many --input ... --intervals <区间JSON文件> --output /ABS/TEMP/TASK/new_clips`，区间文件是上述对象的非空列表。一次源快照及完整解码后，先核全部区间再逐段输出；每段在 `00000/` 等序号目录保留 `audio.wav` 和标准 `media_receipt.v1`。父 `media_clip_batch.v1` 回执引用各片段回执身份，不作为单片段媒体回执。后续片段失败时已完成片段仍可回查，但不发布父成功回执；预算覆盖整个批次。

裁剪区间是**所选音轨解码后、首个样本为零的时间轴**，不是原视频播放 PTS。先完整解码所选音轨，再按 16,000 样本/秒裁剪，因而裁剪长文件也会完整解码。端点采用 Python `round` 的最近样本取整；回执同时记录请求区间、实际样本边界以及容器/音轨的原始起点。到原视频播放时间的映射保留未知，不能直接把局部 WAV 时间戳当作原视频时间戳。对已有片段再切片时，通过其上游回执关联原区间。

媒体命令支持 `--timeout`，默认 300 秒、最大 3,600 秒；预算用于各子进程及处理阶段检查，不是操作系统硬实时保证。`prepare`、`clip`、`clip-many` 将声道混合为单声道，不进行说话人分离。所有输出必须不存在，拒绝覆盖文件、符号链接和目录，并拒绝写入项目 `data/`、`1财报/` 和公司登记目录。

## 本地模型识别

电话会下载按实际环境选择 Whisper/Qwen 运行适配器。内置 `transcription run` 及 `LocalMLXRuntime` 使用 `backend="whisper"` 经 `mlx-whisper` 生成主机器稿，再使用 `backend="qwen"` 经 `mlx-audio` 调用本地 Qwen3-ASR 独立识别同一音频；只有这套内置实现依赖 Apple Silicon/MLX 和可访问 Metal 的环境。其他运行实现通过上文 `ASRRuntime` 接口及 `--runtime` 接入，沿用同版音频、独立识别及机器回执要求。取得文字稿时按[下载协议](../../handbook/财报下载.md#电话会材料)加入对照。`parakeet` 接口仅在调用方明确选择且具备依赖和模型时可用；本协议规定的第二路使用 Qwen ASR。

显式指定模型目录、ID 和版本。下列两个示例使用项目根目录下的相对路径。使用其他工作目录时改为相同位置的绝对路径。首次实际转录时，只有目录不存在、三项均与[固定清单](asr_models.json)一致、音频及 MLX 环境检查通过，才会从 Hugging Face 下载所选模型。Whisper 约 3.1 GB，Qwen 约 2.5 GB。下载仅请求公开模型文件，音频留在本地。逐文件核对 SHA-256 并验证结构后才启用，失败后可重试。下载和校验时间不计入推理超时。

已有目录（含不完整目录）不会被覆盖。其他模型须自行准备。设置 `HF_HUB_OFFLINE=1` 可禁止自动下载。环境检查、作业校验和已有结果核验均不下载。模型目录及内部不得使用符号链接。使用目录内实际文件集合和逐文件 SHA 标识模型；`model_id/model_revision` 是调用方提供的标签，工具不证明其官方身份。输入 WAV 必须为非空、完整的 16 kHz mono PCM16；视频或其他采样格式先用 `media prepare`。

Whisper 的 job 示例：

```json
{
  "schema": "transcription_job.v1",
  "audio_path": "/ABS/TEMP/TASK/new_audio/audio.wav",
  "audio_sha256": "准备后WAV的64位SHA256",
  "backend": "whisper",
  "model_dir": "orch/models/whisper-large-v3",
  "model_id": "mlx-community/whisper-large-v3-mlx",
  "model_revision": "49e6aa286ad60c14352c404340ded53710378a11",
  "language": "zh",
  "parameters": {
    "initial_prompt": null,
    "temperature": 0.0,
    "condition_on_previous_text": false,
    "word_timestamps": true
  },
  "timeout_seconds": 3600
}
```

```sh
.venv/bin/python -m src.research_tools.transcription run \
  --job /ABS/job.json --output /ABS/trial/new_transcription.json
.venv/bin/python -m src.research_tools.transcription check \
  --segments /ABS/segments.json --duration 120.5 \
  --output /ABS/trial/new_timestamp_check.json
```

Whisper 的 `language` 必须明确指定实际支持的代码或 `auto`。自动识别可能被片头提示、静音或短暂外语误导；不把模型检测值当作已核定语种。提示词默认为空，若使用专名提示，须由调用方显式提供并保留，不据此改写来源原话。

Qwen job 沿用同一 `transcription_job.v1` 结构，设置 `backend="qwen"`，指向执行环境中实际可用的本地 MLX Qwen3-ASR 目录，调用方核定并显式提供模型路径。入口检查 `config.json` 的 `model_type=qwen3_asr` 和实际权重；分片模型按索引检查所需文件。`model_id`、`model_revision` 照实际下载身份记录，运行仍以本地文件哈希为准。

```json
{
  "schema": "transcription_job.v1",
  "audio_path": "/ABS/TEMP/TASK/new_audio/audio.wav",
  "audio_sha256": "与Whisper输入一致的准备后WAV的64位SHA256",
  "backend": "qwen",
  "model_dir": "orch/models/Qwen3-ASR-1.7B-8bit",
  "model_id": "mlx-community/Qwen3-ASR-1.7B-8bit",
  "model_revision": "a8379a2e2f9e313c9292cdf1af4055ab56d50d55",
  "language": "auto",
  "parameters": {"chunk_duration": 30, "max_tokens": 8192, "temperature": 0.0},
  "timeout_seconds": 3600
}
```

Qwen 支持 `auto` 或模型支持的语言代码，如 `zh`、`en`、`yue`。参数限定为 `chunk_duration`（1–30 秒，默认 30）、`max_tokens`（1–8192，默认 8192）和 `temperature`（0–1，默认 0）。分块参数是低能量切分的目标时长，实际边界由后端给出。入口固定单批、关闭流式输出、按后端默认将过短块补齐到一秒，禁止传入其他稿件作提示或答案。输入时间轴保持实际音频范围。

Qwen 的 `segments` 是识别分块的起止范围。结果用 `timestamp_basis=audio_chunk_bounds_not_word_alignment` 标识，Markdown 同时说明粒度，SRT 每条对应完整分块。逐句或逐词定位须另行核对原音，不能从整块时间范围均分推造。完整后端输出、模型身份、参数及识别语言照录；自动语言标签不能证明中英混合内容完整识别。按下载协议对切换处、漏话及争议片段补测，保留原稿；短尾段或静音中的新增文字同样须核查。

先 `media prepare` 一次，再分别用 `transcription run` 执行 Whisper 和 Qwen job，保存为两个独立结果。已有同版 Whisper 结果时补做 Qwen，沿相同原音频和区间映射对照。使用 `audio_pipeline run` 时，其 `transcription` 对象同样支持 `backend="qwen"`；单次调用只运行所选模型，执行者须分别调用并完成协议要求的对照复核。两种 Agent 调用同一个 Qwen 模型仍属同一路识别。

Parakeet 使用 `backend="parakeet"`、`language="auto"`，其适配接口不支持强制语种，非 auto 会被拒绝。其参数仅为 `chunk_duration`、`overlap_duration`、`max_words`、`max_duration`、`silence_gap`，默认分别为 120、15、40、20、2；不能把 Whisper 的参数静默套给 Parakeet。调用方仍须确认具体模型支持输入语言。

每次运行使用新 Python 子进程，避免同路径模型缓存沿用旧权重。引擎只读音频快照，模型文件在运行前后核对。超时结束并回收子进程；`timeout_seconds` 仅限制引擎子进程，不包含大模型文件哈希等准备阶段。单作业 `transcription run` 不自动断点跳过或重试；双路恢复由上文编排入口核实际身份。即使源音频相同，既有结果也不因同名路径被认作适用于新参数。

单个结果 JSON 同时保存完整后端原结果、实际生效参数与版本、输入身份、模型文件身份、时间段及机械诊断。时间戳使用当前输入 WAV 的零点；上游音轨/片段映射通过媒体回执关联。诊断保留负数、倒序、越界、重复、重叠和空文字，不自动夹紧、排序改稿或补零。没有时间戳覆盖的区间单独列出，可能是静音、音乐或未识别内容，不直接判为漏话。

`segments.json` 为 `[{"start":0.2,"end":1.5,"text":"机器转录原文"}]`。`check` 不加载模型，仅检查这些已提供的字段；它不能反向证明声波包含该句。

## 单文件串联与转写产物

可选用 `audio_pipeline` 串联媒体准备、转写和导出。`run` 只处理一份明确输入，顺序调用现有 `media.prepare`、`transcription.run_job` 和产物导出。`prepare` 已包含探测，探测信息保留在其回执中，不额外重复探测。模型目录、语言和参数仍由调用方明确提供，可使用已核定且获授权的本地模型；不查找其他公司的目录。首次下载沿用上面的固定清单。

```json
{
  "schema": "audio_pipeline_job.v1",
  "input": "/ABS/source.mp4",
  "input_sha256": "实际媒体文件的64位SHA256",
  "title": "公司／期间／会议名称",
  "source_description": "实际提供方、原件身份和来源链接；由调用方核实并填写",
  "transcription": {
    "backend": "whisper",
    "model_dir": "/ABS/local_model/whisper",
    "model_id": "调用方记录的模型名称",
    "model_revision": "调用方记录的模型版本",
    "language": "en"
  },
  "media_timeout_seconds": 3600
}
```

多音轨时另填明确的 `stream_index`。`transcription` 可加前述后端支持的 `parameters` 和 `timeout_seconds`；选择 Qwen 时按上文明确语言和参数；选择 Parakeet 时按其契约设 `language=auto`。来源说明是调用方声明，工具不判定官方身份；确认使用官方录音时，在说明中明确标为“依据官方录音本地转写”。

```sh
.venv/bin/python -m src.research_tools.audio_pipeline run \
  --job /ABS/pipeline_job.json --output /ABS/TEMP/TASK/new_run

# 已有 transcription_result.v1 时仅导出，不加载模型或重做 ASR。
.venv/bin/python -m src.research_tools.audio_pipeline export \
  --input /ABS/TEMP/TASK/new_run/asr.json --expected-sha256 '<实际ASR结果SHA256>' \
  --media-receipt /ABS/TEMP/TASK/new_run/prepared/receipt.json \
  --title '公司／期间／会议名称' --source-description '已核定的来源说明' \
  --output /ABS/trial/new_exports
```

串联目录保留 `request.json`、`prepared/`、`asr_job.json`、`asr.json`、`products/` 及成功回执 `receipt.json`。导出目录包含 `transcript.json`、`transcript.md`、可生成时的 `transcript.srt`、`review_windows.json` 及导出回执。JSON 完整保留所选 ASR 结果、原始后端内容和模型身份；Markdown 转义排版字符，SRT 仅将时间转换为最近毫秒并规范换行。无有效字幕段、时间戳非法或取整后没有正时长等情况，保留 JSON/Markdown 和诊断，整份 SRT 暂不生成，不自动夹紧时间或丢弃段落来生成看似完整的字幕。

`review_windows.json` 只列含数字字符、结构异常的段落及时间戳未覆盖区间，全部为待核候选，不截断为固定条数。执行者按调用任务的原音复核要求核听数字、专名、否定和限定条件，包括用文字拼写的数字。未覆盖区间可能是静音、音乐或漏识别。工具不执行财报数字比对、自动纠错、核听批准或自动裁剪；需要片段时由调用方选定区间后使用 `media clip`。

`export` 可选传入媒体回执，核对其输出音频哈希和时长与 ASR 输入一致；导出不重新读取音频、加载模型或证明实际核听。已有 ASR 的失败状态不能导出为完成稿。所有新目录均不覆盖；失败可能保留部分产物和 `failure.json`，以实际阶段及成功回执判断机械生成状态。已有可用 ASR 时可在新目录单独重试导出，不自动重跑整条链路。工程命令只读输入并生成候选；调用方按获授权任务协议核验留存产物、处理原件留存或删除及更新引用和登记。

## 退出码与失效处理

| 命令 | 0 | 1 | 2 |
| --- | --- | --- | --- |
| media | 机械探测/处理已输出 | 不使用 | 输入、解码、超时或保存失败 |
| transcription run | `completed_unreviewed` | `completed_with_diagnostics` | 校验失败，或写出 `failed` 回执 |
| transcription check | 无所列结构诊断 | 有结构诊断，结果仍保存 | 输入或保存错误 |
| audio_pipeline run/export | 机器产物生成且无所列诊断，仍待核 | 产物生成并保留诊断，SRT 可能未生成 | 输入或执行失败；中断返回 130 |

参数、输入或模型预检失败可能不生成回执；已进入转录执行后捕获到的失败保存 `status=failed` 和实际错误。保存本身失败时以进程错误为准，不能仅凭旧文件存在判断完成。失败结果和成功结果都不替代内容审核。

Whisper 等后端的非有限统计数不能直接写入严格 JSON。公共 worker 将该值表示为 `null`，同时在 `serialization_diagnostics` 保存 `raw_result` 内字段路径、原始 `nan`／`inf`／`-inf` 表达和表示方法；保留文字及其他有效值。诊断并入结果，状态为 `completed_with_diagnostics`。非有限时间戳仍不构成有效时间区间，不补零，也不升级内容或核听状态。有限正常结果沿原格式保存。

跨场并发由调用任务按实际设备、模型与可用资源限定批次，分别记录排队等待和识别时间；不以抢锁轮询时间代替推理耗时。中断后复用身份一致的成功一路和可用导出，只重做失败步骤；同类结果序列化错误先定位，避免无差别整场重跑。媒体容器后缀不能证明有无画面；少量抽帧、OCR 重叠率和时间戳并集仅供定位，不自动证明全片信息或语音内容完整。

## 内容验收

按[逐场材料处理](../../handbook/财报下载.md#电话会材料)完成实际内容及原音复核。单次识别和导出的 pending 回执保持原样，另记实际核验区间、判断与限制。对齐、部分命中、数字子串或文本相似度不能证明整段通过。
