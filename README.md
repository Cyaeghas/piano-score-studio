# 🎹 琴谱工坊 · Piano Score Studio

<p align="center">
  <a href="https://github.com/Cyaeghas/piano-score-studio/actions/workflows/ci.yml"><img src="https://github.com/Cyaeghas/piano-score-studio/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Cyaeghas/piano-score-studio/releases"><img src="https://img.shields.io/github/v/release/Cyaeghas/piano-score-studio?color=eab308&label=Release" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-0284c7.svg" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-10b981.svg" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Android-7.0%2B%20(Foldable%20Ready)-38bdf8.svg" alt="Android APK">
</p>

<p align="center">
  <b>整首流行音乐转钢琴独奏谱 · 五线谱 + 简谱 + 人体工学指法 + 同步歌词排版 · 60 FPS 瀑布流跟弹 · 声乐简谱唱名粤拼练唱与实时音准仪 · 折叠屏原生 Android 应用</b><br>
  <i>Full-Song Pop-to-Piano Sheet Music Transcriber, Vocal Solfège &amp; Jyutping Singing Studio with Real-Time Pitch Monitor, 60 FPS Waterfall Trainer &amp; Foldable Android App</i>
</p>

---

## ✨ 界面与排版预览 · Screenshots

<p align="center">
  <img src="docs/screenshots/hero_book_mode.png" width="92%" alt="琴谱工坊 宽屏/折叠屏内屏演练台预览">
</p>

<p align="center">
  <img src="docs/screenshots/vocal_studio_demo.png" width="92%" alt="v3.2 声乐练唱工作台：逐字简谱唱名、实时音准仪与换气提示">
</p>

<table>
  <tr>
    <td width="38%" align="center">
      <img src="docs/screenshots/foldable_outer_mobile.png" alt="手机与折叠屏外屏自适应布局"><br>
      <sub><b>📱 手机竖屏 / 折叠屏外屏紧凑模式</b></sub>
    </td>
    <td width="62%" align="center">
      <img src="docs/screenshots/sheet_engraving.png" alt="出版级矢量五线谱+简谱+指法+歌词排版"><br>
      <sub><b>🎼 出版级 A4 矢量大谱表 + 简谱 + 双手指法 + 同步歌词排版</b></sub>
    </td>
  </tr>
</table>

---

## 🌟 核心特性 · Key Features

### 1. 🎼 整首全曲扒谱与交响化流行钢琴独奏编配 (`v3.0`)
- **整首全曲覆盖 (`0:00` 前奏 → 尾奏)**：突破片段式扒谱限制，默认对整首歌曲（`.flac / .mp3 / .wav / .m4a / .ogg`）完成全曲智能转谱。
- **人声 + 器乐双流旋律提取**：
  - **演唱段落**：通过立体声 Mid/Side 中置掩蔽 + 人声共振峰加权（`420–3500 Hz`）+ 亚谐波抑制 Viterbi 动态规划，精准锁定主唱旋律；
  - **前奏 / 间奏 / 尾奏 / 句尾加花**：在无歌词区间自动无缝切换至全频段器乐显著度流，保留标志性钢琴、弦乐、吉他前奏与间奏挂留旋律，并在长乐句呼吸处自动生成灵动的分解和弦句尾加花（Cue Fill-in）。
- **十六分音符精度与流行色彩和声**：支持 `0.25` 拍十六分音符双横杠（Double Beams）切分律动，结合低音区（`C2–F3`）独立根音色度解码 **`maj7 / m7 / 7 / sus4`** 色彩七和弦与 **`C/E`、`G/B`、`Am7/G`、`D/F#`** 斜杠转位顺阶低音。
- **5 种段落自适应单八度伴奏织体**：自动识别 **`[前奏 mp] → [主歌 mp] → [导歌 mf] → [副歌 f] → [间奏 mf] → [尾奏 mp]`** 曲式结构，左手随情绪递进切换呼吸感半分解、主歌流动七音、导歌附点推进、副歌十六分音符浪潮琶音与流行摇滚律动，右手在副歌重拍自动叠加饱满三音柱式和声（`1/2/5`）。

