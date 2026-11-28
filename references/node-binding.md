# H3 节点绑定 · 通用版（两条工作流）

> ⚠️ **本文件已按「NORCY H3 数字人口播版 v1.0」重写。**
> 如果你在别处看到「5 槽映射 / node14=host / node13·68·73=场景图 / node98·99」——
> 那是**房产版与定制版**的 `2093155536597512194` / `2092960136976494593` 工作流，
> **在本技能完全不适用**。本技能用的是下面这两条 workflowId。
>
> 权威来源：`tools/h3_common.py` 里的 `H3_NODES` / `TTS_NODES` 常量。
> 本文档与代码不一致时，**以代码为准**，并回来修文档。

---

## 0. 两条工作流

| 用途 | workflowId | 名称 | Python 常量 |
|---|---|---|---|
| 语音克隆 | `2100559046238621698` | NORCY自用 IndexTTS2 带情绪参考 | `TTS_WORKFLOW_ID` / `TTS_NODES` |
| 数字人出片 | `2102004118796718081` | NORCY H3 数字人口播版-仅供 agent | `H3_WORKFLOW_ID` / `H3_NODES` |

---

## 1. 语音克隆流节点表

```python
TTS_NODES = {
    "timbre": ("13", "audio"),   # LoadAudio                 音色样本
    "text":   ("14", "value"),   # PrimitiveStringMultiline  口播文案
    "emo":    ("41", "audio"),   # LoadAudio                 情绪参考音频（可选）
    "alpha":  ("12", "emo_alpha"),    # IndexTTS2Run        情绪参考权重
    "alpha2": ("12", "emo_alpha_s2"), # IndexTTS2Run        同上（第二段）
}
```

| Node | 字段 | 绑定什么 | 坑 |
|---|---|---|---|
| **13** | `audio` | 音色样本（10~20s 最佳） | 工作流内 `AudioCrop` 写死 `0:00 ~ 0:12`，**只取前 12s** |
| **14** | `value` | 口播文案全文 | `max_mel_tokens = 1500` ≈ 60s 中文；超出**静默截断** |
| **41** | `audio` | 情绪参考音频（可选） | 工作流本身挂了一条示例音频，但**默认不生效**（见下） |
| **12** | `emo_alpha` / `emo_alpha_s2` | `0` 或 `1` | **0 = 不参考（默认）**，1 = 参考 |
| 37 / 38 | — | `AudioCrop` | 音色与情绪参考都裁到前 12s |
| 17 / 39 | — | `SaveAudio`(FLAC) + `SaveAudioMP3` | **优先取 FLAC**，再切割不二次损伤 |

### 1.1 情绪参考怎么开（用户 2026-09-17 定的规则）

默认状态：工作流里 `#41` 挂着一条音频，但 `#12` 的 `emo_alpha = 0`，**等于不参考**。

- 用户**没给**情绪参考音频 → 什么都不用做（`emoAlpha` 为 `None`，不注入该参数）
- 用户**给了**情绪参考音频 → 传 `#41` **并且**把权重设成 `1`：

```bash
python tools/tts_clone.py --timbre 音色.wav --text-file 文案.txt \
    --emo 情绪参考.wav --emo-alpha 1 --out-dir out/tts
```

> 只传 `--emo` 不给 `--emo-alpha 1` 是**无效**的（权重还是 0）。
> `tts_clone.build_spec()` 的逻辑：`"emoAlpha": int(emo_alpha or 0) if emo else None`
> —— 没给情绪音频就**完全不注入权重**，避免覆盖工作流默认值。

---

## 1.5 🔴 这条流有几个「图片插槽」？（2026-09-21 实测，别再猜）

**结论：只有 1 个 —— 而且不是"有个开关没打开"，是图结构里就只有一个。**

```
node 36  LoadImage   →   node 42  MiniMaxH3ReferenceToVideo
                          inputs: ref_images.ref_image_0   ← 全流唯一 ref 图入口
```

`getJsonApiFormat` 只读探针实测（`data.prompt` 就是整张图）：

