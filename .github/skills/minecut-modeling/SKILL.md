---
name: minecut-modeling
description: 用 MineCut 的 mcut anim 与 Blender 制作、修改和渲染 MC 风格方块模型、玩家皮肤角色、道具转台与角色动画。适用于导出可编辑的 .blend、GLB、透明 PNG 序列和视频插镜。
---

# MineCut 方块建模与动画

在用户的素材项目或独立工作目录里运行 `mcut`，新目录也能直接建模。先看 `mcut anim list` 了解现有场景和动作。首次使用或出错时执行 `mcut anim doctor`。Windows 上会自动找标准安装目录中的 Blender，便携版可在工作目录的 `config.json` 里设置 `blenderPath`。依赖 MineCut、Blender 和 FFmpeg，后台制作使用 Blender 自带的 Python。

## 从需求到交付

1. 选择简短的场景名。修改现有作品时读 `animations/<id>.json`。新建道具用 `mcut anim init lamp --template block`，改造旋转奖杯可用 `--template trophy`。角色用 `mcut anim init hello --action wave`，默认是原创小机器人。指定玩家贴图时加 `--skin skins/blue.png` 或 `--player 玩家ID`，细手臂加 `--slim`。
2. 根据需求编辑 JSON。自定义模型、组合角色、道具跟手、枢轴、配色、关键帧、相机与皮肤规则见 [场景格式及示例](references/scene.md)。优先在模型源文件里调整尺寸、动作和构图，方便按反馈重新出图。
3. `mcut anim check lamp` 检查数据。`mcut anim build lamp` 输出带可编辑部件和关键帧的 `blend`、可交换的 `glb`、主视图 `image` 和四视图 `sheet`。打开实际图片检查轮廓、拼接、左右方向和遮挡。需要角度或颜色调整时改源文件重跑。
4. 要动画时运行 `mcut anim preview lamp`，看六帧 `sheet` 和 `video` 的动作节奏。`mcut anim render lamp` 默认生成 1080p30 成片。可指定 `--size 1920x1080 --fps 60 --samples 24`。精确卡点时预览与成片选相同帧率，循环摆动或转台用顶层 `"loop": true` 并闭合首尾姿势。需要透明素材时设置 `background` 为 `"transparent"`，交付 `frames_dir` 中的 RGBA PNG，MP4 用来看动作。
5. 按命令返回的 JSON 路径交付源文件、所需模型和预览。路径相对当前工作目录，版本目录由工具生成。用 `mcut clip probe <video>` 核对视频。相同输入会复用输出，`--force` 会另存一版。人工修改过的 .blend 请保留，JSON 重建从源参数开始。

## 插入 MineCut 视频

已有项目直接使用 `timeline.json`。在空目录试剪可先执行 `mcut timeline init --width 1280 --height 720 --fps 30`。将 `render` 返回的 `video` 路径填入 `edit.yaml`。对齐实况的镜头填写全局 `from/to` 和所需的 `audio` 玩家。独立片头省略这两个时间，使用动画全片，自动跳过回放字幕。`mcut anim` 生成无声 MP4，MineCut 拼接时会补静音音轨。

```yaml
scenes:
  - id: intro
    shots:
      - {id: intro_lamp, animation: renders/animations/lamp/render-示例/clip.mp4}
      - {id: reaction, animation: renders/animations/hello/render-示例/clip.mp4, from: 60, to: 62, audio: PlayerA}
```

文件从第 0 秒播放，片段应覆盖所需时长。替换示例路径和玩家 ID 后执行 `mcut timeline build edit.yaml`、`mcut timeline check`、`mcut preview --shot reaction`。单独试剪片头时只保留第一镜，执行 `mcut timeline render -o cut-720p30.mp4` 核验最终帧率和时长。单独交付模型或动画时可直接使用建模命令的输出。
