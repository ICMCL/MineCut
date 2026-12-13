---
name: mc-video-editing
description: On-demand multiplayer Minecraft Flashback video editing workflow powered by the MineCut (`mcut`) CLI, combining Flashback Director MCP (director_* tools), unattended MC launch, external project scaffolding, direct project.json player setup, replay-embedded player badge rendering, per-player Simple Voice Chat extraction with free local offline ASR & colored ASS subtitles, and persistent web review handoff. Use when the user asks to edit a Minecraft multiplayer video, initialize an editing folder, launch Minecraft for Flashback, inspect replays, extract/transcribe voice chat, render player badges, compose POV/cinematic shots, export clips, or run interactive review iterations.
---

# MineCut (`mcut`) — Minecraft 多人按需自动视频剪辑工作流

本 Skill 面向 **多人 Minecraft 实况** 的高效剪辑闭环，全部工具通过全局命令 **`mcut`**（`minecut` 包）统一调用。

## 工具仓库与剪辑目录分离原则（强制遵守）

- **MineCut 工具仓库**仅存放源码、Skill 与本机全局默认模板（`~/.minecut/config.json` 或仓库 `config/minecut.local.json`），可通过 `mcut doctor` 一次性查看生效配置、扫描到的本机 HMCL 实例与环境健康状态，**严禁把任何具体视频项目的素材、缓存、徽章或输出写入工具仓库**。
- **实际剪辑项目目录 `<PROJECT_DIR>`**（用户当前工作目录或指定的新项目文件夹）：存放本集视频的全部文件。Agent 应始终在 `<PROJECT_DIR>` 下直接运行 `mcut ...` 命令：

```text
<PROJECT_DIR>/
├── replays/                 # 放入每个玩家的 Flashback .zip 录制包（文件名以玩家 ID 开头）
├── badges/                  # 按需生成的顶部「头像 + 昵称」透明 PNG 铭牌（由 mcut badge render 传参生成并复用）
├── voice/                   # 分人切片 WAV、voice_manifest.json、transcript.json、script.md
├── renders/                 # 预导出的全员完整玩家视角 pov_<mc_id>.mp4 与自由视角镜头 god_*.mp4
├── outputs/                 # 各轮成片预览与定稿（preview_v1.mp4 / preview_v2.mp4 / final.mp4）
├── cache/
│   ├── avatars/             # 本项目提取的皮肤头像缓存
│   └── norm/                # 单镜归一化缓存（修改局部镜头时避免重复重编码）
├── config.json              # 本项目独立的运行配置覆写文件（默认全字段 null 自动继承全局默认，按需填值不影响其他项目）
├── project.json             # 项目素材与玩家静态档案（mc_version / players[].names / notes，不含颜色或分队）
├── timeline.json            # 纯文本声明式剪辑时间轴
├── subtitles.json           # 重映射后的成片逐句字幕表（每句话单独指定 color 并可校对文本）
└── review_feedback.json     # 用户审片批注
```

---

## 多人剪辑七大铁律（强制遵守）

1. **玩家静态档案只管身份，绝不写死分队、颜色或预生成铭牌**：剪辑前通过 `mcut init` 自动生成独立的全字段 `null` 骨架 `config.json`（未覆写项填 `null` 自动继承全局默认，按版本元信息自动填入匹配的 `gameDir`）与极简 `project.json`——**`project.json` 只记录录制包 MC 版本（`mc_version`）与全员身份（`mc_id` / `uuid` / 称呼别名列表 `names`，第一项为显示主称呼，其余为语音别名）**，不写入任何队色、个人色或分队配置，也不在初始化阶段预先渲染铭牌。同局中未提交独立录制包的队友也会自动收录（`replay_zip: ""`），以便参与语音热词、字幕归属和按需铭牌。**队伍归属与配色是动态的**，由 Agent 通读剧本与画面后自行判断，**不清楚的分队或配色直接询问用户**，并在实际生成铭牌和实装字幕时按次传参。若 `mcut init` 返回的 `replays` 摘要里某包 `owner_unresolved: true`，先向用户确认归属并直接编辑 `project.json` 修改对应条目的 `mc_id` 与 `names`。
2. **先一键准备全员原汁原味 POV + 全员按时序 ASR（`mcut prepare`）**：严禁让 Agent 手工逐个编排导出玩家视角或语音转录！必须先运行一条 **`mcut prepare`** 命令一次性完成：
   - **按项目 `config.json` / `mc_version` 自动启动对应版本 MC + 批量导出有独立录制包玩家的完整游玩视角**（`renders/pov_<mc_id>.mp4`）：**开全所有 HUD / 显式（`no_gui: false`），不篡改时间/天气**，尽量真实还原玩家游玩视角（无独立录制包的同局队友自动跳过 POV 导出）。后续剪辑需要任何玩家视角镜头，**直接从已导出的 `renders/pov_<mc_id>.mp4` 中按 `--in-sec` / `--out-sec` 切片挑选**，不再回到 Flashback 重复导出玩家视角。
   - **全员分人语音提取 + 免费本地 ASR（`faster-whisper`）按时间顺序转录**：按玩家 UUID 无串音拆轨，自动从 `project.json` 与 `voice_manifest.json` 注入全员的 **MC ID 与 `names` 列表全部称呼/别名** 作为 `hotwords` + `initial_prompt` 热词，输出按时间顺序排列的 `voice/transcript.json` 与可读全剧本 `voice/script.md`。
