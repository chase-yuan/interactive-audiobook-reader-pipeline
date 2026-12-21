# Interactive Audiobook Reader Pipeline (双语有声点读书制作与发布流水线)

<p align="center">
  <b>面向 macOS 与 Apple Silicon 原生打造的工业级双语有声点读书制作、声学对齐与数字化发布流水线。</b><br>
  <i>以 Apple Books 级排版标准，实现 EPUB 句子级纯净拆分、MLX 毫秒级声学强制对齐、全键盘交互影子跟打、单句专注舱与密码学发布门禁。</i>
</p>

<p align="center">
  <a href="README.md">English</a> | <a href="README_ZH.md"><b>简体中文</b></a>
</p>

<p align="center">
  <a href="https://audiblelibrary.online/books/the-psychology-of-money/"><img src="https://img.shields.io/badge/线上示范站-audiblelibrary.online-4338ca?style=flat-square&logo=safari&logoColor=white" alt="Live Demo"></a>
  <a href="https://apple.com"><img src="https://img.shields.io/badge/支持平台-macOS%2013%2B-0f172a?style=flat-square&logo=apple&logoColor=white" alt="Platform"></a>
  <a href="https://apple.com"><img src="https://img.shields.io/badge/硬件架构-Apple%20Silicon%20(M1--M5)-334155?style=flat-square" alt="Hardware"></a>
  <a href="https://github.com/ml-explore/mlx"><img src="https://img.shields.io/badge/声学引擎-Apple%20MLX%20Whisper-0284c7?style=flat-square" alt="Engine"></a>
  <a href="https://github.com/chase-yuan/interactive-audiobook-reader-pipeline"><img src="https://img.shields.io/badge/测试矩阵-270%20项全部通过-10b981?style=flat-square" alt="Tests"></a>
  <a href="https://github.com/chase-yuan/interactive-audiobook-reader-pipeline"><img src="https://img.shields.io/badge/发布门禁-密码学校验放行-475569?style=flat-square" alt="Quality Gate"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/开源协议-MIT-64748b?style=flat-square" alt="License"></a>
</p>

---

## 核心设计理念：为什么做这个工具？

我做这个工具的初衷，源自自己在英文深度精读中对“专注力”与“学习科学”的切实探索：

1. **视听双轨协同，锁定深度专注**：单纯阅读容易走神，单纯听书容易滑水。而在阅读文本的同时聆听专业录音室的原声朗读，双感官通道协同输入，能让大脑迅速进入高度专注的沉浸心流。
2. **动态跳动高亮，视觉流动锚定**：伴随朗读节奏实时跳动的单词高亮，为眼球提供了精准的视觉锚点。它让视觉焦点紧紧咬住听觉流动，彻底杜绝“听着听着不知道读到哪”或“视线溜号走神”的脱节痛点。
3. **纯英阅读模式：引入“必要的难度 (Desirable Difficulty)”**：默认纯英文浸润，不让大脑过早依赖中文译文这一拐杖。通过给大脑施加适度而必要的认知负荷，逼迫大脑在纯英语境中直接建立语义联结与原语语感。
4. **按需双语模式：精准为大脑减负**：学习需要挑战，但也需要保护持续性。系统支持随时一键展开双语对照或逐句点读，在遭遇晦涩长难句或认知过载时即时为大脑减负，让精读兼具挑战与从容。
5. **交互式影子跟打：由“被动输入”跃迁为“具身肌肉记忆”**：听懂不代表掌握。借助全键盘影子跟打，把每一句话的拼写、语感与节奏刻入肌肉深层记忆，实现“听觉-视觉-动觉”三位一体的闭环强化。
6. **语境地道翻译与高阶生词解析**：摒弃生硬呆板的字面机翻，提供高度契合图书叙事语境的地道中文译文；结合词性、国际音标 (IPA) 与 CEFR C1/C2 词汇解析，帮助读者在具体上下文中真正吃透核心短语与生词。

---

## 为什么需要这套工业级流水线？

