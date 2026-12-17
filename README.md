# MineCut · 多人 Minecraft 实况剪辑

MineCut 把一局游戏的多份 Flashback 录像放到同一条时间线上。先为**每个有录像的玩家**准备全长高清母版，再从母版生成轻量代理。Agent 用代理找动作和反应，用高清素材出片。只有需要补拍全景时才回到游戏。

**第一次使用**看[安装](#安装)和[新建项目](#新建项目)。**已经有项目**先在项目根目录运行 `mcut status`。**给 Agent** 用可独立安装的 [SKILL.md](.github/skills/mc-video-editing/SKILL.md)，具体运镜参数见[自由视角配方](.github/skills/mc-video-editing/references/camera-recipes.md)。

| 要做的事 | 从这里开始 | 完成标志 |
| --- | --- | --- |
| 只有一份试音录像，想测导出 | [原生第一人称](#原生第一人称)，加 `--skip-asr` | 对比过实际 MP4 和代理，能离线复用；不必剪片 |
| 四人实况 | [准备全员素材](#准备全员素材) → [同步与选镜](#同步与选镜) | 每份独立录像都有母版和代理，同一动作在各行对齐 |
| 要交代全场局势 | [补拍上帝视角](#补拍上帝视角) | 无游戏 HUD，有玩家头顶名字和同步原声 |
| 要建模、做角色动画或片头 | [方块建模和动画](#方块建模和动画) | 有可编辑工程、模型、预览或动画素材 |
| 已有分镜或批注 | [分镜与字幕](#分镜与字幕) → [预览与审片](#预览与审片) | 可定位到具体版本、镜头和台词，确认后从母版渲染 |

> **玩家 POV 只用原生 Spectate**。Flashback Director 0.2.0 能开回放、运镜和导出，但不能直接进入 Spectate。由获授权的 Agent 或操作者在 Flashback 界面选择玩家并导出。`mcut prepare` 只导入或复用已确认的原生视角，不启动游戏，缺少任一录制者的素材就停止。

## 安装

以下命令用 Windows PowerShell。**工具仓库**放源码和 Skill；**外部项目目录**放一集的所有素材、缓存、批注和输出。不同集不要共用一个项目目录。

### 在工具仓库执行一次

需要 Python 3.10+、FFmpeg 和 FFprobe（建议 6.1+，含 `libx264`、`drawtext` 和 ASS 字幕支持）。构建 Studio 还需要 Node.js 和 pnpm。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[asr-whisper]"
$env:Path = "$PWD\.venv\Scripts;$env:Path"
ffmpeg -version
ffprobe -version
mcut --version

# 使用网页审片时构建；前端产物不随仓库分发
pnpm --dir web install
pnpm --dir web run build
```

上面的 `Path` 只对当前终端有效。新终端或 Agent 进程也要能找到 `mcut`：可直接用仓库内 `.venv\Scripts\mcut.exe` 的绝对路径，或创建只转发 `mcut` 的用户入口。升级已有安装时重跑可编辑安装和前端构建，不必重建虚拟环境。

- **只测导出**：将安装命令中的 `".[asr-whisper]"` 改为 `.`，准备时加 `--skip-asr`。
- **本地转录**：默认 `faster-whisper` / `small` / 中文 / CPU int8，第一次使用可能下载模型。备选 `".[asr-sherpa]"` 需设置 `asr.backend: sherpa-onnx` 和 `asr.modelDir`；热词支持取决于模型。推理在本地进行。
- **本机默认配置**：`mcut doctor --init-config` 可创建 `%USERPROFILE%\.minecut\config.json`，参考[配置示例](config/minecut.example.json)。项目 `config.json` 非 `null` 项优先于本机配置，再回退到内置默认值。FFmpeg 不在 PATH 时设置 `ffmpegPath`、`ffprobePath`。

### 游戏和 Director

已有合格母版时，复用、同步、预览和渲染不需要启动 Minecraft。需要导出时，在 HMCL 准备与录制版本匹配的 Fabric 实例，使用兼容的 [Fabric API](https://modrinth.com/mod/fabric-api)、[Flashback](https://modrinth.com/mod/flashback/versions) 和 [Flashback Director MCP](https://github.com/seetch/flashback-director-mcp/releases/latest)。需要还原模组语音时确认 Simple Voice Chat 及录像中的语音数据可用。录制新素材前检查 **Record First Person**，需要流畅转头时检查 **First-person Updates**。旧包缺少的数据不能靠导出开关补录。

`mcut mc` 使用本机 Director 桥检查游戏状态。若要让 Agent 调用 `director_*` 工具，另从 Director 发布页取得与模组匹配的 `flashback-director-mcp.mjs`（不随本仓库分发），放在固定路径，用 Node.js 18+ 生成客户端配置：

```powershell
node .\tools\flashback-director-mcp.mjs --print-config vscode
```

把输出合并到客户端 MCP 配置，不要把 `--print-config` 留在启动参数中。游戏和 MCP Server 在同一 Windows 用户下运行，勿隔着 WSL 或容器。使用或分发第三方组件前核对相应版本的许可，尤其是商业用途。

## 新建项目

```powershell
mcut init "D:\Videos\Ep01" -i "D:\Inbox\Steve_match.zip" "D:\Inbox\Alex_match.zip" --copy
Set-Location -LiteralPath "D:\Videos\Ep01"
mcut install-skill
mcut doctor
mcut status
```

**省略 `--copy` 会移动原包。** 也可以先把 ZIP 放进项目 `replays\`，再在项目根目录运行 `mcut init` 扫描。普通刷新保留已编辑的称呼和配置；`init --force` 会重置项目、配置和时间轴，不用于续作。

`install-skill` 把 Skill 和参考文件复制到项目 `.github\skills\mc-video-editing`，也可用 `--global` 安装到当前用户。仓库更新不会自动更新副本；先备份自定义内容，再在目标项目运行 `mcut install-skill --force` 覆盖。

开始导出之前核对：

1. `project.json` 的 `mc_version`、`players[].mc_id`、`uuid` 和 `replay_zip`。若扫描报告 `owner_unresolved`，先核实归属，不拿日期当玩家名。`names[0]` 是显示名，其余为别名热词。队伍和颜色放在分镜中。
2. **按录像数，而不是人数排队**。四人但只有三份独立录像时，第四人仍可有台词、颜色和称呼，不能为他虚构 POV 或独立原声。
3. `mcut status` 的 `game_dir` 是否与录像版本匹配。自动匹配错时改项目 `config.json` 的 `gameDir`。启动前可用 `mcut mc start --dry-run` 预检。

**四人三包示例**：Steve、Alex、Kai 交了 ZIP，Lin 没交。先在 `project.json` 的 `players` 里找 Lin，已识别就补称呼，不要重复建档。未识别时用 `mcut voice inspect replays\Steve_match.zip` 查说话人的 UUID，核实归属后再补一项（下方 UUID 是占位符）。若没有对应的声音数据，仅建档不能生成台词。

```json
{"mc_id":"Lin","uuid":"<核实后的说话人 UUID>","names":["小林","林哥"],"replay_zip":"","pov_video":""}
```

命令和分镜的 `pov`、`audio`、`teams`、`colors` 用 **MC ID**，不用中文称呼。Lin 可放进 `teams: {red: [Steve, Lin], blue: [Alex, Kai]}` 为台词着色，但不能写 `pov: Lin` 或 `audio: Lin`。

## 准备全员素材

### 原生第一人称

运行 `mcut mc status` 检查是否已有托管实例，需要时 `mcut mc start`。MineCut 临时切换语言和窗口模式、启用 Flashback 本体与 Director、设置桥自动启动。默认不启用已禁用的 Extras 或其他 MCP，也不替你禁用原本启用的模组。不要在托管期间修改要长期保存的游戏设置。

**每份录像只导出一次高清画面**，以下以 Steve 为例：

1. 在 Flashback 打开 `replays\Steve_match.zip`，选没有相机轨的独立场景。确保玩家未被隐藏。暂停并找到 **Player List 首次出现 Steve** 的 tick，记为 `T`。按 `I` 标记入点，再点 Steve 的 **Spectate**。
2. 看见玩家视角后不要倒回片头。保持 **播放头 = 导出起点 = T**，终点为录像总 tick。选 1920×1080、60 fps、MP4，开启录音与立体声，`No GUI` 不勾。按下表检查 Visuals。
3. 在另存为窗口输入项目内的完整路径，例如 `D:\Videos\Ep01\renders\spectate_tick2_Steve.mp4`。`--spectate Steve=2` **只认**项目内的 `renders\spectate_tick2_Steve.mp4`，不会搜索游戏默认导出目录。用下面的命令核实**导出的文件**，不要只看编辑器或导出成功弹窗。

```powershell
mcut clip probe renders\spectate_tick2_Steve.mp4
mcut clip contact-sheet renders\spectate_tick2_Steve.mp4 -o cache\Steve_raw.png --cols 4 --rows 3
# 示例检查第 4–10 秒；按实际有声时段调整起点和时长
ffmpeg -hide_banner -nostdin -ss 4 -t 6 -i renders\spectate_tick2_Steve.mp4 -map 0:a:0 -af "astats=measure_perchannel=none:measure_overall=Peak_level+RMS_level+Number_of_samples" -f null -
```

打开拼图，检查走动、转头、手部、快捷栏和比赛中的右侧计分板。长录像另抽关键时刻。音频检测看最后一组结果：样本数为正、峰值与 RMS 有限说明该段非静音；`-inf` 表示数字静音，先确认所选时段。不能据此判断人声是否齐全或同步，需要试听。容器、时长、帧率都正确也可能是固定机位。

| 导出时检查 | 玩家 POV | 上帝视角 |
| --- | --- | --- |
| 相机 | 旁观录制者，禁用相机轨 | 退出旁观，自由相机，独立 Scene |
| Chat / Boss Bar / Title Text / Scoreboard / Action Bar / Hotbar | 全开；计分板在右侧，Boss Bar 在顶部 | **逐项关闭**，不要以隐藏全部玩家代替 |
| Render Entities / Players / Nametags | 开，尊重游戏原有可见性 | **全开，保留人物头顶名字** |
| 声音、时间、天气 | 保留同步游戏声与语音，不改昼夜天气 | 同左，不加音效 |
| 后期 | 按分镜加视角铭牌、对白字幕 | 全景保留场内名字，落肩可用 `land_on` 预告接手者。对白字幕按说话人显示 |

**一次实测为何值得记住**：在 MC 26.3 / Flashback 0.50.0 / Director 0.2.0 的一份 457 tick 录像中，tick 0 没有玩家，tick 2 才能旁观。从 0 导出得到 22.85 秒的固定镜头；暂停在 2、标入点再旁观，导出 2–457 才保留了真实第一人称。**2 不是通用起点**。20 ticks 为一秒，22.75 秒的原始导出经 MineCut 在开头补 0.1 秒首帧与静音，对齐为 22.85 秒、1371 帧。补的是时间，不是还原缺失动作。

### 批量导入与复用

看过每份文件再传 `--spectate ID=T`。以下沿用四人三包示例，第四人 Lin 有独立录像时再追加他的参数。实际 ID、起点和主包路径按本局替换。优先选从开局录到结束、能听全队的包作为 `--voice-replay`，它同时决定同步基准；晚录包可能漏掉开局对白。参数表示你已验收原始 MP4，**不会自动识别画面里的玩家或 HUD**。

```powershell
mcut prepare --spectate Steve=2 --spectate Alex=0 --spectate Kai=3 --voice-replay replays\Steve_match.zip
mcut status
```

检查 `pov_exports` 中每位录制者的 `camera: spectate`、`start_tick` 和 `duration_sec`，`status` 中的 `has_pov`、`has_proxy`。保留原始导出、母版及 `.minecut.json` 记录。`project.json` 的 `pov_video` 指向母版，剪辑不用猜文件名。

| 需要 | 命令或处理 |
| --- | --- |
| 首次仅测 Steve 的单包项目 | `mcut prepare --spectate Steve=2 --skip-asr` |
| 已导入，补代理或验证缓存 | `mcut prepare --skip-asr`；命中时母版和代理均为 `skipped: true` |
| 仅补转录 | `mcut prepare --skip-pov --voice-replay replays\Steve_match.zip`；用一份能听全队的包，不混合重复语音 |
| 旧项目仍引用 `pov_<ID>.mp4` | 旧跟随镜头可能周期性抖动，已停止使用。重新导出并导入原生视角，再从分镜重新构建或手动替换旧镜头和音轨，不要仅改文件名 |
| 录制包或原始视频变过 | 先备份，核实录制者、入点和新文件，重新导出或确认后再传 `--spectate`。`prepare --force` 只强制重建代理和转录 |

母版在 `renders\native_<ID>.mp4`，全长代理在 `renders\proxy\`（最大 640×360、15 fps）。非零入点对齐会重编码并占用额外空间。缺有效代理时看板和预览可回退母版。完成本轮导出后运行 `mcut mc stop`，恢复托管前的 `options.txt`、临时模组与 Director 配置。后面可离线剪辑。

## 同步与选镜

```powershell
mcut sync
# 仅在共同事件证实 Alex 晚录 8 秒时执行：mcut sync --offset Alex=8
mcut analyze
mcut inspect --at 01:03 --before 2 --after 2 --step 1
```

逐条检查结果。`sync.json` 的 `reference` 是基准；`unresolved` 非空时先停下来。自动同步依赖同一说话人的共同、唯一、非静音 PCM 包。没有共同语音时，分别从各母版找共同事件，不能把未知偏移写成 0。手动偏移可重复传入；`sync --force` 会丢弃旧手动校准。换包或换主时钟后重做同步和分镜。

| 时间 | 用在哪里 | 例子 |
| --- | --- | --- |
| 全局时间 | 主包、台词、事件、看板、分镜 `from/to` | 主包 63 秒发生倒计时 |
| 本地素材时间 | 单包回放、FFmpeg、旧式 `--in-sec` | Alex 晚开录 8 秒，同一帧在 Alex 第 55 秒，即 1100 tick |
| 成片时间 | `preview --from/--to`、`split --at`、审片 | 重播可让同一源画面出现两次，用镜头 ID 区分 |

**全局秒 = 本地秒 + 偏移**。原生导入已补过 `T`，不再扣一次。开头和末尾各核一次；若误差随时间变化，单一偏移不适用，分段人工校正。

阅读 `voice\script.md`，对照 `events.json`。`analyze` 会综合台词密度、响度、画面变化和可选事件，排序只用于寻找候选。没有有效语音片段时不加载 ASR；只有试音时按时间查看，别编造对白。

```powershell
# 用本局实际返回的事件、台词 ID
mcut inspect --event E001
mcut inspect --utterance u0023 --before 4 --after 3
mcut inspect --from 01:02 --to 01:04 --step 0.25 --players Steve Alex --hd
```

打开返回的 PNG：每行一人、每列同一全局时刻。`NO FOOTAGE` 表示该时刻不在素材范围内。每行最多 12 帧、整张最多 120 格。`--hd` 改用高清源，**看板格子仍是缩略图**，读小字应另抽原尺寸帧。先写明大纲、各轮分队和每个镜头目的，再做分镜。

## 补拍上帝视角

只在玩家视角交代不清空间关系时补拍。用包含现场的录像，以该包的本地 tick 导出。使用[自由视角配方](.github/skills/mc-video-editing/references/camera-recipes.md)中的 Director 参数：退出 Spectate，关闭六项游戏 HUD，保留实体、玩家、头顶名牌和正常原声。不要依赖全局 `No GUI`，以免连名字一起关掉。检查首、中、尾和最终 MP4，再恢复原来的 Visuals 和实体设置。

例如全局 63–66 秒，在晚录 8 秒的 Alex 包中导出 1100–1160 tick。写 `{id: wide, file: renders/god_wide.mp4, origin: 63, from: 63.5, to: 66}`，从该文件第 0.5 秒开始播放。`origin` 表示文件首帧的全局秒数，省略时沿用从文件开头读的行为。

### 从 A 的肩后飞到 B

从 [实拍运镜样例](.github/skills/mc-video-editing/references/routes.yaml) 选一条轨迹，按本局替换玩家、时间与机位。首尾 `behind` 跟随玩家姿态，中段用 `eye` 与 `look_at` 拍到两人交接的动作。编排、采集环境与调参见[自由视角配方](.github/skills/mc-video-editing/references/camera-recipes.md)。

```powershell
mcut camera plan routes.yaml
mcut camera shoot cache/cameras.json pass
```

在 `edit.yaml` 中写 `{id: handoff, camera: pass}`，自动取已拍的文件、预留时间、离肩与落肩玩家。顶层 `camera_plan` 默认 `cache/cameras.json`。给接手玩家指定阶段颜色，落肩和下一镜使用相同的 `badge_position`。剪入点和出点可用 `from/to` 在动作区间内微调。末端裁短时取消提前亮出的铭牌。

```powershell
mcut timeline build edit.yaml
mcut preview --shot handoff --context 2 -o outputs/pass.mp4
mcut inspect --shot handoff --motion --video outputs/pass.mp4
```

看四行图分别检查切出、全程站位、最后 1.2 秒和切入。需要同时看多路时用 `quad` 展开四个同步视角，`enter` 与 `exit` 指向前后的全屏玩家。相邻直切的同场景镜头写同一个 `letterbox: 2.39`，黑边在慢放段只开合一次。具体分镜见[多人比赛剪辑](.github/skills/mc-video-editing/references/cinematic-edit.md)。

## 方块建模和动画

`mcut anim` 在独立素材目录或已有项目中运行。用 Blender 的后台 EEVEE 渲染，可单独制作模型、生成角色表演或给实况做插镜。实测环境为 Blender 5.3.1。Windows 自动查找标准安装目录，其他位置可在 `config.json` 设置 `"blenderPath": "D:/Tools/Blender/blender.exe"`。MCprep 可用于在 Blender 界面继续编辑，命令行制作使用内置方块和关节。

```powershell
mcut anim doctor
mcut anim list
mcut anim init hello --action wave --seconds 2
mcut anim build hello
mcut anim preview hello
mcut anim render hello --fps 60
```

| 想做的内容 | 起点 |
| --- | --- |
| 旋转奖杯 | `mcut anim init cup --template trophy` |
| 自定义方块道具 | `mcut anim init lamp --template block`，编辑 `animations/lamp.json` 后 `mcut anim check lamp` |
| 使用自己的皮肤 | `mcut anim init host --skin skins/host.png --action shocked_turn`。三像素手臂加 `--slim` |
| 复用本局玩家 | `mcut anim init cheer --player 玩家ID --action celebrate`，依次找 `skins/<ID>.png` 和录像内的皮肤地址 |
| 竖屏、透明图层 | 源文件设 `"background": "transparent"`，执行 `mcut anim render hello --size 1080x1920`，使用 `frames_dir` 中的 RGBA PNG |

`build` 生成可编辑的 `scene.blend`、带动作的 `model.glb` 和四视图。`preview` 默认 640×360、15 fps，`render` 默认 1920×1080、30 fps。打开命令返回的 `sheet` 检查拼接和动作，`video` 是无声 MP4。每个版本保存在 `renders/animations/<id>/` 下，场景及贴图相同时复用缓存。编辑 JSON 后再运行对应命令，`--force` 会另存新版。

在分镜中用 `animation` 引用 `render` 实际返回的 MP4 路径。独立片头省略 `from/to`，使用整段文件及其自带声音，跳过实况字幕。同步插镜写全局起止时间，原声与字幕按该段实况映射，视频从文件开头读取。

```yaml
scenes:
  - id: awards
    shots:
      - {id: opening, animation: renders/animations/cup/render-示例/clip.mp4}
      - {id: cheer, animation: renders/animations/cheer/render-示例/clip.mp4, from: 60, to: 62, audio: Steve}
```

Agent 可直接读 [建模技能](.github/skills/minecut-modeling/SKILL.md) 和 [场景格式、开盖动画与手持道具示例](.github/skills/minecut-modeling/references/scene.md)。新机器上，将仓库的 `.github/skills/minecut-modeling` 复制到用户 `~/.codex/skills/`，重启会话后可用 `$minecut-modeling`。

## 分镜与字幕

在项目根目录创建 `edit.yaml`（也接受 JSON）。下例只依赖 Steve、Alex 两份同步母版，二者都要覆盖全局 60–66 秒。没有台词也可用秒数编排。

```yaml
title: 谁先按下按钮
palette: {red: "#E53935", blue: "#1E88E5"}
phases:
  r1:
    teams: {red: [Steve], blue: [Alex]}
  r2:
    colors: {Steve: "#1E88E5", Alex: "#E53935"}
scenes:
  - id: button
    phase: r1
    audio: Steve
    shots:
      - {id: setup, pov: Steve, from: 60, to: 63}
      - {id: reaction, pov: Alex, from: 63, to: 66, note: 保留反应}
```

- 一镜只选 `pov`、`file`、`camera`、`quad` 或 `animation`。已有上帝视角时可把第二镜替换为 `{id: wide, file: renders/god_wide.mp4, from: 63, to: 66}`。局部原生 POV 用 `file`、`origin` 和 `player`。
- 可用 `from: u0023.start-1`、`to: u0023.end+2` 锚定真实台词。变速用 `speed: 0.8`。换队时在场景或单镜指定 `phase: r2`。颜色值加引号，给每位出镜玩家和说话人配色。
- 默认 `audio: pov` 用当前画面自带的声音。可在全片、场景或单镜指定 `audio: Steve` 贯穿换人过程，或用 `audio: {file: work/mix.wav, origin: 0}` 替换整条声音。独立动画只使用本镜声音设置。
- `mcut voice report` 对比各人的原始分轨活跃时长、电平和台词数。加 `--timeline timeline.json --find 旧称呼` 查原始台词在镜头中的位置。独立预混片段会列在 `unmapped_shots` 中，需按用声表或实际音频复核。
- 顶层 `subtitle_overrides: {u0023: {text: "这里很安全！"}}` 校对全部出现位置；单镜同名字段只影响该次出现，可用 `color: "#FFD600"` 或 `hidden: true`。字幕颜色按说话人而不是观看者确定。

```powershell
mcut timeline build edit.yaml
mcut timeline check
```

检查 `missing_color_count` 和警告；`build` 写入 `timeline.json` 和重映射后的 `subtitles.json`。以分镜为编辑源时，改分镜再编译。首次覆盖非空手工时间轴需 `--replace`，先核对备份。

## 预览与审片

```powershell
mcut preview --shot reaction --context 2 -o outputs\cut_v1.mp4
mcut inspect --shot reaction --cut-points --video outputs\cut_v1.mp4
mcut preview -o outputs\preview_v1.mp4
mcut studio review --video outputs\preview_v1.mp4 --title "v1 粗剪" --wait --timeout 1800
```

可用 `mcut preview --scene button` 或 `mcut preview --from 00:02 --to 00:05` 局部重看。局部预览不支持 BGM 或外部 ASS。`studio review` 自动启动或复用本机服务，刷新已有页面或打开浏览器。未打开时在另一终端用 `mcut studio status` 查看 `url`。每轮换新文件名，保留旧视频和 `.mp4.review.json`；Studio 自动查找上一轮已提交反馈作对比，无需手动关联 v1。

提交后，项目根目录 `review_feedback.json` 保存本次结果，`cache\studio\` 按版本归档。下面是**节选**：先匹配版本和镜头，再把字幕修改写回 `reaction` 的 `subtitle_overrides`，避免误改同一句的重播。`start_sec/end_sec` 是该版视频时间，不是 `from/to`。覆盖规则仅支持文本、颜色和隐藏；说话人或时间戳应在转录数据中核实修正，再重建。

```json
{"decision":"revise","preview_id":"<版本 ID>","annotations":[
  {"action":"subtitle","shot_id":"reaction","source_id":"u0023","start_sec":3.2,"end_sec":4.1,"text":"我按了！"}
]}
```

| 审片结果 | 下一步 |
| --- | --- |
| `revise` | 读取 `review_feedback.json`，按 `preview_id`、`shot_id`、字幕 `source_id` 回到分镜，修改、重编、复查后推送 `preview_v2.mp4` |
| 等待超时（退出码 3） | `mcut studio wait --timeout 1800` 继续等，不视为通过 |
| `approve` | 执行下面的高清渲染，不把代理预览改名交付 |

```powershell
mcut timeline render -o outputs\final.mp4
mcut clip probe outputs\final.mp4
mcut clip contact-sheet outputs\final.mp4 -o cache\final.png
mcut studio stop
```

确认输出的分辨率、帧率、时长、音轨，抽听对白并查看画面和切点。若仍有本次托管的游戏，执行 `mcut mc stop`。

## 续作与排错

| 现象 | 优先检查 |
| --- | --- |
| 回放进不去、启动失败 | 版本、窗口化、启动日志；曾遇到 Extras 1.3.3 与 Flashback 0.50.0 冲突。不要批量启用所有同前缀模组 |
| 能看见自己的模型，镜头不动 | 可能已丢失旁观。查入点、当前播放头、相机轨，重新 Spectate 后直接导出 |
| 镜头抖动或没有手、快捷栏 | 播放一小段连续画面，不只看每秒抽帧。核对原生旁观、第一人称数据和 Hotbar，不用头部跟随 |
| 计分板或名字消失 | 区分右侧 Scoreboard、上方 Boss Bar、世界内 Nametags 和后期铭牌；检查上个场景的隐藏设置 |
| 字幕或声音错位 | 查主包、偏移正负、入点是否重复扣除、时间轴是否已重建、批注对应的版本 |
| 缓存不能复用 | 先检查原始文件、录制包、参数、旁边的 `.minecut.json`，不要先删缓存或强制覆盖 |

旧项目可以继续直接编辑时间轴，以下为**独立用法**，不会回写 YAML。`trim` 按素材秒调整，`split` 按成片时间切开。直接改后再 `build` 会覆盖修改。

```powershell
mcut timeline switch-pov --id reaction --player Steve
mcut timeline trim --id reaction --start-delta -0.2
mcut timeline split --id reaction --at 00:04 --as tail
mcut timeline move --id tail --after setup
mcut timeline duplicate --id setup --as reprise
```

底层命令还有 `mcut badge render`、`mcut timeline add-shot` / `replace-shot`、`mcut timeline extract-subtitles -o subtitles.json --bind`、`mcut voice inspect` / `extract` / `transcribe` / `pipeline`，详细参数用各子命令的 `--help`。命令退出码：0 成功，1 失败或同步未完成，2 参数错误，3 超时，4 用户中断。