### 2. 🖐️ 100% 人类可弹奏人体工学指法 & 毫秒级同步歌词
- **严格单八度手掌跨度约束**：左右手单拍最大音程严格限制在 **1 个八度（`≤ 12` 半音）** 以内，彻底杜绝反人类超八度大跳；支持一键切换 **「初学简单版 / 进阶原版」** 与 **「原调 / `1=C` 全白键版」**。
- **生物力学 Viterbi DP 指法求解器**：综合黑键大拇指惩罚、穿指（Thumb-under）/ 跨指（Cross-over）生理极限与乐句呼吸建模，自动为全曲标注右手琥珀色指法与左手深蓝色指法（含双音 `1/5` 与三音和弦 `1/2/5`）。
- **全曲时间轴 LRC 歌词逐字对齐**：内置对接开放歌词库 **LRCLIB**，上传或选择本地音乐时自动检索整首 `[mm:ss.xx]` 时间轴歌词，按音节自动细分长音并将歌词精准对齐到演唱音符下方（自动跳过前奏与间奏器乐音符）。

### 3. 🎹 60 FPS 瀑布流练琴台 & 音乐厅三角钢琴音源
- **高帧率双向联动**：五线谱小节高亮自动滚屏、顶部曲式段落胶囊一键跳转（`🎬 前奏` / `🎤 主歌` / `🔥 副歌` / `🌙 尾奏`）、60 FPS 圆角发光音块瀑布流与底部全音域触控钢琴键盘实时同步。
- **音乐厅三角钢琴合成引擎**：内置非谐波泛音列 + 琴槌击弦瞬态 + **半小节自动延音踏板（Damper Pedal）** + **立体声音乐厅卷积混响（Hall Reverb）**；在桌面/局域网模式下支持 **`🎹 纯钢琴 / 🎶 琴+原曲混音 / 🎧 仅原曲`** 实时切换跟练。
- **高效分段练习工具**：支持 **双手 / 仅右手 / 仅左手** 分练、节拍器、**全曲 / 当前段落 / 4 小节循环** 与 `0.5× – 1.25×` 无级变速。

### 4. 📱 折叠屏深度适配 & 局域网免 IP 零配置同步
- **折叠屏多形态响应式布局（适配 vivo X Fold3 等机型）**：
  - **外屏 / 常规手机竖屏**：大字号每行 2 小节紧凑排布，单手顺畅操作；
  - **内屏展开**：支持 **「左谱右琴」双页书本谱架模式** 与 **「上谱下琴」无级拖拽分屏**，利用铰链区域自然分栏，合上/展开屏幕丝滑切换不中断播放。
- **局域网免固定 IP 自动发现**：内置 UDP `5081` 广播 + 多播（`239.255.80.80`）+ WebRTC 子网并发探测，手机与电脑连接同一 Wi-Fi 或热点后点击 **「搜索电脑」** 即可自动发现曲库并一键离线同步到手机。

### 5. 📄 在线现成琴谱库 (`v3.1` 新增) + 全格式无损导入与出版级导出
- **🎼 在线现成琴谱库一键导入跟弹**：
  - **POP909 华语流行三轨精编钢琴库（909 首）**：涵盖周杰伦、陈奕迅、林俊杰、邓丽君、王菲、张学友等经典华语金曲，由专业乐手按录音室原曲人工编配（含独立 `MELODY` 主旋律轨、`BRIDGE` 前奏/间奏轨、`PIANO` 真实左手钢琴伴奏轨及斜杠转位和弦标注），导入时**自动联网匹配 LRCLIB 整首时间轴同步歌词**；
  - **古典钢琴名曲双轨原谱库（337 首）**：涵盖巴赫、贝多芬（《致爱丽丝》《月光》《悲怆》）、肖邦、莫扎特、德彪西、李斯特、舒曼、柴可夫斯基等完整双轨独奏 MIDI；
  - **世界民谣 / ABC 实时谱库**：内置《D大调卡农》《绿袖子》《斯卡布罗集市》并对接开放 **TheSession** 2 万+ ABC 曲库实时检索，同时支持直接粘贴任意网页公开 `.mid / .mxl / .musicxml / .abc` 直链一键解析。