| 工作流 | 节点数 | `LoadImage` | 模型节点的 ref 槽 | 槽数 |
|---|---|---|---|---|
| **通用版（现役）** `2102004118796718081` | 33 | **只有 `36`** | `ref_image_0` | **1** |
| 通用版（旧，2026-09-21 换代前） `2100570556876808194` | 31 | 只有 `36` | `ref_image_0` | **1** |
| 8/28 定制版 `2093155536597512194` | 47 | `68 / 73 / 98 / 13 / 14` | `ref_image_0 … ref_image_4` | **5** |
| 访谈专用 `2093889675881701378` | 45 | `68 / 13 / 14` | `ref_image_0 … ref_image_2` | **3** |

**要点 / 别踩的坑**
- **模型节点本身支持多槽**（上面那两条流就是活证据）→「能不能多图」不是模型限制，
  **是这条流没接线**。
- **OpenAPI 只有三件事**：上传素材、提交任务、查询任务 ——
  **没有任何"改工作流"的接口**。所以 **agent 无法"自己开插槽"**；
  要加槽只能在**平台的网页工作流编辑器**里加一个 `LoadImage`，
  把它连到 `ref_images.ref_image_1`，再**重新导出 api.json**（工作流换代时 SKILL.md 会记下来）。
- 客户给了多张图，按推荐度三条路：
  1. **换流**（最快最稳）：走 5 槽 / 3 槽那两条流 → 只需改 `h3_common.H3_NODES` 映射
     ＋ prompt 里补 `<Picture 2>/<Subject 2>`。
     ⚠️ **必须拿到那条流的 api.json 实锤**（节点 ID 一条流一个样，**禁止猜**）。
  2. **给本流加槽**（一次性、手工/半自动）：网页编辑器加 `LoadImage` → 连线 → 重导 api.json
     → 同步改 `H3_NODES` 与本节表格。
  3. **不用多图**：本版范式是「**形象照自带环境**」，多数情况下挑一张就够；
     真要「人物 × 场景分离」那是**房产版/定制版**的范式。
- ⚠️ **多图 = 显存压力更大**（第02期 s2 的 `torch.OutOfMemoryError` 已演示过一次），
  槽多 + 单镜长时优先 `ultra` 档或把单镜拆短。

**怎么自己数（只读、零成本、不提交任务）**
```bash
python tools/probe_workflow.py --workflow <id> --save _diag/api.json
# 数 data.prompt 里的 LoadImage 节点数 / 模型节点 inputs 里 ref_images.* 的键数
```

## 2. 数字人出片流节点表

```python
H3_NODES = {
    "audio":    ("34", "audio"),        # LoadAudio              本段口播音轨
    "image":    ("36", "image"),        # LoadImage              形象照（全流唯一图槽）
    "aspect":   ("61", "aspect_ratio"), # ResolutionSelector     画幅
    "prompt":   ("95", "value"),        # PrimitiveStringMultiline
    "duration": ("85", "duration"),     # TrimAudioDuration
    "length":   ("71", "expression"),   # ComfyMathExpression    帧数（自动）
}
```

| Node | 字段 | 绑定什么 | 坑 |
|---|---|---|---|
| **34** | `audio` | **本段切出来的克隆音轨**（`audio/s1.wav` …） | 是**最终音轨 1:1 复用**，不是参考音色 |
| **36** | `image` | 用户形象照 | **全流唯一图槽**；本流**没有场景图** |
| **61** | `aspect_ratio` | 画幅枚举全值 | 简写会在**参数校验阶段** FAILED |
| **95** | `value` | agent 现写的六段式 prompt | 不是模板；没写会被自检硬拦（**换代后 89→95**） |
| **85** | `duration` | 本段音频**真实时长** | 只做**截断**，填小了会剪尾音 |
| **71** | `expression` | `max(5, round(a*24)) + (5 - (…%17)) % 17 + 24` | `values.a ← node73`，**自动算帧** |
| 73 | — | `ComfyNumberConvert ← 72 SoundFlow_GetLength ← 85` | 帧数链路的源头 |
| 65 | — | `VHS_VideoCombine` | 24 fps |

### 2.1 音频 → 时长 → 帧数 三联（**本版最关键的联动**）

