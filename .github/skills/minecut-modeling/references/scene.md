# 方块场景格式

每个 `animations/<id>.json` 都是完整的 UTF-8 JSON。文件名使用中文、字母、数字、下划线或短横线。贴图路径相对执行 `mcut` 时的目录。`seconds` 为正数，`actors` 和 `blocks` 至少提供一项内容。字段名拼写错误会在 `mcut anim check <id>` 返回。

## 示例：会打开的盒子

执行 `mcut anim init box --template block`，用下方内容替换 `animations/box.json`，然后 `mcut anim build box` 和 `mcut anim preview box`。盖子的原点在后边缘，锁扣跟随盖子。

```json
{
  "seconds": 2,
  "camera": {"yaw": 30, "pitch": 20},
  "background": "#182944",
  "blocks": [
    {"name":"case", "position":[0,0,5], "size":[16,12,10], "color":"#A45024"},
    {"name":"inset", "position":[0,0,10], "size":[14,10,0.2], "color":"#482D29"},
    {"name":"lid", "position":[0,6,10], "offset":[0,-6,1.5], "size":[16,12,3], "color":"#F1A349"},
    {"name":"clasp", "parent":"lid", "position":[0,-12,0], "size":[3,1,4], "color":"#37DEC9"}
  ],
  "tracks": {
    "lid": [
      {"at":0, "rotation":[0,0,0]},
      {"at":0.2, "rotation":[0,0,0]},
      {"at":0.7, "rotation":[-105,0,0]},
      {"at":1, "rotation":[-90,0,0]}
    ]
  }
}
```

## 坐标和层级

- 16 单位等于 1 格，角色高 32 单位。正视时 X 正向在画面右侧，Y 正向往远处，Z 向上。角色面向 −Y。把零件底面放在 0，中心高度就是高度的一半。建模时避免不同颜色的可见面完全重合，容易闪烁。
- `blocks` 按顺序定义。每项提供唯一的 `name`、正尺寸 `size: [宽,深,高]`，以及十六进制 `color` 或 `texture`。名字可包含下划线，不含点。`root` 是整个模型的原点。
- `"texture": "art/tile.png"` 将整张 PNG 按最近邻采样贴到六面，支持透明像素。贴图会打包进 BLEND 和 GLB。只想在前面贴图时，增加一个独立薄片，放在前表面稍外侧。`"emission": 0.7` 使材质自发光，适合灯芯或眼睛，默认 0。
- `parent` 默认 `root`，也能写先前的方块、角色或关节名。`position` 是相对父原点的枢轴，`offset` 是方块中心相对自身枢轴的偏移。`rotation` 是局部 XYZ 欧拉角，单位度。这三项均默认 `[0,0,0]`。子件跟随父级平移和旋转，坐标从父枢轴起算。
- `tracks` 用部件名、关节名或 `root` 作键。关键帧的 `at` 是总时长的比例（0 到 1，严格递增），另填 `position`、`rotation` 或两项。数值为局部绝对值，线性插值。停顿用连续两个相同姿势。转台写 `root` 的 Z 角从 0 到 360。
- 循环播放用 `mcut anim init lamp --template block --loop` 或在 JSON 顶层设 `"loop": true`。给 `at: 0` 和 `at: 1` 配闭合姿势。两秒 30 fps 的视频输出 60 帧，闭合键在第 61 帧，GLB 保留该键。普通模式首尾键在第 1、60 帧。采样时长按完整帧向上取整，以输出 JSON 的 `seconds` 为准。
- `camera` 采用正交自动构图。默认 `yaw: 24`、`pitch: 13`、`zoom: 1`。`yaw: 0` 朝正面，正值从 +X 侧看，`pitch` 越大俯角越高。`target` 可填世界坐标，例如头部中心 `[0,0,28]`。放大用 `zoom: 1.5`，留白用 `0.8`。自动构图采样整段动作，快速运动或特写请看预览检查边界。
- `background` 可填 `"#182944"` 这样的摄影棚地面色，或 `"transparent"`。透明模式的 `build` 会输出透明主视图，`preview` 和 `render` 会保留从 `frame_0001.png` 开始的序列。拼图会衬底，MP4 为无声 H.264。

## 角色和手持物

每个 `actors` 元素提供 `name`，可选 `position`（脚底）、`rotation`、`scale`（正数，默认 1）、`skin`、`slim` 和 `action`。`skin` 留空使用内置机器人，玩家请使用完整 64×64、旧版 64×32 或整数倍 PNG。旧版左右肢体镜像，现代皮肤支持外层和三像素细手臂 `"slim": true`。

多人示例。下面的两个角色各站一侧，小机器人缩放至 60%，附在它关节上的方块也会一起缩放。

```json
{
  "seconds": 1.5,
  "actors": [
    {"name":"host","skin":"host.png","slim":true,"position":[-10,0,0],"action":"celebrate"},
    {"name":"bot","position":[10,0,0],"scale":0.6,"action":"celebrate"}
  ]
}
```

`mcut anim init hi --player PlayerA` 根据项目玩家 ID 查找 `skins/PlayerA.png`，再从 Flashback 录像里查皮肤地址，首次下载会缓存。缺皮肤时可直接传 `--skin`。头像裁剪图无法提供全身纹理。

```json
{
  "seconds": 2,
  "actors": [{"name":"host","action":"wave","position":[0,0,0]}],
  "blocks": [
    {"name":"flagpole","parent":"host.arm_l","position":[0,-3,-7],"size":[1,1,18],"color":"#EEF3FF"},
    {"name":"flag","parent":"flagpole","position":[5,0,6],"size":[9,1,6],"color":"#FF6145"}
  ],
  "tracks": {
    "host.arm_l":[{"at":0,"rotation":[-40,0,0]},{"at":1,"rotation":[-60,0,0]}]
  }
}
```

- 动作有 `wave` 挥手、`idle` 环视、`shocked_turn` 突然回头、`celebrate` 欢呼、`walk` 原地走及 `still` 静止。行进时在角色名上再加位移轨迹。
- 关节用 `角色名.head`、`.body`、`.arm_r`、`.arm_l`、`.leg_r`、`.leg_l`。r/l 指角色自己的右/左。头绕颈部、手臂绕肩、腿绕髋关节转。手在肩下约 8 单位。所有关节直接挂到角色原点，转动整个角色请用角色名。
- 自定义关节轨迹覆盖该关节的预设动作，其他关节照常播放。`"tracks": {"host.head": []}` 可以单独取消头部运动。角色采用可编辑的刚性部件层级，直接在 Blender 大纲视图中选中相应对象修改。
- `build` 的 GLB 只含模型、纹理和关键帧，.blend 还带摄影棚、相机和灯光。手工精修使用 .blend 的另存副本，后续 JSON 生成会重新布景。要用 Blender 继续渲染副本，可在 PowerShell 用 `$tools = mcut anim doctor | ConvertFrom-Json`，再执行 `& $tools.blender -b .\custom.blend -o //custom_frames/frame_ -F PNG -a`。