3. **先纵观全盘写剪辑大纲和脚本，再动手剪初版**：完成 `mcut prepare` 后，**必须先通读按时间顺序排列的 `voice/script.md` 并结合各玩家视角画面（可用 `mcut clip contact-sheet` 快速浏览）**，理清整场录制的完整流程、各轮分队变化、笑点与高光，**先写出清晰的剪辑大纲和分镜脚本**；如果某一阶段的分队组合或配色从对话和画面里看不清楚，**直接询问用户确认**，再开始剪辑初版。
4. **只有自由视角（上帝视角）才回到 Flashback 规划运镜与导出**：整片以预导出的各玩家真实视角为主线；仅在需要团战全貌、地形/建筑交代、伏击上帝视角或过渡空镜时，才通过 Flashback Director MCP 回到对应录制包规划平滑电影运镜并导出独立镜头（`renders/god_*.mp4`）。上帝视角严格使用 `HERMITE`/`EASE_IN_OUT`、低广角 FOV（`38–55`）、碰撞检测与首/中/尾三帧截图自检；**尊重原始录制时间与天气，禁止擅自覆写 `overrideTimeOfDay`**，仅在矿洞/极暗夜晚确有必要时给上帝视角开启夜视。具体参数见 [references/camera-recipes.md](references/camera-recipes.md)。
5. **铭牌按需生成一次、显式装配到视频镜头**：凡展示**玩家视角（`view_type: "pov"`）**时，由 Agent 根据该镜头当下需要的颜色，调用 `mcut badge render --player <玩家> --color "#HEX"` **显式生成一次铭牌 PNG**（自动缓存为 `badges/badge_<mc_id>_<HEX>.png`，相同玩家与颜色再次调用直接复用，不会重复画），再通过 `mcut timeline add-shot ... --badge badges/badge_<mc_id>_<HEX>.png` 显式装配到对应镜头上。**上帝视角（`view_type: "god"`）不传 `--badge`**。
6. **字幕必须随时间轴重映射，且每句话单独指定颜色**：**严禁把未重映射的原始全局字幕直接烧录到成片，也不要依赖配置文件里的默认颜色！** 拼好镜头时间轴后，先执行 `mcut timeline extract-subtitles -o subtitles.json --bind` 导出已对齐成片时间轴的逐句台词表，由 Agent 为 **`subtitles.json` 中的每一句话单独填入 `color`（例如 `"#E53935"`）**（并可顺手校对 ASR 错别字），最后用 `mcut timeline render --subtitles subtitles.json -o outputs\preview_v1.mp4` 烧录进成片。后续若局部增删改镜头，重跑 `extract-subtitles` 会自动保留之前已填好的逐句配色与校对文本。
7. **默认不加 BGM**：多人实况以原声与队友语音互动为核心，**除非用户明确要求，否则不要混入背景音乐**。

---

## 0. 项目初始化、扫描与玩家静态档案（一条幂等 `mcut init` 搞定！）

> 所有项目级命令省略路径均默认当前工作目录 `.`；`mcut timeline *` 省略时间轴路径均默认当前目录 `timeline.json`。