- **内置公版示范曲开箱即用**：默认预置无版权公有领域示范编配曲 **《茉莉花 · 江南传统民歌》** 与 **《欢乐颂 Ode to Joy · 贝多芬》**，克隆或安装 APK 后零配置即可直接体验完整功能。
- **全能整首无损导入与多格式导出**：支持无损导入整首 **`.mxl`（MuseScore 压缩包）**、**`.musicxml / .xml`**、双轨 **`.mid / .midi`**、**`.abc`**、**`.pianoscore.json`** 及音频文件，并可一键导出 **多页矢量 A4 PDF 琴谱**、**MusicXML 3.1**、**Standard MIDI Format 1**（含 CC64 延音踏板轨）、**WAV 三角钢琴示范音频**与 **`.pianoscore.json` 跨端谱面包**。

### 6. 🎤 声乐练唱工作台与实时麦克风音准仪 (`v3.2` 新增)
- **双模式无缝联动（`🎹 钢琴` ⇄ `🎤 声乐`）**：顶栏一键切换钢琴演练与声乐练唱，同曲目自动双向跳转，折叠屏内/外屏与桌面端自适应排版，支持一键打印/导出声乐简谱 PDF。
- **逐字简谱 + 唱名 + 粤拼 + 课堂对照**：
  - 逐字呈现简谱数字（含高低八度圆点、`♯/♭` 变音、`~` 待听辨标记、一字多音连唱）、首调唱名（`do/re/mi/fa/sol/la/si`）、歌词、粤语歌曲 **粤拼（Jyutping）** 以及可选的 **旧谱差异对照 / 逐句发声提示 / 换气口标记 / 老师讲解录音卡片**。
  - **点字听单音**、**▶ 听谱（泛音钢琴参考音 + 逐字亮灯）**、**🎧 原唱（按精确时间戳切片并支持 `0.65×–1.0×` 变速不变调，PC/局域网自动直连无损原曲，离线模式可选本地音频）**、**🎓 课堂录音回放**、原音区/高八度对照与单句循环。
- **🎙️ 实时 YIN 麦克风音准仪**：支持电脑端 USB 麦克风/耳返与 Android 手机麦克风实时采音，按当前歌曲首调（支持曲中转调段落）实时显示唱出的 **简谱数字 + 唱名 + 音名 + 频率 + 音分偏移仪（`-50¢ ~ +50¢`）** 与 **60 FPS 音高曲线**，点谱中任意字可即时锁定金色目标音线。
- **无限扩展与离线导入**：自动扫描本机 `~/音乐/声乐练习`（或环境变量 `PIANOSCORE_VOCAL_DIR`）中的交互式声乐 `.html` 与 `.vocalscore.json`，也支持在 Android APK 内 **100% 离线导入**新声乐谱并通过局域网与钢琴曲库一并同步。

---

## 🏗️ 算法与架构流水线 · Architecture

```mermaid
flowchart LR
    A["输入音频<br>.flac / .mp3 / .wav / .m4a"] --> B["FFmpeg 立体声解码<br>Mid/Side 分离 + 降采样 HPSS"]
    B --> C["双流音高显著度矩阵<br>中置人声流 + 全频段器乐流"]
    B --> D["BPM 节拍追踪 &amp;<br>C2-F3 低音根音色度"]
    C & D --> E["24 调性识别 &amp; HMM 和弦解码<br>maj7 / m7 / 7 / sus4 + 斜杠转位"]
    E --> F["曲式段落切分 &amp; 双难度编配<br>前奏 / 主歌 / 副歌 / 间奏 / 尾奏"]
    L["LRCLIB / 本地 .lrc<br>全曲时间轴歌词"] --> G["音节时值细分 &amp;<br>生物力学 Viterbi DP 指法"]
    F --> G
    G --> H["SVG / 60FPS 瀑布流 Web &amp; PWA"]
    G --> I["原生签名 Android APK"]
    G --> J["多页 A4 PDF / MusicXML / MIDI / WAV"]
```