```
node34 音频 ──▶ node72 量长度 ──▶ node73 ──▶ node71 算帧 ──┐
                                                            ├──▶ 出片
node85 duration（agent 填）─────────────────────────────────┘
```

- `node85.duration` **只做截断**：填 10.0 而音频实际 12.3s → 尾音被剪掉 2.3s
- 帧数由 `node71` 从**音频真实长度**推算 → 若 `duration` 与音频不一致，
  画面长度与音频长度会出现**系统性偏差**
- 所以提交前有**硬校验**（`build_prompt.self_check` 第 10.5 条）：

```python
DUR_MATCH_TOL = 0.15     # 秒
assert abs(shot["durationSec"] - audio_duration(seg_wav)) <= DUR_MATCH_TOL
```

超出容差直接 **FAIL，不提交**（省一次白跑）。`write_segments()` 会以
**真切出来的文件时长**回填 `durationSec`，所以正常链路下天然一致。

### 2.2 与「定制版」的根本差异（别搬错逻辑）

| 维度 | 定制版（5 槽） | **本版（单槽）** |
|---|---|---|
| 图槽数量 | 4~5 个（14/13/68/73/98/99） | **只有 1 个（node36）** |
| 空槽处理 | 「槽位必满」，空槽填形象照防残留图污染 | **不存在空槽问题**，无需填充 |
| 场景图 | 有，3~4 张 | **没有**，环境完全由形象照自带 |
| 音频语义 | 两种（参考音色 / 语音朗读） | **恒为 1:1 复用**克隆音轨切片 |
| 提示词来源 | 可用内置模板 | **必须 agent 现写**（缺则拦） |

> 定制版为什么必须填满槽位：空槽不会自动清空，工作流里挂着的上一单残留图会被当参考送进去。
> 本版只有一个图槽，**每次提交都会显式覆盖 node36**，所以那个风险不存在 ——
> 不要因为"看不到填满"就怀疑配置错了。

---

## 3. 画幅枚举（`ASPECT_ENUM`）

`ResolutionSelector.aspect_ratio` **只认带英文后缀的全值**：

```
1:1 (Square)
2:3 (Portrait Photo)
3:2 (Photo)
3:4 (Portrait Standard)
4:3 (Standard)
9:16 (Portrait Widescreen)      ← 本版默认
16:9 (Widescreen)
21:9 (Ultrawide)
```

- 传 `'16:9'`（简写）**不会报参数错误**，但任务会在**参数校验阶段** FAILED：
  `prompt_outputs_failed_validation` —— 任务照常创建、看着像成功，最容易误判
- 代码里所有入口都过 `resolve_aspect()`：
  简写（`9:16`）、中文别名（`竖屏`/`横屏`）、带后缀全值 → 统一归一
- 非法值：`die_on_bad=True` 时直接报错（不让它带着错误值提交）

### 3.1 自动判定（`pick_aspect_from_image`）

零依赖读图片文件头（PNG / JPEG / BMP / GIF / WebP），按**对数距离**取最近枚举：

```python
pick_aspect_from_image("形象照.png")   # → ("3:4 (Portrait Standard)", "完全匹配")
```

为什么用对数距离而不是线性距离：视觉上 1:1 → 4:3 的"变化感"远比 16:9 → 21:9 强烈，
线性距离会把 16:9 判成 21:9。实机验证：`900×1200 → 3:4 (Portrait Standard) · 完全匹配`。

`new_episode.py --aspect auto`（默认）即自动判定。

---

## 4. `submit_h3.py` 的阶段化注入

同一个脚本服务两条工作流，靠 `phase` 切换节点表：

```python
phase = "tts"   →  prompt 槽 = node14（文案），不注入画幅/duration
phase = "h3"    →  prompt 槽 = node95（提示词），注入 node61 画幅 + node85 duration
```

调用链：

```
Studio.submit_tts()   → phase="tts" → SUB.build_node_info(spec, …) → create
Studio.submit_one()   → phase="h3"  → SUB.build_node_info(spec, …) → create
```

