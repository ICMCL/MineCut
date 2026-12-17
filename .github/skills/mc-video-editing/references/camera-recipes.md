# Flashback 运镜与附身

## 从一名玩家跟到另一名

先看同一秒的多路画面，选择原玩家、接手者和中途必须看清的目标。把当前视角的最后一帧和新视角的第一帧定在同一条回放时钟上。相机段占用真实比赛时间，提前给它留出区间。

源码安装可离线编排。把 [routes.yaml](routes.yaml) 复制到剪辑项目，按本局改写。它收录了《硫方破壁》成片中的四条轨迹，坐标与关键帧来自实拍。示例用 Steve、Alex、Lin、Kai 代称四名玩家。

### 把两句原话排成一条轨迹

`pass` 从 1109.35 秒到 1113.75 秒。先听后半句，找准「我来防」结束时要接的 POV，再往前安排离肩和全景。

| 主包秒 | 此时要看见什么 | 机位依据 |
| --- | --- | --- |
| 1109.35 → 1109.65 | 原玩家还在说「怎么防守不了」，马上认出刚才是谁 | 瞄准同一个方向，从他眼后 0.94 格退至 3.8 格，抬高 0.4 → 2.1 格 |
| 1110.45 → 1111.35 | 场上传来「往前走」，看清谁离墙远、谁能补位 | 机位 Y 75 → 79，视线留在场内，侧倾 −4° → −3° |
| 1112.20 → 1113.00 | 接手者先说「我来防」，人还在全景里就能找到他 | 落向接手者的行动线，机位 Y 76 → 70.3，视线从场地转向接球点 |
| 1113.45 → 1113.75 | 看到肩膀和准星指向的位置，紧接他的手部 | 眼后 3.4 → 0.85 格，抬高 1.5 → 0.4 格，视野 70°、侧倾归零 |

同一视角需要解释远端结果时，末两点也可以跟回原玩家。长回合里给球一次真正的往返，先展示反弹方向，再跟它移动。两次变向之间保持同一侧的场地参照物。拍倒计时则用 `serve`，先给双方站位，最后 0.75 秒从俯拍压到发起者肩后，在开打时接原生 POV。

### 关键帧怎么填

- `replay` 是用来补拍的录制者 ID。`at` 写主包秒数或引号包裹的分秒数。先运行 `mcut sync`。每个点自动换算为该包本地 tick，量化后严格递增。相机位置和朝向在关键帧之间平滑插值，跨 ±180° 取短转角。
- `behind` 读取该时刻前一个 tick 的玩家姿态，`distance` 沿视线后退，`lift` 在眼高之上抬升，均以方块为单位。适用于 Minecraft 26.3 主世界站立玩家，默认眼高 1.62。录制者自身的服务器实体 ID 有时要从另一个同时在场的录制包辨认。缺失位置或飞行、潜行时可改用手工 `eye` 与 `look_at`。
- `eye` 是镜头中心世界坐标，`look_at` 是目标世界坐标。工具会处理 Flashback 相机轨需要的眼高换算。中段先让两队、两人或来球路线同框，再靠近接手者。近景通常用 65–70° 垂直视野，轻微侧倾用 `roll`。四秒左右的接力可先试 0.3 秒拉肩、中间约 3 秒交代空间、最后 0.3 秒落肩；按动作提前或延后。
- `fps` 选实际采集帧率。快速交接通常 60 即可，关键球优先短区间 120–240。移动相机仍在真实世界里，要检查墙、柱子和队友是否遮挡。

```powershell
mcut camera plan routes.yaml -o cache/cameras.json
mcut camera shoot cache/cameras.json pass
```

第一条返回可以放入 `edit.yaml` 的镜头字段。第二条只拍所选 ID，省略 ID 会处理整份计划。自动拍摄使用仓库 `tools/spectate`、JDK 的 `javac`、Fabric 26.3、Flashback 0.50.x、Director 0.2.0 和 H.264 NVENC。缺少该组合时用下方手工路径。运行 `shoot` 前让 MineCut 托管实例空闲且已关闭。它按需启动本次回放，使用独立的 MineCut 运镜轨，导出并校验后关闭本次游戏。相同机位、帧率和回放的有效文件可直接复用。改源 YAML 后重新 plan。

