---
name: mc-video-editing
description: 用 MineCut (mcut) 和 Flashback Director 剪辑 Minecraft 多人实况。适用于 ZIP 回放、原生 Spectate 第一人称导出与排错、四人同步看板、语音转录、上帝视角运镜与 HUD 设置、分镜、彩色字幕和 Studio 审片。
---

# MineCut：先看懂整局，再决定切镜

在用户指定的**外部剪辑项目根目录**运行 `mcut`，不要把媒体、缓存或审片输出写进工具仓库。示例 ID、文件名、tick 和时间点必须换成本局实值。先确认用户要**测导出**、**剪初版**还是**按批注修改**，到约定阶段就停。

## 从哪一步接手

| 当前情况 | 动作 |
| --- | --- |
| 新项目 | `mcut init -i "D:\Inbox\Steve_match.zip" "D:\Inbox\Alex_match.zip" --copy`。不加 `--copy` 会移动原件。已有 `replays\` 则用 `mcut init` 扫描 |
| 已有项目 | 先 `mcut status`，读 `project.json`、`timeline.json`、已有分镜和反馈。不要用 `init --force`、不要盲目重导 |
| 仅测导出、无剧情或只有试音 | 完成第 1 节，单人入点为 2 的示例：`mcut prepare --spectate Steve=2 --skip-asr`。交付母版、代理、验收帧和已知限制，不写剧情、不发起审片 |
| 已有全员原生母版 | `mcut prepare --skip-asr` 核对缓存；若需转录，去掉 `--skip-asr`，保留本局指定的 `--voice-replay` |
| 已有批注 | 跳到第 5 节，先对应审片版本，别用当前时间轴解释旧视频 |
| 需要角色表演、道具或片头 | 运行 `mcut anim list`，用 `minecut-modeling` 技能建模。`mcut anim build <id>` 检查四视图，`preview` 预览动作，`render` 输出成片素材 |

命令逐条执行，检查退出码和 JSON。环境问题先 `mcut doctor`，参数用 `mcut <子命令> --help`。本次启动的游戏导出完即 `mcut mc stop`，任务中断也要确认是否仍在导出，别关闭用户自己的实例。

**独立使用自检**：`mcut init` 不传目录就在当前目录创建项目。找不到命令时用工具仓库 `.venv\Scripts\mcut.exe` 的绝对路径。项目 `config.json` 中 `gameDir` 指向匹配的实例，`ffmpegPath` / `ffprobePath` 指向可执行文件，`null` 继承默认。Studio 前端需预先在工具仓库构建（`pnpm --dir web install` 后 `pnpm --dir web run build`），不要在素材目录安装。

## 1. 所有录制者先取全长原生 POV

核实 `mc_version`、`game_dir`、每位录制者的 `mc_id`、`uuid`、`replay_zip`。`owner_unresolved` 先问清归属。`names[0]` 为显示名，其余为 ASR 别名；不写死分队和颜色。四人局只有三包就只做三路，第四人仍可有台词。每包记一行：**ID｜文件｜首次可旁观 tick｜原始 MP4｜画面/声音验收｜母版｜代理**。

第四人 Lin 先查 `project.json` 的 `players`，已识别就补 `names`。缺记录时用 `mcut voice inspect replays\Steve_match.zip` 核实说话人 UUID 与身份，再补 `{"mc_id":"Lin","uuid":"<实际 UUID>","names":["小林"],"replay_zip":"","pov_video":""}`。玩家引用一律用 `mc_id`，例如 `teams: {red: [Steve, Lin], blue: [Alex, Kai]}`。无录像者不能作为 `pov` 或 `audio` 来源。

### 旁观与上帝视角不要混用

| 项目 | 玩家 POV | 上帝视角 |
| --- | --- | --- |
| 取景 | 原生 Spectate 录制者，无相机关键帧 | 退出 Spectate，独立自由相机 Scene |
| 导出时的游戏 HUD | 开 Chat、Boss Bar、Title Text、**Scoreboard**、Action Bar、Hotbar | 六项全关，检查无准星、快捷栏、计分板、倒计时和聊天 |
| 世界内玩家头顶名牌 | 保留原有可见性 | **保留**，Render Entities / Players / Nametags 都开 |
| 同步声音 | 游戏声和玩家语音 | 同样保留，不加音效、不额外静音 |
| 后期合成 | 加当前 POV 的头像铭牌，按说话人上字幕 | 不加 POV 铭牌；对白字幕仍按分镜处理 |

**右侧 Scoreboard ≠ 上方 Boss Bar ≠ 头顶 Nametags ≠ 后期头像铭牌**。不用全局隐藏 GUI 代替逐项设置。换包或换机位重新核对 Visuals、实体隐藏和空间音源；新 Scene 不等于全局设置已重置。

### 每包只从游戏导出一次高清视频

1. `mcut mc status`，必要时 `mcut mc start`，确认窗口化、版本匹配。使用已配置的 Flashback 和 Director，不新增模组。回放加载失败先看日志；实测 Flashback 0.50.0 与 Extras 1.3.3 可冲突，不要批量启用 `flashback*`。
2. Director 0.2.0 无直接 Spectate 工具。用已获授权的桌面界面进入 **Flashback → Load replay from file…**，或 `director_open_replay` 打开对应 ZIP。无界面操作权限时说明卡在哪个玩家、哪个步骤，交给用户完成旁观导出。`prepare` 不启动游戏，也不代替导出。
3. 选择无相机轨的独立场景，确保录制者未被隐藏。暂停，打开 **Player List**，逐 tick 找到录制者首次出现的时刻 `T`。按 `I` 标入点，再点该玩家 **Spectate**。看见第一人称后不要往回拖。**播放头 = 导出起点 = T**，终点设为当前包总 tick，检查没有沿用旧出点。
4. 按表检查 Visuals。File → Export Video，`No GUI` 不勾，1920×1080、60 fps、MP4、Record Audio、Stereo，保留原始昼夜天气。另存为时填项目内绝对路径；`--spectate ID=T` **严格按** `renders\spectate_tick<T>_<ID>.mp4` 查找，不搜游戏默认目录。等文件写完再检查，不在导出过程中重开回放。
5. **验收磁盘上的 MP4**。不要把编辑器画面、`Now spectating`、导出成功弹窗或时长正确当作证据。先探测、抽帧，然后打开 PNG，听一段确有对白或游戏声的片段。

```powershell
mcut clip probe renders\spectate_tick2_Steve.mp4
mcut clip contact-sheet renders\spectate_tick2_Steve.mp4 -o cache\Steve_raw.png --cols 4 --rows 3
# 示例：在原始导出第 17 秒抽原尺寸帧读分数。替换成该包实际出现计分板的时间。
ffmpeg -v error -ss 17 -i renders\spectate_tick2_Steve.mp4 -frames:v 1 cache\Steve_score.png
# 无法试听时，按实际有声时段调整 -ss 起点、-t 时长
ffmpeg -hide_banner -nostdin -ss 4 -t 6 -i renders\spectate_tick2_Steve.mp4 -map 0:a:0 -af "astats=measure_perchannel=none:measure_overall=Peak_level+RMS_level+Number_of_samples" -f null -
```

音频看最后一组统计。无音轨、无采样或峰值为 `-inf` 要排查；样本数大于零且峰值、RMS 有限，只证明该段非静音。无法听音时报告“已测非静音，语音内容与同步未试听”，请用户试听，不凭音量猜内容。

| 实测现象 | 处理 |
| --- | --- |
| 刚才明明在旁观，MP4 却不动、看见自己跑远或穿模 | 导出可能回退到玩家生成之前。重新确认 `T`，先设入点再 Spectate。在一份 457 tick 录像中 `T=2` 成功，`T=0` 失败；**不是所有包都从 2 开始** |
| 镜头抖动，或缺手部、快捷栏、血条 | 播放数秒或检查连续帧。实测旧跟随镜头在 60 fps 下每 3 帧循环抖动，逐秒抽帧会漏检。禁止用旧 `pov_<ID>.mp4` 或其代理冒充原生视角。确认 Spectate、Hotbar、No GUI 和录制时的 Record First Person |
| 没看见分数 | 找到真实比赛时段，检查右侧计分板具体数值，不能用上方血条代替。若整包没有该信息，报告未能验证，不伪造 |
| 时长对不上 | 原始视频秒数约为 `(总 tick − T) / 20`。确认起止点、帧率、速度轨；不要靠改文件名或随意拉伸过关 |

### 验收后一次性导入

```powershell
# 例：四人三包，Lin 未录制。若他也有录像，验收后再追加对应 --spectate 参数。
mcut prepare --spectate Steve=2 --spectate Alex=0 --spectate Kai=3 --voice-replay replays\Steve_match.zip
mcut status
```

- `--spectate ID=T` 是**人工或 Agent 看过成片后的确认**，不是让 Director 点按钮。只传有独立录像的玩家。缺任何录制者的原生素材就停下来补拍。旧项目导入后，从分镜重新构建或逐个替换旧镜头及音轨，不能只改文件名。
- 核对每路 `pov_exports.camera` 为 `spectate`，`has_pov`、`has_proxy` 都为真。MineCut 用首帧和静音补齐开头，例：`T=2` 补 0.1 秒。保留原始视频和 `.minecut.json`。高清 `renders\native_<ID>.mp4` 用于正片，`renders\proxy\` 全长 15 fps、最大 640×360 用于观察。不二次调用游戏拍代理。
- `--voice-replay` 同时选主语音包和同步基准，优先全程、听得全的那份，晚录包会漏开局。有效转录看 `voice\script.md`、`voice\transcript.json`。只补转录用 `mcut prepare --skip-pov --voice-replay replays\Steve_match.zip`。若没有有效语音，查看 `asr.reason`，不要编造对话。
- 无需继续用游戏就 `mcut mc stop`，还原临时模组、配置及 `options.txt`。测导出时再运行 `mcut prepare --skip-asr`，检查母版和代理 `skipped: true`，再报告。

## 2. 同步后再找故事

1. `mcut sync`。检查 `sync.json` 的 `reference` 和输出的 `unresolved`。无法自动匹配时在各自母版找同一动作，主包 61 秒、Alex 53 秒 → `mcut sync --offset Alex=8`。**晚开录为正**。用首尾两个事件复核；不猜零，漂移时分段校准。`sync --force` 会清除手动偏移。
2. `mcut analyze`，结合剧本看 `events.json`。高分只表示候选，画面突变不一定有趣。可把 Director 高光整理成 `[{"tick":1260,"label":"跌落"}]` 并 `mcut analyze --highlights highlights.json --player Alex`。
3. 用本局时间或实际 ID 看同步看板。打开返回的 PNG，核对 `rows[].file`。每行一个玩家，每列同一全局时刻；`NO FOOTAGE` 是未覆盖，不是黑屏。每行上限 12 帧、每图 120 格。`--hd` 从母版取帧，但仍缩成小格，细字另抽原尺寸帧。

```powershell
mcut inspect --at 01:03 --before 2 --after 2 --step 1
mcut inspect --event E001
mcut inspect --utterance u0023 --before 4 --after 3
mcut inspect --from 01:02 --to 01:04 --step 0.25 --players Steve Alex --hd
```

先写简明大纲：目标时长、铺垫、关键动作、谁看得清、谁的反应值得留、各轮队伍和待拍全景。不要谁说话就切谁。保留反转前的原话和反应后的停顿；连续切换保持动作时间衔接，重放要提供新信息。分队与配色不明时集中向用户确认。默认无 BGM。

## 3. 按需补拍上帝视角

仅在空间关系不清或需要空镜时回到游戏。**先读[自由视角配方](references/camera-recipes.md)**，按其中的 HUD 参数、头顶名牌、音源和恢复步骤执行。局部 tick = `(全局秒 − 该包偏移秒) × 20`，**不要再扣 T**。例：Alex 偏移 +8，全局 63–66 秒对应本地 1100–1160 tick。首中尾预检后仍要检查实际 MP4。

## 4. 分镜是编辑源

在项目根目录写 `edit.yaml`，用稳定的场景和镜头 ID。下面只依赖两路已同步且覆盖 60–66 秒的母版，不要求现成台词或自由镜头。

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

- `from/to` 写**主包时间**：秒、`"01:03"`、真实台词 `u0023.start-1` / `u0023.end+2`。切换 `phase` 可覆盖队色。`pov` 自动取母版并加铭牌；已有全景可把第二镜换成 `{id: wide, file: renders/god_wide.mp4, from: 63, to: 66}`，文件第 0 秒就是全局 63 秒。
- `file` 总从文件第 0 秒读取。若要裁掉 `wide` 开头 0.5 秒，先精确裁出新文件或从 1110 tick 重导，改文件名并把全局 `from` 改成 63.5；只改 `from` 不会跳过文件开头。后期变速用单镜 `speed: 0.8`，避免在游戏里重复变速。
- `animation` 填 `mcut anim render` 返回的 `video` 路径。独立片头省略 `from/to`，只用文件自身声音，跳过实况字幕。同步插镜写全局 `from/to` 和所需的 `audio: 玩家ID`，从素材第 0 秒开始播放。
- `audio: pov` 默认用画面自带原声。全片、场景或单镜可指定同一玩家连续原声，先确认他能听见相关对话。上例若用自由镜头原声，须在 `wide` 明写 `audio: pov` 覆盖场景的 `audio: Steve`。替换的是整条声音，不是分离人声，不重复叠加语音。
- 按**说话人**的阶段颜色上字幕。顶层 `subtitle_overrides: {u0023: {text: "这里很安全！"}}` 校对全文，单镜同名字段只影响本次，支持 `color`、`hidden: true`。重转录后核对台词 ID。
- `mcut timeline build edit.yaml` → `mcut timeline check`。检查 `missing_color_count`、所有错误、句中切断、时间倒退和重叠警告。非空手工时间轴先备份确认，勿擅自 `--replace`。

## 5. 自检、审片、交付

```powershell
mcut preview --shot reaction --context 2 -o outputs\cut_v1.mp4
mcut inspect --shot reaction --cut-points --video outputs\cut_v1.mp4
mcut preview -o outputs\preview_v1.mp4
mcut studio review --video outputs\preview_v1.mp4 --title "v1 粗剪" --wait --timeout 1800
```

1. 打开切点图并看实际成片，核对铭牌、字幕、名牌、分数、音画同步。`preview --scene button` 或 `preview --from 00:02 --to 00:05` 用于局部复查，后者是**成片时间**。局部预览不支持 BGM 或外部 ASS。
2. `studio review` 自动启动或复用服务，打开或刷新网页；另一终端 `mcut studio status` 可查 `url`。超时码 3 用 `mcut studio wait --timeout 1800` 继续等。每版用新文件名并保留旧视频和 `.mp4.review.json`；下一版会自动查找上轮提交供比较。
   - 项目根目录 `review_feedback.json` 先看 `decision`、`preview_id`、`overall_note`，再看 `annotations[]` 的 `shot_id`、`action`、`comment`。`start_sec/end_sec` 是该版视频区间，不是原素材时间。无镜头 ID 时对照该版 `shots` 的 `out_start/out_end`。
   - `revise` 时，例如 `{"action":"subtitle","shot_id":"reaction","source_id":"u0023","text":"我按了！"}`，在该镜写 `subtitle_overrides: {u0023: {text: "我按了！"}}`；空文本删除用 `hidden: true`。说话人或时间戳错误需核实转录，不用覆盖字段修改。重新 build、check、预览，推送 v2。
3. 旧手工项目可用 `timeline switch-pov`、`trim`、`split`、`move`、`duplicate`；直接修改不回写分镜，再 build 会覆盖。底层 `add-shot` / `replace-shot` 后用 `mcut timeline extract-subtitles -o subtitles.json --bind` 重映射字幕。
4. **仅通过后** `mcut timeline render -o outputs\final.mp4` 从母版正式渲染。`mcut clip probe outputs\final.mp4` 检查规格，抽帧、听音核实。不要把代理改名交付。按需 `mcut studio stop`，确认本次托管的游戏已关闭，报告成片和验证结果。