**`instanceType` 只能出现在 create 的顶层参数**，写进 `nodeInfoList` 会报 `805`。
代码里由 `create_task_raw(api_key, workflow_id, node_info, instance_type)` 统一处理。

---

## 5. 怎么验证映射没漂移（**只读、零成本**）

**永远不要用 create 当探针** —— 它会真提交任务、真扣费（无论参数是否合法）。

```bash
# 单条
python tools/probe_workflow.py --key <apiKey> --workflow 2102004118796718081

# 两条一起（技能内登记的全部）
python tools/probe_workflow.py --key <apiKey> --all

# 顺便把线上 api.json 存下来，便于 diff
python tools/probe_workflow.py --key <apiKey> --all --out out/api/
```

它做三件事：
1. `POST https://www.runninghub.cn/api/openapi/getJsonApiFormat`（只读）
2. 校验 `code == 0`（能证明 workflowId 有效 + key 有权限）
3. 用 `EXPECT` 表对**关键节点字段**做**漂移检测**：
   node34.audio / node36.image / node61.aspect_ratio / node95.value /
   node85.duration / node71.expression / tts 侧 13/14/41/12

返回 `code != 0` 时按下面处置：

| code | 含义 | 处置 |
|---|---|---|
| `806` | Key 无效 | 换 key |
| `810` | workflowId 无效 | 核对 ID（`/workflow/<id>` 是运行副本，提交必 810） |
| `816` | 企业 Key 额度耗尽 | ⚠️ 上传阶段会渲染成「API Key 不存在」，别误判成 key 写错 |
| `1004` | Key 有效 | 正常 |

> 探测 key 是否有效/有额度，可以用**纯数字假 taskId** 打 `/openapi/v2/query`（无副作用）。
> ⚠️ taskId 传非数字会返 `1007 failed to parse request body` —— 鉴权根本没走到，
> 别把这个当结论；`apiKey` 必须放**请求头**，放 body 不生效。

---

## 6. 官方文档锚点

| 主题 | 位置 |
|---|---|
| 双引号 = 屏幕文字（字幕元凶） | 官方 `base-en` §4.5。**`<d>` 内部不算豁免**（2026-09-18 实锤） |
| Ref2VA 六段式结构 | `h3-prompt-writing` 技能 + `references/prompt-paradigm.md` |
| `<d>[Chinese]` 逐字容器 | 同上 |
| 音频复用 / `voice clone` 的区别 | `references/prompt-paradigm.md` |

---

## 7. 常见误判（照着排除）

| 症状 | 真因 | 排查 |
|---|---|---|
| `SUCCESS` 但拿不到 URL | key 属于**另一个账号**（静默空跑） | 看 `consumeCoins` 是否极小 + 核对 key 归属 |
| 任务成功但 `prompt_outputs_failed_validation` | 画幅传了简写 / 枚举非法 | 走 `resolve_aspect()` |
| 画面莫名出现字幕 | prompt 里有引号 —— **包括 `<d>` 内部的**（`<d>` 不豁免） | 全删（`write_prompts.py` / 提交路径会自动剥并告警）。⚠️ 引号是**概率性**触发，剥了仍可能出 → 出片后跑 `check_frames.py` 抽帧自检兜住 |
| 同一镜重跑，**背景变了**（暗房间→白房间） | `<Subject 2>` 只写了抽象指代（`the setting visible behind the host in <Picture 1>`）→ H3 参考生成非首帧锁定，每次自由想象 | 往 `episode.json` 写 `envDescEn`（写实描述），`env_def()` 自动接三处；量化看 `check_frames.py` 的上部灰度差（阈值 ±35） |
| 尾音被剪 / 末尾黑屏 | `duration` ≠ 音频真实时长 | 自检第 10.5 条；确认走 `write_segments` 回填 |
| 口型对不上、音色被换 | prompt 里写了 `voice clone` | 改 `fully_copy` / `audio reuse` |
| 语音比文案短 | `max_mel_tokens=1500` 截断 | 拆期 / 缩短文案（单条 ≈400 字内） |
| 第 N 段一直失败 | 该段 prompt 或文案有硬伤 | 卡片看 `error`；`↻ 再跑一版` |