### 直接接进分镜

用 `camera` 引用拍好的镜头。下面的 `edit.yaml` 需要两个已导入的原生 POV。也可改用[局部素材](cinematic-edit.md)，并将 `audio` 指向一条可覆盖完整动作的音源。

```yaml
camera_plan: cache/cameras.json
phases:
  defend:
    colors: {Steve: "#37BCFF", Alex: "#37BCFF", Lin: "#FF5457", Kai: "#FF5457"}
scenes:
  - id: change
    phase: defend
    audio: Steve
    shots:
      - {id: before, pov: Steve, from: 1106.65, to: 1109.35, badge_position: top-left}
      - {id: pass, camera: pass}
      - {id: after, pov: Alex, from: 1113.75, to: 1118, badge_position: top-left}
```

`pass` 的文件首帧是 1108.55 秒，动作从 1109.35 秒开始，编译自动扣除 0.8 秒预留。两端 `behind` 给出离肩和落肩玩家。`land_on` 默认在最后 1.2 秒亮出接手者铭牌，短镜最多占后半段。给相邻 POV 选相同的 `badge_position`。改动机位后重新 plan、shoot 和 build。

### 从慢放跟球接回反击

`rescue` 与 `counter` 在 1370.65 秒共用同一个位置、朝向、侧倾和视野。第一条用 180 fps 拍入洞，第二条用 60 fps 拉开。按下面的 `shots` 接入同一场景。`letterbox` 连续写在同一场景的相邻直切镜头上，整段只开合一次。

```yaml
- {id: keeper, pov: Lin, from: 1363, to: 1367.95, badge_position: top-left}
- {id: rise, camera: rescue, to: 1369.21, letterbox: 2.39}
- {id: repair, camera: rescue, from: 1369.21, to: 1370.3, speed: 0.34, letterbox: 2.39}
- {id: regain, camera: rescue, from: 1370.3, letterbox: 2.39}
- {id: counter, camera: counter}
- {id: attack, pov: Kai, from: 1373.75, to: 1380, badge_position: top-left}
```

先看人、球与洞的距离，碰撞前才减速。`rise` 展开黑边，`repair` 在撞击时保持，`regain` 恢复常速并打开画面。记分变化和队友反应按碰撞后的实际时间给出。实拍轨迹经过 20 Hz 量化，后期切点可以细到帧。

### 从验收画面倒推修法

```powershell
mcut timeline build edit.yaml
mcut timeline check
mcut preview --shot pass --context 2 -o outputs/pass.mp4
mcut inspect --shot pass --motion --video outputs/pass.mp4
```

| 画面症状 | 先改什么 |
| --- | --- |
| 起飞像换了人，或看见角色迎面冲来 | 检查第一点 `behind`、偏移正负和源入点。第一帧从当前角色背后朝准星，沿这条轴退出来 |
| 俯拍旋转过多，认不清左右 | 固定一面墙或中线作参照，减少绕圈。在转向前后各放一个看得清目标的点，降低侧倾 |
| 跟球时球突然从画面中间消失 | 先把 `look_at` 放到反弹帧的球心，再补前后点。目标反向时先让它穿过画面，镜头随后反向 |
| 接手者在最后一刻才出现 | 提前一秒让目标进入画面，减少贴背前的横移。需要角框时，在落肩前 1.10、0.75、0.46、0.24 秒按实拍帧标人，随角色放大，在最后约 0.13 秒淡出 |
| 切回第一人称时方向或动作跳变 | 对照最后两帧与下一镜手部，复核首帧 `origin`、速度、FOV 和双方边界时间。位移连贯后才考虑约 0.1 秒的队色闪光 |

跟踪角框、径向模糊、音效和比分由后期合成。逐帧检查时先关掉装饰效果，确认底层动作已经对齐。

## 原生 POV 补拍助手

在上面的 26.3 环境中，从外部剪辑目录调用源码工具。下例的路径适用于 MineCut 与项目同级。先核对录制包和起始 tick。首次出现时间因包而异。

