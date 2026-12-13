# MineCut (`mcut`) —— AI Agent 驱动的 Minecraft 多人自动视频剪辑工具集

**MineCut** 是一个面向 **AI Agent + 多人 Minecraft Flashback 实况剪辑** 的统一命令行工具集（CLI 命令：`mcut`）与 Agent Skill 仓库，采用 **「要什么就去剪」的按需迭代闭环**（`Flashback Director MCP` 负责 3D 运镜与单镜渲染，`mcut` 负责项目初始化、无人值守启停 MC、分人语音提轨、免费本地离线 ASR、顶部玩家铭牌、声明式时间轴合成与常驻审片热刷新）。

---

## 1. 环境搭建

本工具集使用 **HMCL** 管理 Minecraft (Fabric) 实例，MCP 方案采用 **[seetch/flashback-director-mcp](https://github.com/seetch/flashback-director-mcp)**（原生自带高光扫描、世界碰撞防穿墙、5 种电影运镜预设与逐实体控制）。

> **约束提醒**：
> 1. Minecraft 与 MCP Server 必须在**同一台 Windows 电脑、同一个系统用户**下运行（不要跨 WSL / 容器），以共享 `%USERPROFILE%\.flashback-director-mcp\bridge.json`。
> 2. **许可提示**：`seetch/flashback-director-mcp` 协议为 All Rights Reserved，允许个人非商业使用；若有商业盈利需求，可换用允许免费商用的 `Jepez00/FlashbackMCP`。

### 1.1 基础工具检查

| 组件 | 最低要求 | 作用 | 检查命令 |
| --- | --- | --- | --- |
| **HMCL** | 最新稳定版 | 管理与录制包版本匹配的 Minecraft Fabric 实例 | 直接打开 HMCL 即可 |
| **Node.js** | `>= 18` | 运行 `flashback-director-mcp.mjs`（零 npm 依赖） | `node -v` |
| **FFmpeg / FFprobe** | `>= 6.1` | 供 `mcut timeline` / `mcut clip` 做拼接、转场、变速、铭牌叠加与字幕烧录 | `ffmpeg -version` |
| **Python** | `>= 3.10` | 安装并运行 `minecut`（`mcut` 命令） | `python --version` |

### 1.2 安装 `mcut` 命令行工具（推荐 `.venv` 隔离 + 全局 `mcut` 入口）与构建 Studio 前端

推荐在仓库内用独立 `.venv` 隔离所有 Python 依赖（不污染全局/conda base 环境），并仅将 `mcut` 启动命令暴露到用户 `PATH`：

```powershell
# 1. 创建独立虚拟环境并安装 MineCut + 本地 faster-whisper
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[asr-whisper]"

# 2. （可选）仅把 mcut 命令暴露到全局 PATH，不污染全局 python/pip：
New-Item -ItemType Directory -Force "$env:USERPROFILE\.minecut\bin" | Out-Null
"@echo off`r`n`"$PWD\.venv\Scripts\mcut.exe`" %*" | Set-Content -Encoding ASCII "$env:USERPROFILE\.minecut\bin\mcut.cmd"
# 将 %USERPROFILE%\.minecut\bin 加入用户环境变量 Path 后，新开终端即可在任意目录直接运行 mcut
```

如需使用网页工作台（MineCut Studio，基于 React + TypeScript + Tailwind CSS，构建产物 `src/minecut/static/` 不纳入 git 跟踪），在 `web/` 目录构建一次即可：

```powershell
pnpm --dir web install
pnpm --dir web run build
```

执行体检（同时查看生效配置与本机扫描到的 HMCL 实例列表；如需在本机生成一份全局默认模板可加 `--init-config`）：

```powershell
mcut --version
mcut doctor
```

（默认本地 ASR 模板为 `faster-whisper` / `small`；如要切换引擎或模型，直接编辑当前项目的 `config.json` 或本机全局模板中的 `asr` 字段即可。若更换为 `sherpa-onnx`，在 `.venv` 中执行 `.\.venv\Scripts\python.exe -m pip install -e ".[asr-sherpa]"` 并在 `config.json` 中设置 `"backend": "sherpa-onnx"` 与 `"modelDir"`。）

### 1.3 在 HMCL 中配置 Fabric 模组

在 HMCL 中为与你的录制包匹配的 **Minecraft (Fabric)** 实例安装以下模组（放入该实例的 `mods\` 目录，各模组选择对应当前 MC 版本的兼容发布版即可）：

| 模组 | 必需 | 来源与说明 |
| --- | --- | --- |
| **Fabric Loader** | 必须 | 在 HMCL 版本安装界面直接勾选适配当前 MC 版本的最新版 |
| **Fabric API** | 必须 | [Modrinth - Fabric API](https://modrinth.com/mod/fabric-api)（匹配当前 MC 版本） |
| **Flashback** | 必须 | [Modrinth - Flashback](https://modrinth.com/mod/flashback/versions)（匹配当前 MC 版本） |
| **Flashback Director MCP Mod** | 必须 | [GitHub Releases](https://github.com/seetch/flashback-director-mcp/releases/latest)（下载对应 MC 版本的 `.jar`） |
| **Simple Voice Chat** | 强烈建议 | 录制包开启了语音录制时安装对应 MC 兼容版，以还原语音轨 |
| **Sodium / Iris** | 可选 | 如需加载光影或加速渲染，安装对应 MC 兼容版 |

> **切模组防冲突提示**：如果你此前在 `mods\` 里放过 `flashback-mcp-*.jar`（另一个 MCP 模组），请**先移走或删除**，以免启动器按 `flashback` 前缀同时启用两个 MCP 模组。

### 1.4 下载 MCP Server 并配置 AI 客户端

1. 从 [flashback-director-mcp Releases](https://github.com/seetch/flashback-director-mcp/releases/latest) 下载单文件脚本 `flashback-director-mcp.mjs`，放入本仓库 `tools\flashback-director-mcp.mjs`（或任意固定路径）。
2. 生成对应 AI 客户端的 MCP 配置（支持 `vscode` / `claude` / `cursor` / `antigravity` / `generic`）：
   ```powershell
   node "tools\flashback-director-mcp.mjs" --print-config vscode
   ```
3. 将生成的条目合并到你的客户端配置（如 `.vscode\mcp.json` 或用户级 MCP 配置），注意**不要把 `--print-config` 留在启动参数里**。

### 1.5 项目独立 `config.json`、全自动版本匹配与游戏托管启动

MineCut **不在配置里硬编码版本号**，且每个剪辑项目都拥有一份完全独立的 **`config.json`**（修改单期项目的实例目录、内存或 ASR 模型绝不影响其他项目与公共模板）：

1. **本机全局默认模板**：`%USERPROFILE%\.minecut\config.json`（兼容仓内 `config\minecut.local.json`，模板见 [config/minecut.example.json](config/minecut.example.json)）。仅在首次搭环境时按需编辑一次默认 ASR 设置，以及填入一个你常用的 HMCL 实例路径（让自动匹配知道你的自定义 `.minecraft\versions\` 根目录在哪）。
2. **项目独立覆写文件（`mcut init` 自动生成全字段 `null` 骨架）**：在外部目录执行 `mcut init` 时，自动生成包含全部可配置项的 `<项目目录>\config.json`——**所有未覆写字段默认填 `null`（自动继承全局模板与内置默认值）**，这样人与 Agent 一眼就能看到全部可配参数，改全局默认值时未覆写项目也会自动同步。同时读取 `replays\*.zip` 内 `metadata.json` 的 Minecraft 版本号（`mc_version`），严格按实例元信息（HMCL `patches` / 客户端 JAR 内 `version.json` / `inheritsFrom`）扫描本机 HMCL 实例，优先挑选**版本精确一致且已安装 `flashback*` 模组**的实例填入本项目 `config.json -> gameDir`。
3. **生效继承优先级**：非 `null` 字段按 `项目 config.json > 本机全局模板 > 内置默认值` 合并生效；`gameDir` 为 `null` 时按 `project.json -> mc_version` 实时自动匹配。

`mcut mc` 支持由 Agent 全自动接管游戏生命周期（平时你仍用 HMCL 玩中文原环境，Agent 需要拍片导出时自动临时切环境、启游戏、完事自动关闭并完整还原）：

- 启动前自动备份并修改：
  1. `options.txt`：`lang:en_us` + `fullscreen:false`（规避 Flashback 中文启动 Bug 与全屏导出失败）
  2. `mods\`：启用所有以 `flashback` 开头的 `.jar.disabled` / `.jar.disable` 模组
  3. `config\flashback-director-mcp.json`：写入 `{"autoStart": true}`，**游戏一启动即自动开启 MCP 桥接，无需手动点击 `MCP: ON`**
- 直接解析该实例的版本元数据 JSON 与 `.minecraft\libraries` 启动游戏，等待本地 MCP Bridge 就绪后交还给 Agent。
- 导出结束后执行 `mcut mc stop`：关闭托管进程，自动还原原本语言（如 `zh_cn`）、重新禁用 `flashback*` 模组并清理 `autoStart` 配置。

运行 `mcut doctor` 可一次性查看当前生效的配置文件路径/内容、本机扫描到的全部 HMCL 实例及识别版本，并执行全量启动预检（如尚未创建全局模板可运行 `mcut doctor --init-config` 生成后直接编辑 JSON）：
```powershell
mcut doctor
```

---

## 2. 仓库结构与外部剪辑项目用法

### 2.1 MineCut 仓库结构

```text
minecut/
├── pyproject.toml                    # PEP 621 包定义与 mcut CLI 入口
├── README.md                         # 本说明文档
├── .gitignore                        # 忽略本机配置、媒体、node_modules 与 static 构建产物
├── config/
│   └── minecut.example.json          # 全局配置模板
├── web/                              # MineCut Studio 前端（Vite + React + TS + Tailwind + Lucide）
├── src/
│   └── minecut/
│       ├── cli.py                    # 统一 CLI 入口（mcut）与 doctor / install-skill
│       ├── config.py                 # 项目独立 config.json 复制、全局模板解析、MC 版本自动匹配与统一退出码
│       ├── project.py                # 外部项目幂等 init（导入/扫描/自动版本匹配）与 status
│       ├── prepare.py                # mcut prepare：一键导出全员真实 POV + 按时序本地 ASR 剧本
│       ├── launcher.py               # mcut mc：HMCL patches/inheritsFrom + @argfile 启停与还原
│       ├── voice.py                  # mcut voice：分人切片提轨 + 免费本地 ASR + script.md + ASS
│       ├── badges.py                 # mcut badge：按需传参生成并缓存顶部「头像 + 昵称」透明 PNG 铭牌
│       ├── video.py                  # mcut timeline / mcut clip：显式铭牌装配、逐句字幕导出与渲染、单镜缓存
│       └── studio.py                 # mcut studio：FastAPI + Uvicorn 持久网页工作台
├── tests/
│   └── test_minecut.py               # 自动化回归测试
└── .github/
    └── skills/
        └── mc-video-editing/
            ├── SKILL.md              # 多人 Minecraft 按需剪辑 Agent Skill
            └── references/
                └── camera-recipes.md # 电影感运镜参数配方与避坑清单
```

### 2.2 在外部目录新建并初始化剪辑项目（一条幂等 `mcut init`）

所有项目级命令（`init` / `prepare` / `status` / `doctor` / `install-skill` / `studio`）省略目录参数时**均默认操作当前工作目录 `.`**（`mcut init` 的目标目录若不存在会自动递归创建），`timeline` 系列命令省略时间轴路径时**均默认操作当前目录的 `timeline.json`**。

直接指定任意新视频目录（或切进目录后省略路径），以下两种方式完全等价：

```powershell
# 方式 1：一步递归建目录 + 移动导入录制包 + 扫描全员 + 自动匹配本机 MC 版本实例并生成 project.json
mcut init "D:\Videos\Episode01" -i "C:\Downloads\madderscientist_xxx.zip" "C:\Downloads\Steve_xxx.zip"
# （若已在项目目录内可直接省略路径：mcut init -i ...；如需保留原文件可加 --copy）

# 方式 2：先建空目录，手动把 .zip 放进 replays\，再运行一次 mcut init 生成/增量刷新 project.json
mcut init
# ...将录制包放入 replays\ 后：
mcut init

# 可选：让外部项目目录也带上 Agent Skill（或用 --global 安装到 ~/.copilot/skills）：
mcut install-skill
```

`mcut init` 会自动生成本项目独立的全字段 `null` 骨架 `config.json`（`null` 表示继承全局默认；识别到录制包时按元信息自动填入匹配的 `gameDir`），同时输出所有录制包的完整扫描摘要（录制者、同局玩家、时长、世界名、MC 版本、是否含语音），并生成标准项目布局：

```text
<你的剪辑项目目录>/
├── replays/                 # 存放各玩家的 Flashback .zip 录制包（文件名以玩家 ID 开头）
├── badges/                  # 按需传参生成的顶部「头像 + 昵称」透明 PNG 铭牌（同玩家同色自动复用）
├── voice/                   # 分人单句 WAV、voice_manifest.json、transcript.json、script.md
├── renders/                 # 预导出的全员完整真实 POV（pov_<mc_id>.mp4）与自由视角镜头（god_*.mp4）
├── outputs/                 # 各轮成片预览与最终成品（preview_v1.mp4 / final.mp4）
├── cache/
│   ├── avatars/             # 本项目提取的皮肤头像缓存
│   └── norm/                # 单镜归一化缓存（避免局部改镜时重复重编码）
├── config.json              # 本项目独立的运行配置覆写文件（未改项为 null 自动继承全局默认，按需填值不影响其他项目）
├── project.json             # 极简项目素材与玩家静态档案（mc_version / players[].names / notes）
├── timeline.json            # 纯文本声明式剪辑时间轴
├── subtitles.json           # 重映射后的逐句字幕表（每句话单独指定 color）
└── review_feedback.json     # 审片批注记录
```

### 2.3 极简 `project.json` 结构示例

`mcut init` 会自动识别 MC 版本、生成独立 `config.json` 并按元信息填入匹配的本机 HMCL 实例，同时提取包内皮肤头像并收录**所有录制者及同局未提交独立录制包的队友**。你或 Agent 只需直接打开 `project.json` 补充各位玩家的 `names` 列表（**第一项作为铭牌/字幕主显示称呼，其余项作为语音别名热词**）；文件内**不写任何分队、颜色或本机运行参数**：

```json
{
  "mc_version": "<自动识别的MC版本>",
  "players": [
    {
      "mc_id": "madderscientist",
      "uuid": "11111111-2222-3333-4444-555555555555",
      "names": ["蔽夏", "Beshar"],
      "replay_zip": "replays/madderscientist_2026-12-13.zip",
      "avatar_path": "cache/avatars/madderscientist.png",
      "pov_video": "renders/pov_madderscientist.mp4"
    },
    {
      "mc_id": "Steve",
      "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
      "names": ["阿史", "史蒂夫"],
      "replay_zip": "",
      "avatar_path": "cache/avatars/Steve.png",
      "pov_video": ""
    }
  ],
  "notes": "本次录制包含三轮分队对抗"
}
```
> 注：
> - 再次运行 `mcut init` 导入新录制包时，会无损保留已编辑好的 `project.json`（`names`、`pov_video`）和项目独立的 `config.json`（`gameDir`、`maxMemory`、`asr` 等）。
> - 没有独立录制包的同局队友（`replay_zip: ""`）在 `mcut prepare` 时自动跳过 POV 导出，但仍会参与语音热词、字幕归属与按需铭牌生成。
> - `pov_video` 会在运行 `mcut prepare` 后自动回写。

### 2.4 `mcut` 核心命令速查

| 命令 | 核心用途 | 典型命令（省略路径默认当前目录 / `timeline.json`） |
| --- | --- | --- |
| **`mcut init`** | 幂等初始化/刷新项目（目标目录不存在自动递归创建）：导入录制包、生成独立 `config.json` 并按版本匹配实例、生成 `project.json` | `mcut init [dir] [-i zip1 zip2] [--copy]` |
| **`mcut prepare`** | **一键前期准备**：导出全员真实玩家视角 POV（全开 HUD）+ 按时序本地 ASR 转录剧本 | `mcut prepare [dir]` |
| **`mcut status`** | 查看当前项目玩家档案、配置与版本匹配、游戏与常驻审片台状态 | `mcut status [dir]` |
| **`mcut doctor`** | 环境全量体检、生效配置查看与本机 HMCL 实例扫描（可选 `--init-config` 生成全局模板） | `mcut doctor [dir]` |
| **`mcut install-skill`** | 将内置 `mc-video-editing` Agent Skill 安装到外部项目或用户全局目录 | `mcut install-skill [--global]` |
| **`mcut mc`** | 按项目版本自动匹配实例、切环境、启游戏、自动开 MCP、异常回滚与结束还原 | `mcut mc start` / `mcut mc stop` / `mcut mc status` |
| **`mcut voice`** | Simple Voice Chat 分人无串音提轨 → 本地 ASR（自动注入全员 MC ID 与 `names` 热词）→ `script.md` & ASS | `mcut voice inspect "<zip>"`<br/>`mcut voice pipeline "<zip>" -o voice` |
| **`mcut badge`** | 按需传参生成「头像 + 称呼 + 彩色描边」透明 PNG 铭牌（同玩家同色自动缓存复用） | `mcut badge render --player madderscientist --color "#E53935"` |
| **`mcut timeline`** | 声明式 `timeline.json` 增删改镜头、显式 `--badge` 装配、逐句导出 `subtitles.json` 单独着色并渲染 | `mcut timeline add-shot --id s1 --view-type pov --pov-player a --in-sec 45 --out-sec 62 --badge badges\badge_a_E53935.png`<br/>`mcut timeline extract-subtitles -o subtitles.json --bind`<br/>`mcut timeline render --subtitles subtitles.json -o outputs\preview_v1.mp4` |
| **`mcut clip`** | 媒体探测与抽帧拼图视觉自检 | `mcut clip probe <mp4>` / `mcut clip contact-sheet <mp4> -o cache\sheet.png` |
| **`mcut studio`** | FastAPI + React/TS 常驻审片批注台（含 `timeline.json` 镜头轨点击联动与防丢失批注） | `mcut studio review --video outputs\preview_v1.mp4 --wait`<br/>`mcut studio wait` / `status` / `stop` |

### 2.5 免费本地 ASR 后端配置（项目 `config.json` / 全局模板的 `asr` 节）

本工具集**仅保留免费本地离线推理**（零云端 API、零费用）：

| 本地后端 (`--backend`) | 是否支持注入玩家 ID / 实际称呼热词 | 适用场景 | 安装方式 |
| --- | --- | --- | --- |
| **`faster-whisper`**（默认推荐） | ✅ `hotwords` + `initial_prompt` 双通道自动注入全员 MC ID、实际称呼、别名与 MC 词 | 本地离线 CPU (`int8`)，自动下载模型、自带标点与句内时间戳，最省心 | `pip install -e ".[asr-whisper]"` |
| **`sherpa-onnx`** | ✅ **Transducer/Zipformer** 原生 `--hotwords-file` 热词加权<br/>⚠️ SenseVoice (CTC) 官方版不支持热词 | 本地 ONNX CPU 极快，适合中文游戏口语与长素材 | `pip install -e ".[asr-sherpa]"` 并配 `asr.modelDir` |

---

## 3. 全员预导出 + 先剧本后剪辑闭环

内置 Skill（[.github/skills/mc-video-editing/SKILL.md](.github/skills/mc-video-editing/SKILL.md)）遵循高效的多人实况剪辑流：

```mermaid
flowchart LR
    U1[1. mcut init -i *.zip + 编辑 project.json<br/>自动识别 MC 版本与 HMCL 实例<br/>仅填玩家 names 称呼列表] --> P[2. mcut prepare 一键准备<br/>全员真实视角 POV 全开 HUD 导出<br/>+ 本地 faster-whisper 按时序转录]
    P --> O[3. 纵观 voice/script.md 与各视角<br/>写好剪辑大纲和脚本（分队不明则问用户）]
    O --> E[4. 实装镜头与字幕<br/>按需生成铭牌并显式 --badge 装配<br/>extract-subtitles 逐句填色后渲染]
    E --> R[5. 常驻审片批注页 mcut studio review<br/>点击镜头轨或框选片段写批注]
    R -->|提交批注：局部改镜热刷新| E
    R -->|批准定稿：自动关游戏并还原| F[outputs/final.mp4]
```

- **前期一步到位，剪辑极速切段**：`mcut prepare` 一条命令导出所有玩家的完整真实游玩视角（全开 HUD，不篡改时间/天气）并输出按时间顺序排列的完整对话脚本 `voice/script.md`，后续所有玩家视角镜头直接切片复用，只有自由视角（上帝视角）才需要回到 Flashback 规划平滑运镜。
- **铭牌与字幕全靠显式传参**：`project.json` 不耦合任何配色；铭牌用 `mcut badge render --player ... --color "#HEX"` 按需生成一次并缓存复用，装配时传 `--badge`；字幕用 `mcut timeline extract-subtitles` 导出逐句表后由 Agent 逐句填色再烧录，局部改镜走单镜缓存 `cache/norm/` 秒级刷新并自动保留已有逐句配色。

---

## 4. 调研与参考的 GitHub 生态项目

搭建 MineCut 前调研了 GitHub 上主要的 Minecraft 剪辑与 AI Video Skill 开源项目，可作为后续扩展参考：

- **[seetch/flashback-director-mcp](https://github.com/seetch/flashback-director-mcp)**：本项目选用的 Flashback MCP（支持的 MC 版本见其 Releases），核心亮点是 `director_scan_highlights`（高光扫描）、`director_check_path`（方块碰撞射线检测）、`director_create_shot`（5 种运镜预设）与 `director_configure_entities`（逐实体隐藏/换肤/静音）。
- **[Jepez00/FlashbackMCP](https://github.com/Jepez00/FlashbackMCP)**：覆盖多版本的 Flashback MCP（22 工具），亮点是明确允许免费商用。
- **[UpperMoon0/AgenticReplay](https://github.com/UpperMoon0/AgenticReplay)**：面向 ReplayMod 的 Agent 拍摄与角色演出项目，其“演员脚本 + 队列渲染”思路值得参考。
- **[greg-althoff/ffmpeg-skill-video-editing](https://github.com/greg-althoff/ffmpeg-skill-video-editing)** / **[fvckdusan/media-skills](https://github.com/fvckdusan/media-skills)**：成熟的两层 `SKILL.md` + 本地 Python/FFmpeg 工具集架构（`probe -> edit -> check -> verify`）。
- **[znyupup/ai-video-editing-skill](https://github.com/znyupup/ai-video-editing-skill)** & **[Fagan1024/smart-video-editor](https://github.com/Fagan1024/smart-video-editor)**：结合语音转文字与视觉模型审片的 Vlog 自动剪辑 Skill。
- **[ZiadAbdelkarim/beat-synced-edit](https://github.com/ZiadAbdelkarim/beat-synced-edit)**：Python + FFmpeg 的 BGM 节拍检测与自动踩点剪辑工具。