### 0.1 幂等初始化 & 扫描录制包（两种等效入口）
`mcut init` 是**完全幂等**的：自动补齐项目目录结构、生成独立的全字段 `null` 骨架 `config.json`（`null` 表示继承全局模板与内置默认值）、把 `-i` 传入的外部录制包**移动**进 `replays\`（加 `--copy` 可改为复制）、轻量扫描全部 `replays\*.zip` 并直接输出完整扫描结果（录制者、同局全员、时长、世界名、是否含语音、MC 版本）、按实例元信息精确匹配本机 HMCL 实例写入本项目 `config.json -> gameDir`，并无损更新 `project.json`（保留已填好的 `names` 与项目 `config.json` 非 `null` 覆写）：

- **方式 1（一步导入并初始化，支持传入不存在的目标目录 `[dir]` 自动递归创建）**：
  ```powershell
  mcut init [dir] -i "C:\Downloads\madderscientist_xxx.zip" "C:\Downloads\friend_xxx.zip"
  # 若希望保留外部原文件，追加 --copy：
  # mcut init [dir] -i "C:\Downloads\a.zip" --copy
  ```
- **方式 2（先建目录、手动放进 `replays\`、再刷新）**：
  ```powershell
  mcut init [dir]
  # 把 .zip 放入 replays\ 后再运行一次，直接扫描并生成/增量更新 project.json 与 config.json：
  mcut init [dir]
  ```

### 0.2 补充玩家称呼（直接编辑 `project.json`）

- 读完 `mcut init` 输出的扫描摘要后，如用户已在对话中告知或需要询问玩家实际称呼，**直接编辑 `project.json`** 更新每位玩家的 `names` 列表即可（第一项 = 铭牌/字幕主显示称呼，后续各项 = 语音别名/外号热词）；如需调整本项目的 MC 实例路径、内存或 ASR 模型，直接编辑本项目独立的 `config.json`（不影响全局模板和其他项目）：
  ```json
  {
    "mc_version": "<自动识别的MC版本>",
    "players": [
      {
        "mc_id": "madderscientist",
        "uuid": "11111111-2222-3333-4444-555555555555",
        "names": ["蔽夏", "Beshar"],
        "replay_zip": "replays/madderscientist_xxx.zip",
        "avatar_path": "cache/avatars/madderscientist.png",
        "pov_video": ""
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
    "notes": ""
  }
  ```

---

## 1. 一键前期准备：全员真实视角 POV 导出 + 按时序本地 ASR 剧本

完善 `project.json` 的 `names` 后，**直接执行一条 `mcut prepare` 命令**（严禁手工逐个调 MCP 导出每个玩家 POV 或分步拆音轨）：

```powershell
mcut prepare
```

这条命令会自动按顺序完成全部准备工作（已导出的 POV 视频与已有转录默认自动跳过，支持 `--force` 强制重跑，或 `--skip-pov` / `--skip-asr` 单独执行）：
1. **按项目独立 `config.json` 自动托管启动 Minecraft + Flashback Director MCP**（优先级：本项目 `config.json -> gameDir` > 按 `project.json -> mc_version` 自动匹配本机 HMCL 实例 > 全局模板兜底；自动备份原配置 → `lang:en_us` + 窗口化 → 启用 `flashback*` 模组 → 写入 `autoStart: true` → 直启并等待就绪；禁止要求用户手动开 HMCL 或点 `MCP: ON`）。
2. **批量导出所有拥有独立录制包的玩家完整视角**至 `renders\pov_<mc_id>.mp4`：
   - 逐个打开每位玩家的录制包，锁定该玩家实体与空间音频监听点；
   - **开启全部玩家 HUD / 显式（`no_gui: false`），不篡改时间/天气**，最大限度还原真实游玩视角（同局无独立录制包的队友自动跳过 POV 导出）；
   - 导出完毕自动把 `pov_video` 相对路径回写进 `project.json`。
3. **全员分人语音提取 + 本地免费 `faster-whisper` 转录**：
   - 自动挑选含语音轨的录制包，按说话人 UUID 无串音拆出单句切片；
   - 自动将所有玩家（含无独立录制包的同局队友）的 **MC ID 与 `names` 列表全部称呼/别名** 注入 `faster-whisper` 的 **`hotwords` + `initial_prompt`** 双通道热词（跳过 36 位原始 hex UUID 串防幻觉）；
   - 按时间顺序排列全部发言，输出带逐句编号（`u0001`、`u0002`...）的 `voice\transcript.json` 和人类/Agent 一眼通读的 **`voice\script.md`**，并自动关联到 `timeline.json`。

---

## 2. 纵观全局：写剪辑大纲与分镜脚本

在动手拼时间轴之前，必须完成全局理解：
1. **通读 `voice\script.md`**：按时间顺序梳理整场录制的起承转合、笑点、冲突、关键操作以及**每一阶段的分队情况**。
2. **按需快速扫一眼关键时刻画面**：可对预导出的 `renders\pov_<mc_id>.mp4` 使用 `mcut clip contact-sheet renders\pov_<mc_id>.mp4 -o cache\sheet_<mc_id>.png` 快速核对各时间点画面。
3. **理清分队配色并写出剪辑大纲与脚本**：列出全片分段结构、每段主视角人选、需要补拍上帝视角的具体位置，以及每阶段用到的配色方案；**如有任何分队或配色不确定，直接向用户提问确认**，确认后再开始剪辑初版。

---

## 3. 按需生成铭牌 & 拼装时间轴（POV 直接切片，仅自由视角回 Flashback）

### 3A. 按需生成本次剪辑需要的玩家铭牌（生成一次，多镜复用）
根据大纲里实际会出现哪些「玩家 × 配色」组合，显式调用 `mcut badge render` 生成一次（默认输出到 `badges\badge_<mc_id>_<HEX>.png`；同参数重复调用会自动命中缓存秒返，也支持 `-o` 指定自定义路径与 `--nickname` 临时改写展示名）：
```powershell
mcut badge render --player "madderscientist" --color "#E53935"
mcut badge render --player "Steve" --color "#1E88E5"
```
命令会返回 `rel_output`（例如 `badges/badge_madderscientist_E53935.png`），直接拿去装配给对应镜头即可。

### 3B. 玩家视角镜头（`view_type: "pov"`，直接切片并显式挂 `--badge`）
无需再打开 Flashback，直接从 `renders\pov_<mc_id>.mp4` 切出目标时间段，并显式传入刚才生成的 `--badge`（省略 `--file` 会自动关联该玩家的 `pov_video`、默认 `replay_start_sec: 0.0`）：
```powershell
mcut timeline add-shot --id shot_01 --view-type pov --pov-player "madderscientist" `
  --in-sec 45.2 --out-sec 62.8 `
  --badge "badges\badge_madderscientist_E53935.png" `
  --note "红队阶段：老科视角开局挖铁"
```

### 3C. 自由视角 / 上帝视角镜头（`view_type: "god"`，仅此步回到 Flashback）
当大纲需要上帝视角展示团战全貌、建筑/地形或转场空镜时，才调用 `director_*` 工具：
1. 若游戏尚未在线，运行 `mcut mc start`（确认 `fullscreen: false`）。
2. 用 `director_open_replay` 打开包含该区块的录制包，新建独立 `Scene`（`director_manage_scene`）。
3. 用 `director_scan_highlights` / `director_list_entities` 获取主体坐标，优先用 `director_create_shot`（`avoid_collisions: true`）或 `director_check_path` + `director_set_keyframes`（`HERMITE` / `EASE_IN_OUT`，FOV `38–55`）搭建平滑运镜。
4. **严禁擅自修改 `overrideTimeOfDay` 篡改原始昼夜**；仅在矿洞/极暗夜晚确有必要时开启夜视效果以看清画面；注意用 `director_configure_entities(audio_source_entity=...)` 对齐空间音频。
5. **强制三帧视觉自检**：在镜头首、中、尾调用 `director_screenshot(apply_keyframes: true)` 确认无穿墙遮挡后，用 `director_export_video`（传绝对路径 `<PROJECT_DIR>\renders\god_<shot_id>.mp4`、`wait: false` 并轮询 `director_status`）导出。
6. 入轨时设 `--view-type god`（**不传 `--badge`**）并传入 `--start-tick` / `--end-tick` 以便该镜头期间的队友字幕精准重映射：
   ```powershell
   mcut timeline add-shot --id god_01 --file renders\god_01.mp4 --view-type god `
     --start-tick 1260 --end-tick 1440 --transition fade --transition-duration 0.25 --note "高空环绕团战全貌"
   ```

---

## 4. 逐句指定字幕颜色 → 合成预览 → 常驻审片持续迭代

1. **按当前时间轴导出逐句字幕文件 `subtitles.json`**：
   ```powershell
   mcut timeline extract-subtitles -o subtitles.json --bind
   ```
   输出的 `subtitles.json` 包含已经重映射好成片起止时间（`start` / `end`）、说话人身份（`mc_id` / `nickname`）以及所属镜头（`shot_id` / `pov_player`）的每一句台词：
   ```json
   {
     "subtitles": [
       {"id": "s0001", "source_id": "u0003", "shot_id": "shot_01", "pov_player": "madderscientist", "start": 1.2, "end": 3.4, "mc_id": "madderscientist", "nickname": "蔽夏", "speaker": "madderscientist", "text": "前面有红队！", "color": ""},
       {"id": "s0002", "source_id": "u0004", "shot_id": "shot_01", "pov_player": "madderscientist", "start": 3.6, "end": 5.1, "mc_id": "Steve", "nickname": "阿史", "speaker": "Steve", "text": "我绕后包他！", "color": ""}
     ]
   }
   ```
2. **由 Agent 为每一句话单独填入 `color`（并顺手校对错别字）**：
   编辑 `subtitles.json`，逐句填入颜色（如红队 `"#E53935"`、蓝队 `"#1E88E5"`、旁观/特殊强调色等；未填颜色的句子默认白色 `#FFFFFF`）。
3. **单遍合成成片（叠加显式装配的铭牌 + 烧录逐句彩色字幕）**：
   内置单镜归一化缓存 `cache/norm/`，局部改镜只重编码变动镜头：
   ```powershell
   mcut timeline render --subtitles subtitles.json -o outputs\preview_v1.mp4
   ```
   （可先用 `mcut clip contact-sheet outputs\preview_v1.mp4 -o cache\preview_sheet.png` 做一遍 Agent 自身快速视觉检查。）
4. **推送成片到常驻审片室并阻塞等待反馈**（自动读取 `timeline.json` 在网页播放器下方渲染可点击镜头轨；若浏览器标签页已打开则自动热刷新，若被关闭则自动重新打开；默认清空上一轮旧批注）：
   ```powershell
   mcut studio review --video outputs\preview_v1.mp4 --title "v1 初版" --wait --timeout 1800
   ```
   - 用户点击 **「提交批注，让 Agent 修改」**（`decision: "revise"`）或 **「满意通过」**（`decision: "approve"`）后立刻唤醒 Agent：
     - `revise`：按 `annotations` 的 `shot_id` / `[start_sec, end_sec]` 精准修改（改切片区间、换人、按需补生成新色铭牌并 `--badge` 替换、或补拍上帝视角）→ 若有时间轴变动，重跑 `mcut timeline extract-subtitles -o subtitles.json`（自动保留之前已填好的逐句 `color` 与校对文本，只需为新切入的句子补色）→ 渲染 `outputs\preview_v2.mp4` → 再次 `mcut studio review ... --wait` 自动刷新浏览器。
     - `approve`：输出定稿 `outputs\final.mp4`，执行 `mcut mc stop` 关闭托管游戏并还原用户的中文与禁用模组环境，按需 `mcut studio stop`，汇报成品路径。
   - 若等待超时（退出码 `3`），可随时执行 `mcut studio wait --timeout 1800` 继续等待。

---

## 5. 独立工具与错误退出码速查

- 环境体检 / 生效配置与 HMCL 实例扫描 / 项目状态：`mcut doctor` / `mcut status`
- 一键准备（全员 POV 导出 + 按时序 ASR）：`mcut prepare`（支持 `--skip-pov` / `--skip-asr` / `--force`）
- 按需生成铭牌（带缓存复用）：`mcut badge render --player "<玩家>" --color "#HEX"`（可选 `-o` / `--nickname` / `--style` / `--force`）
- 逐句字幕导出与渲染：`mcut timeline extract-subtitles -o subtitles.json --bind` / `mcut timeline render --subtitles subtitles.json -o outputs\preview.mp4`
- 单独语音工具：`mcut voice inspect` / `mcut voice extract` / `mcut voice transcribe` / `mcut voice ass` / `mcut voice pipeline`
- 媒体探测与抽帧拼图：`mcut clip probe <video.mp4>` / `mcut clip contact-sheet <video.mp4> -o cache\sheet.png`
- 游戏托管启停：`mcut mc start` / `mcut mc status` / `mcut mc stop`
- 统一退出码：`0` 成功，`1` 一般错误（stderr 为 JSON `{ok:false, error, hint}`），`2` 参数错误，`3` 等待超时，`4` 用户取消。