```powershell
$mcPy = "..\MineCut\.venv\Scripts\python.exe"
$helper = "..\MineCut\tools\spectate\capture.py"
& $mcPy $helper start
& $mcPy $helper open Steve
& $mcPy $helper probe Steve 2 42
& $mcPy $helper export Steve 2 457
& $mcPy $helper status
```

确认导出完成后执行 `& $mcPy $helper close` 和 `mcut mc stop`。批量短片用同目录的 `batch.py`，仅在本次助手启动的托管实例中执行。它按录制者开包，`offset` 是实际导出起点，`start / end` 是动作范围，均为该包本地 tick。结束多留 8 tick，需在回放内。片段默认关闭聊天，`custom_score: true` 另关原版比分、标题、动作栏，给独立记分叠层留位置。完整母版保留原版界面。

```json
[{"name":"Steve","start":1200,"end":1360,"offset":1176,"file":"renders/steve_1176.mp4","custom_score":true}]
```

```powershell
& $mcPy ..\MineCut\tools\spectate\batch.py cache\eyes.json Steve --reference Steve
```

## 手工 Director 路径

下列 JSON 为 Director 工具参数，按 Flashback 0.50.0 和 Director 0.2.0 核对。

### 1. 先定范围，再开场景

1. 从 `sync.json` 查所选包 `offset_sec`。本地 tick = `(全局秒 − offset_sec) × 20`。例：Alex 晚录 8 秒，全局 63–66 秒 → 本地 55–58 秒 → 1100–1160 tick。原生导入时补的片头不影响这个计算。确认没有超出本包范围。
2. `mcut mc status`，必要时 `mcut mc start`。`director_status` 检查窗口化、没有别的导出。`director_open_replay` 传该包绝对 `path`。不要假定新 Scene 会退出旁观。若仍在 Spectate，在获授权的游戏界面用当前绑定的潜行键脱离旁观，确认能独立于玩家自由移动。Director 0.2.0 没有专用退出旁观工具；无法操作或未能脱离时，请操作者切回自由相机再继续，不靠隐藏手部蒙混过关。
3. 用 `director_get_timeline`、`director_get_visuals` 记录当前 Scene、导出区间、HUD、世界渲染、实体覆盖与音源。每个不连续镜头用 `director_manage_scene` 新建独立场景，如 `{"action":"add","name":"god_wide","select":true}`。不要覆盖用户的轨道。
4. `director_seek` 到目标时刻，`director_list_entities` 确认玩家位置和 UUID。不要假定上个场景隐藏的录制者已自动恢复。

### 2. 关闭屏幕叠层，保留世界内名字

**只关屏幕叠层，不关世界内名字。** 在自由相机下用 `director_set_visuals` 逐项设置：

```json
{
  "values": {
    "showChat": false,
    "showBossBar": false,
    "showTitleText": false,
    "showScoreboard": false,
    "showActionBar": false,
    "showHotbar": false,
    "renderEntities": true,
    "renderPlayers": true,
    "renderNametags": true
  }
}
```

- **不要用 `no_gui: true` 一刀切**：它可能连玩家头顶的名字一起隐藏。截图和导出保持 `no_gui: false`，由上述开关去掉 HUD。用 `director_get_visuals` 回读。若某项不支持，去 Flashback 的 Visuals 面板确认对应选项，不要假设设置成功。
- 若有上一镜遗留的模型隐藏或名牌隐藏，只对受影响玩家用 `director_configure_entities` 的 `show_entities`、`show_nametags` 解除，并记录要还原的项。不要清空所有玩家的自定义设置。队伍规则、距离和遮挡仍可能使名字不可见；选择本应能看见名字的近景验收，不用后期铭牌冒充。
- 保留游戏声和语音。可用 `director_configure_entities` 设置 `{"audio_source_entity":"Alex"}`，或用 `null` 恢复相机监听。先确认该位置听得到相关对话。不要额外静音、叠音效或重复混入同一段聊天。
- 不改原始时间、天气和天空颜色。默认不加滤镜、夜视或画面抖动。注意后期对白字幕是分镜的一部分，跟这里的游戏 HUD 无关。