将一本完整的原版英文书（动辄数十万字、几十小时音频）转化为具备“点读”与“毫秒级单词同步”的高品质数字读物，手工或玩具级脚本通常会遇到以下致命阻力：
1. **音频与文本漂移 (Audio Drift)**：录音师的语气停顿、重复朗读或非自然省音，会导致传统基于时间均匀切分的方案在几分钟后完全错位；
2. **标点与排版崩溃**：特殊缩写、多重双引号、连字符与分段混杂，导致句子边界被错误切断，破坏完整语义；
3. **前置与句间声学黑洞**：传统工具无法检测章节音频开头的导读空白或正文漏录，导致用户播放时出现长时间死寂；
4. **分发包袱沉重**：常见方案依赖庞大的 Node/Electron 后端或在线 API 代理，断网无法阅读，迁移成本高昂。

**本流水线提供工业级确定性保障：**  
以离线、非破坏性、密码学门禁为底层契约，从标准 EPUB 和录音室音频出发，经历句子提取、MLX 神经声学对齐、语境难词剖析与质量门禁审计，最终编译为单文件、零外部依赖的 Apple Books 级交互式静态读物。

> [!NOTE]
> 线上生产级体验示范站：可直接使用 Safari 或任意现代浏览器访问 [《金钱心理学》](https://audiblelibrary.online/books/the-psychology-of-money/)（EPUB + 录音室有声书模式）或 [《Wait But Why》精选合集](https://audiblelibrary.online/books/wait-but-why/)（**知名作者图文博客 ➔ 交互式双语有声书模式**），无需安装任何插件或配置环境。

---

## 核心交互与沉浸系统

![交互式阅读器实机演示](images/demo_interactive_flow_v2.gif)

### 1. 毫秒级单词原声追踪 (Acoustic Tracking)
基于 Apple Silicon 神经网络计算的高精度时间戳，文字背景平滑跟随原声朗读点亮，无视觉抖动。

### 2. 逐句精读与语境难词卡 (Nuance Cards)
点击任意句子无缝唤起地道中文翻译、CEFR C1/C2 高阶词汇标注、国际音标 (IPA) 及词性辨析。

### 3. 交互式影子跟打练习引擎 (Interactive Shadow Typing)
- **物理声学按键反馈**：内置四种真实敲击音频包（Mechanical 青轴、Typereader 打字机、Bubble 气泡音、Mute 静音），打造沉浸打字节奏；
- **排版零跳动绝对不变量 (CLS = 0)**：严格锁定单词物理盒模型尺寸，高亮敲击与未敲击状态绝不发生文本缩放与推挤抖动；
- **智能标点与空格吸收**：遇到句尾或句中标点符号时，空格键自动吸收标点并流畅步进至下一词；
- **Cloze 核心生词挖空模式**：基于 CEFR 难度自动将核心关键词挖空，强制调动主动提取（Active Recall）记忆网络；
- **移动端虚拟退格桥接**：采用零宽空格（`\u200B`）状态机桥接 iOS/iPadOS 虚拟键盘退格事件，保证触屏设备跟打顺滑。

### 4. 单句沉浸专注舱 (Single Sentence Focus Mode)
- **视觉噪音归零**：一键将全篇上下文折叠，聚焦于当前单句高保真卡片；
- **阶梯式字体字阶缩放**：支持通过快捷键多级步进缩放字号，适配大屏桌面与移动设备阅读；
- **双模式快捷键系统**：内置专属于阅读模式与跟打模式的独立热键表，按 `?` 或点击快捷键徽标即刻唤起交互速查模态框。

### 5. Apple Books 级系统字体排印
内置 San Francisco 与 New York 衬线字体族，严格遵循 44px 触控响应区，提供纯白、暖黄羊皮纸与 OLED 纯黑三种专业阅读模式。

### 6. 知名作者图文博客 ➔ 交互式双语有声书（NEW）
不再局限于 EPUB 电子书——内置 `wbw_scraper.py` 与 3 层发布门禁 `illustrated_release_gate.py`，可将 *Wait But Why* 等知名作者的长文图文博客一键转化为交互式双语有声合集：
- **DOM 级纯净清洗**：自动剥离脚注角标（`rel="footnote"`）与博客首尾推广块（PDF/Patreon/邮件订阅导语）；
- **插图本地化与段落锚定**：自动下载原图并压缩为 WebP，精准插排到对应段落后，并提供暗黑模式手绘插图护眼适配；
- **3 层自动化发布门禁**：发版前自动拦截脚注残留、缺图/断图与 Playwright 真机渲染异常。

---

## Apple Silicon 统一内存加速矩阵

流水线的纯文本提取、词汇分析与 HTML 编译器完全由 Python 3 标准库驱动。声学对齐部分深度调用 Apple 官方 `mlx-whisper`，在统一内存（Unified Memory）架构中直接协同 GPU 与 Neural Engine，无需 CUDA 容器环境，杜绝云端 API 计费与网络延迟。

| 运行硬件平台 | 音频时长 | MLX 本地对齐耗时 | 处理吞吐效率 | 云端 API 综合费用 |
| :--- | :---: | :---: | :---: | :---: |
| **Apple M5 / M5 Max (新一代统一内存)** | 1 小时专业录音 | **~1.5 分钟** | **~40 倍速实时** | **$0.00 (完全离线)** |
| **Apple M4 / M3 Max (统一内存)** | 1 小时专业录音 | **~2.2 分钟** | **~27 倍速实时** | **$0.00 (完全离线)** |
| **Apple M3 / M2 Pro** | 1 小时专业录音 | **~3.5 分钟** | **~17 倍速实时** | **$0.00 (完全离线)** |
| **Apple M1 / M2 Air** | 1 小时专业录音 | **~4.8 分钟** | **~12 倍速实时** | **$0.00 (完全离线)** |
| 云端 GPU / REST ASR API 方案 | 1 小时专业录音 | ~6–10 分钟 + 网络延迟 | ~7 倍速实时 | $0.36 – $1.20 / 本 |

---

## 系统拓扑与数据管线

```mermaid
flowchart TD
    subgraph "输入源层 (Input Ingestion)"
        A["自备 EPUB 原版书<br>(.epub)"]
        B["录音室音轨 / 神经语音<br>(.mp3 / .m4a / Edge / Kokoro)"]
    end

    subgraph "确定性流水线 (Deterministic Pipeline)"
        A --> C["EPUB 句子边界提取器<br>(extract_epub.py)"]
        B --> D["声学特征与强制对齐引擎<br>(acoustic_whisper.py / dynamic_aligner.py)"]
        C --> D
        D --> E["语言学与语境难词剖析器<br>(agy_linguistic_worker.py)"]
        E --> F["声学连续性与合规门禁<br>(quality_gate.py / test_library_acoustic_continuity.py)"]
    end

    subgraph "Apple Books 级交付成果 (Deliverables)"
        F --> G["自包含单文件交互式读物<br>(单一静态 .html 文件)"]
        G --> H["桌面与移动端浏览器<br>(零外部运行时依赖)"]
        G --> I["Audible 在线书库平台<br>(Cloudflare Edge 边缘全球分发)"]
    end

    style A fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style B fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style C fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style D fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style E fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style F fill:#ffffff,stroke:#cbd5e1,stroke-width:1px,color:#0f172a
    style G fill:#ffffff,stroke:#0284c7,stroke-width:1.5px,color:#0f172a
    style H fill:#f8fafc,stroke:#94a3b8,stroke-width:1px,color:#0f172a
    style I fill:#f8fafc,stroke:#94a3b8,stroke-width:1px,color:#0f172a
```

---

## 30 秒极速上手

仓库已内置公共版权示范用例（《孙子兵法》英译版），5 秒内即可完成完整构建：

```bash
# 1. 克隆流水线仓库
git clone https://github.com/chase-yuan/interactive-audiobook-reader-pipeline.git
cd interactive-audiobook-reader-pipeline

# 2. 构建交互式双语书（纯标准库运行，零外部依赖）
python3 universal_runner.py demo/sample.epub --text-only
```

构建完成后系统将自动唤起 Safari 浏览器展示生成的单文件交互读物。

---

## 生产级三大工作模式

### 模式 1：纯文本双语精读器 (`--text-only`)
适用于尚未配齐音频的电子书。自动完成章节划分、逐句对照、高阶词汇解析与纯键盘导航支持：

```bash
# 自动探测并输出到目标目录
python3 universal_runner.py /path/to/book.epub --text-only

# 开启多核并发加速（如 8 进程并发）：
python3 universal_runner.py /path/to/book.epub --text-only --concurrency 8 --book-dir ./my_book
```

### 模式 2：沉浸式原声点读书 (`complete`)
将 EPUB 文本与原声朗读音频（`.mp3` 或 `.m4a`）结合，通过 Apple Silicon MLX 运行单词级对齐：

```bash
# 安装 Apple Silicon 原生 MLX 声学支持
pip install -e '.[acoustic]'

# 构建完整有声点读电子书
python3 universal_runner.py --epub /path/to/book.epub --audio-dir /path/to/mp3s --book-dir ./my_book
```

### 模式 3：自主神经语音合成点读书 (Dual Neural TTS)
针对无自带商业音频的原版 EPUB，支持双轨神经语音生成：
- **Microsoft Edge HD Neural TTS**：免费高保真广播级音色（默认 `BrianMultilingualNeural`），支持流式并发加速；
- **本地 Kokoro-82M ONNX**：完全脱网离线运行，零 GPU 发热，输出自然韵律与时间对齐。

```bash
# 自动生成自然语音并编译完整交互有声书
python3 universal_runner.py /path/to/book.epub --book-dir ./my_book
```

---

## CLI 全局命令行安装

安装到本地 Python 环境，即可在终端任意路径调用 `reader-build` 核心命令：

```bash
# 基础安装（纯文本精读构建）
pip install -e .

# 完整安装（包含 Apple Silicon MLX 神经声学引擎与数字化部署工具）
pip install -e '.[acoustic,deployment]'
```

安装后即可直接运行：

```bash
reader-build /path/to/book.epub --text-only
```

---

## 资源输入结构与音轨映射规范

流水线遵循清晰的章节前缀与音频文件对应契约：

```text
my_book_sources/
  book.epub
  audio/
    00_preface.mp3
    01_chapter1.mp3
    02_chapter2.mp3
```

调度器通过数字前缀或 EPUB Spine ID 自动完成单调性对齐校验，从根本上杜绝音频断章和前后串行。

---

## 生产放行门禁与质量保障体系

本工程在合并和发布任何一本书前，必须通过由 `quality_gate.py` 和 `validate_outputs.py` 构筑的物理门禁：
- **Stage 1.5 句子级左移质检门禁**：在进入耗时的 LLM 翻译和 TTS 阶段前，前置校验断行连字符、大小写连贯性及引号配对，杜绝脏文本污染下游；
- **红队声学连续性双门禁**：内置自动化探测工具 `test_library_acoustic_continuity.py`，前置静音门禁阈值严格限制在 `4.0s` 内，句间声学黑洞严格限制在 `6.0s` 内，出厂前自动穿透全库图书杜绝声学盲区；
- **密码学 ReleaseToken**：只有当声学对齐覆盖率 ≥ 95%、无非单调时间戳、无空翻译记录时，系统才颁发基于 SHA-256 绑定的 ReleaseToken；
- **防篡改与不可伪造**：单文件 HTML 编译期强制校验 ReleaseToken，严禁未经质检通过的半成品进入生产环境；
- **全量自动化测试矩阵**：运行覆盖 270 项严苛断言的工程测试套件：

```bash
python3 -m unittest discover -v
```

---

## 代码仓库清单

- `universal_runner.py`：主运行入口 (`reader-build`)，支持纯文本、原声对齐与自主 TTS 三大模式
- `extract_epub.py`：EPUB 句子级纯净边界提取器与段落缝合解连字符引擎
- `edge_synthesizer.py`：Microsoft Edge-TTS 广播级神经语音合成与声学切片适配器
- `kokoro_synthesizer.py`：本地轻量级 82M Kokoro 神经语音合成与多线程声学合成器
- `dynamic_aligner.py`：高精度动态时间规整声学对齐器与前后词边界回溯核查器
- `html_builder.py`：Apple Books 级单文件静态 HTML 编译器
- `build_prototype.py`：交互式影子跟打与单句专注舱引擎注入编译器
- `content_profile.py`：工作模式调度器 (`text_only` vs `complete` vs `synthetic`)
- `quality_gate.py`：密码学完整性质量放行门禁与 Stage 1.5 句子完整性门禁
- `test_library_acoustic_continuity.py`：红队声学连续性自动化巡检门禁
- `validate_outputs.py`：产物不变式合规校验器
- `acoustic_whisper.py`：Apple Silicon MLX Whisper 单词级特征提取器
- `demo/sample.epub`：公版示范 EPUB
- `docs/images/`：交互流程实机演示资产
- `setup.py`：Python 包配置与全局命令安装契约
- `LICENSE`：MIT 开源协议

---

## 开源协议

本项目基于 [MIT License](LICENSE) 协议完全开源。
