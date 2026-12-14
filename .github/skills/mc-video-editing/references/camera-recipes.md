# Flashback 自由相机：去掉游戏 HUD，保留头顶名字

只用于**上帝视角原始导出**。原生第一人称看 [SKILL.md](../SKILL.md)。下列 JSON 是 `director_*` 工具参数，不是 PowerShell 命令。字段按 Flashback 0.50.0 / Director 0.2.0 核对；其他版本先读工具定义和 `director_get_visuals`，最终以 MP4 为准。

## 1. 先定范围，再开场景

1. 从 `sync.json` 查所选包 `offset_sec`。本地 tick = `(全局秒 − offset_sec) × 20`。例：Alex 晚录 8 秒，全局 63–66 秒 → 本地 55–58 秒 → 1100–1160 tick。原生导入时补的片头不影响这个计算。确认没有超出本包范围。
2. `mcut mc status`，必要时 `mcut mc start`。`director_status` 检查窗口化、没有别的导出。`director_open_replay` 传该包绝对 `path`。不要假定新 Scene 会退出旁观。若仍在 Spectate，在获授权的游戏界面用当前绑定的潜行键脱离旁观，确认能独立于玩家自由移动。Director 0.2.0 没有专用退出旁观工具；无法操作或未能脱离时，请操作者切回自由相机再继续，不靠隐藏手部蒙混过关。
3. 用 `director_get_timeline`、`director_get_visuals` 记录当前 Scene、导出区间、HUD、世界渲染、实体覆盖与音源。每个不连续镜头用 `director_manage_scene` 新建独立场景，如 `{"action":"add","name":"god_wide","select":true}`。不要覆盖用户的轨道。
4. `director_seek` 到目标时刻，`director_list_entities` 确认玩家位置和 UUID。不要假定上个场景隐藏的录制者已自动恢复。

## 2. 上帝视角导出前的固定检查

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

## 3. 用最少的运镜交代信息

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

## 4. 拍、验、恢复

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
6. 分镜写 `{id: wide, file: renders/god_wide.mp4, from: 63, to: 66}`。不用 `pov` 或 `badge`。若场景继承了 `audio: Steve`，会采用 Steve 的同步原声；要保留该文件本身的声音，在此镜明确写 `audio: pov`。