### 3. 用最少的运镜交代信息

`director_create_shot` 必填 `preset`、世界坐标 `target: [x,y,z]`，另传 `start_tick`、`end_tick`、`avoid_collisions: true`。用现场数据取代示例坐标。优先正常速度；需要同时保留语音和同步时，不在游戏里烘焙变速或冻结。

例如，先根据实际玩家位置替换 `target`，再用以下参数做 3 秒环绕；`distance` 是距离，`height_offset` 是高度偏移，`arc_degrees` 是扫角：

```json
{
  "preset": "orbit",
  "target": [100, 65.2, -24],
  "start_tick": 1100,
  "end_tick": 1160,
  "distance": 8,
  "height_offset": 3,
  "arc_degrees": 90,
  "fov": 48,
  "avoid_collisions": true
}
```

| 要让观众看清什么 | 预设 | 建议起点 |
| --- | --- | --- |
| 两队隔得多远 | `flyover` | 4–5 秒，高 6–15 格，FOV 46–52 |
| 谁站在建筑背后 | `orbit` | 半径 6–12 格，扫 90°–150°，FOV 44–48 |
| 从遮挡物后揭示目标 | `dolly_reveal` | 2.5–3.5 秒，小幅推进，FOV 40–52 |
| 两人相对位移 | `follow_parallax` | 侧向跟拍，`slow_speed: 1`，FOV 42–50 |
| 重播某个瞬间 | `impact_freeze` | 仅在明确要定格时使用，另核对实际时长、字幕与声音 |

手工路径先用 `director_check_path` 检查 `points` 和 `look_at`，再 `director_set_keyframes` 写 `CAMERA` 轨，优先 `HERMITE` / `EASE_IN_OUT`。室内避墙，目标可取脚部以上约 1.2 格。先看动作是否清楚，再考虑运镜复杂度。

### 4. 拍摄、验收、恢复

1. `director_screenshot` 分别检查开头、中间、结尾前一 tick，示例 `{"tick":1130,"apply_keyframes":true,"no_gui":false}`。测试有计分板和 Boss Bar 的比赛时段，不能只看赛前。若有准星或手部，先检查是否仍在 Spectate；若没有名字，查 `renderNametags`、逐实体隐藏、距离和全局 No GUI。
2. `director_set_export_range` 设 `{"start_tick":1100,"end_tick":1160}`，再 `director_export_video`。用当前项目下未占用的绝对路径：

```json
{
  "output": "D:\\Videos\\Ep01\\renders\\god_wide.mp4",
  "start_tick": 1100,
  "end_tick": 1160,
  "width": 1920,
  "height": 1080,
  "framerate": 60,
  "no_gui": false,
  "record_audio": true,
  "stereo_audio": true,
  "overwrite": false,
  "wait": false
}
```

3. 轮询 `director_status`，等导出结束且无错误，确认新文件存在后再换包。示例正常速度预期 3 秒、约 180 帧。检查真实视频：

```powershell
mcut clip probe renders\god_wide.mp4
mcut clip contact-sheet renders\god_wide.mp4 -o cache\wide_check.png --cols 3 --rows 2
```

4. 打开拼图并检查原尺寸帧：画面有预期运动，不穿模；比赛期间没有侧栏、顶部血条、标题、聊天、动作栏、准星或快捷栏；玩家头顶名字仍可见。试听游戏声与语音。若失败，修正后另存新版本，不要把错误镜头放入时间轴。
5. **成功或失败都要恢复**：确认不再导出后，按记录恢复改动过的 Visuals、实体覆盖、音源、场景和导出区间（原本未设区间则 `{"clear":true}`）。回读确认后 `director_close_replay`。切回 POV 时特别复核 Scoreboard、Boss Bar、Hotbar 已打开。完成本轮拍摄后 `mcut mc stop`；它恢复启动环境，不替你撤销回放编辑。
6. 文件首帧对应全局 63 秒，使用 `{id: wide, file: renders/god_wide.mp4, origin: 63, from: 63.5, to: 66}` 从第 0.5 秒开始读。若要采用自由镜头自己的原声，在镜头上设 `audio: pov` 覆盖场景音源。