---

## 🚀 快速开始 · Quick Start

### 方式一：直接下载免配置安装包（推荐手机用户体验）
前往 [**GitHub Releases**](https://github.com/Cyaeghas/piano-score-studio/releases) 页面下载最新版本：
- **`PianoScore_Studio_v3.2.0.apk`**：原生签名 Android 安装包（Android 7.0+，内置钢琴+声乐双工作台、实时麦克风音准仪、在线搜谱库、离线音频/乐谱/声乐 HTML 导入、折叠屏自适应、局域网双库同步与原生 PDF 打印导出）。
- **`PianoScore_Mobile_Offline_App.html`**：单文件离线/在线双模网页版，手机或电脑浏览器双击即可直接打开练琴、练声、搜现成谱与音频转谱。

### 方式二：在电脑端源码运行（支持 FFmpeg 高精度无损整曲转谱与局域网同步）

#### 1. 环境准备
需要 **Python 3.10+** 以及系统已安装 **`ffmpeg`**（用于解码 `.flac / .mp3 / .m4a` 等任意格式音频）：

```bash
# Ubuntu / Debian
sudo apt-get update && sudo apt-get install -y ffmpeg fonts-noto-cjk

# Fedora / RHEL
sudo dnf install -y ffmpeg google-noto-sans-cjk-ttc-fonts

# macOS (Homebrew)
brew install ffmpeg
```

#### 2. 安装依赖并启动服务

```bash
git clone https://github.com/Cyaeghas/piano-score-studio.git
cd piano-score-studio

pip install -r requirements.txt
python app.py --port 5080
```

启动后在浏览器访问 `http://127.0.0.1:5080`（同一 Wi-Fi 下的手机可直接扫码访问，或在 Android APP 内点击 **「📚 曲库·同步 -> 搜索电脑」** 一键同步）。

> **提示**：服务端会自动扫描本机 `~/音乐`（或 `~/Music`，也可通过环境变量 `PIANOSCORE_MUSIC_DIR=/path/to/music` 指定）与 `~/下载` 目录中的音频文件，在顶栏 **「🌐 选歌·歌词」** 中可一键对本地无损整曲进行全曲转谱与原曲混音跟弹。

---

## 🛠️ 命令行与自定义打包 · CLI & Building APK

### 命令行一键整首转谱与全格式导出 (`cli.py`)

```bash
# 将任意整首音频转为 .pianoscore.json + 多页矢量 A4 PDF + PNG + MusicXML + MIDI + WAV
python cli.py "~/Music/my_favorite_song.flac" --out output/my_song

# 指定外部时间轴 .lrc 歌词文件进行逐字对齐转谱
python cli.py "~/Music/my_favorite_song.flac" --lyrics "~/Music/my_favorite_song.lrc" --out output/my_song
```

### 自行编译离线单文件 HTML 与签名 Android APK (`build_apk.py`)

若本机已配置 Android SDK（设置 `ANDROID_SDK_ROOT` 或安装在 `~/Android/Sdk`）与 OpenJDK 17+：

```bash
# 构建包含本机曲库的离线网页包与签名 APK（输出至 output/）
python build_apk.py

# 构建仅含公有领域示范曲的纯净发行版安装包（输出至 dist/）
python build_apk.py --clean-release
```

### 运行单元测试

```bash
python -m unittest discover -s . -p "test_*.py" -v
```

---

## 📂 项目目录结构 · Project Structure

```text
piano-score-studio/
├── app.py                     # Flask/PWA 服务端、SVG 大谱表渲染、60fps 瀑布流、声乐练唱工作台与折叠屏前端
├── vocal_library.py           # 声乐简谱/唱名/粤拼/课堂复盘解析引擎、公版声乐示范与本地声乐目录自发现
├── score_library.py           # 在线琴谱检索 (POP909/古典/ABC) 与整首 .mid/.mxl/.musicxml/.abc 无损导入引擎
├── score_catalog.json         # 轻量级公开曲谱元数据目录索引 (909 首华语流行 + 337 首古典名曲)
├── transcriber.py             # 全曲立体声 HPSS、人声/器乐双流提取、七和弦/斜杠低音解码、5种伴奏织体与 DP 指法引擎
├── exporters.py               # 多页矢量 A4 PDF/PNG 制谱、MusicXML 3.1、双轨 MIDI (含踏板)、物理建模 WAV 与 QR 生成器
├── demo_scores.py             # 内置无版权公有领域多段落示范曲（《茉莉花》、《欢乐颂》）
├── cli.py                     # 命令行批量/单曲转谱与多格式打包工具
├── build_apk.py               # 纯命令行 Android APK 编译、麦克风权限/原生桥接、D8 字节码转换与 v2/v3 签名工具
├── test_piano_score_studio.py # 自动化单元测试套件（拍数守恒、指法、移调、声乐解析导入与 API 校验）
├── requirements.txt           # Python 依赖清单
└── LICENSE                    # GNU General Public License v3.0 (GPL-3.0)
```

---

## 🌍 English Overview

**Piano Score Studio (`琴谱工坊`)** is an open-source, end-to-end **Full-Song Pop-to-Piano Transcription, Vocal Singing Practice Studio, Engraving, and Foldable Practice Suite**:

- **Full-Song Dual-Stream Transcription (`transcriber.py`)**: Converts complete stereo songs (`0:00` Intro → Outro) into playable solo piano arrangements in two difficulties (*Easy* & *Original*) and two key modes (*Original Key* & *1=C White-Key*). Combines Mid/Side vocal formant salience with full-stereo instrumental salience (capturing intros, interludes, and phrase-end fills), 16th-note rhythmic resolution, `maj7/m7/7/sus4` + slash-bass harmony (`C/E`, `G/B`, `Am7/G`), and 5 section-aware left-hand accompaniment textures strictly within a 1-octave hand span.
- **Vocal Practice Studio & Real-Time YIN Pitch Monitor (`vocal_library.py` & `app.py`)**: Per-character numbered Jianpu, movable-do Solfège, optional Cantonese Jyutping, pitch-diff comparison, breath markers, coaching cues, per-phrase audio slicing (`0.65×–1.0×`), live microphone YIN pitch tracking with target-note guide line, and offline HTML/JSON vocal sheet importing.
- **Grand Staff + Jianpu + Ergonomic DP Fingering + Synced Lyrics (`exporters.py` & `app.py`)**: Solves biomechanical right/left-hand fingerings via Viterbi Dynamic Programming, auto-fetches millisecond-synced `[mm:ss.xx]` `.lrc` lyrics via the open **LRCLIB** API, and engraves multi-page vector A4 PDFs, MusicXML 3.1, Standard MIDI Format 1 (with CC64 sustain pedal), and WAV audio.
- **Interactive 60 FPS Waterfall & Foldable Android App (`build_apk.py`)**: Features a Concert Grand Piano WebAudio synthesizer with sustain pedal & hall reverb, adaptive foldable layouts (tested for **vivo X Fold3** inner book mode & outer cover screen), and zero-config UDP/WebRTC LAN device auto-discovery syncing both piano & vocal libraries. Ships out-of-the-box with public-domain demo arrangements (*Jasmine Flower 《茉莉花》* and Beethoven's *Ode to Joy 《欢乐颂》*).

---

## 📜 开源协议与版权说明 · License & Copyright Notice

本项目采用 [**GNU General Public License v3.0 (GPL-3.0)**](LICENSE) 协议开源。

- 仓库内置示范曲谱（中国传统民歌《茉莉花》、贝多芬《欢乐颂》）均属于**公有领域（Public Domain）**作品，不含任何受版权保护的商业录音或商业歌词。
- 本软件提供的音频信号处理与自动记谱算法仅供个人学习、钢琴练习与音乐教育研究使用；用户在导入本地音频或使用在线接口检索试听与歌词时，请遵守所在地区的相关版权法律法规。
