# 数据 Schema · account / episode / queue / state

> 适用：`NORCY H3数字人口播版` v1.0+ ｜ 全部落在 `clients/<客户>/` 下

各份 JSON 的职责边界（**不要混用**）：

| 文件 | 谁写 | 谁读 | 职责 |
|---|---|---|---|
| `account.json` | agent / 看板 | 后台、看板 | 客户档案：会员档位、并发额度、到期日 |
| `episode.json` | agent（可被看板改若干字段） | 后台、prompt 生成 | 期主数据：**四阶段 stage** / 文案 / 语音 / 切割 / 镜头 / 素材 |
| `queue.json` | 后台 | 后台 | **任务队列，唯一事实来源**，只增不减 |
| `state.json` | 后台 | 看板 | 看板投影（由 queue + episode 重算，**可随时重建**） |
| `index.json` | 后台（`sync_index` 自愈） | 看板 | 历史期索引 —— **只是缓存**，事实是 `episodes/` 目录 |
| `<期>/.hidden` | 后台（删除请求） | 后台 | 「移出历史」标记 —— 有它就不出现在历史列表 |

> `tts` 与 `cuts` **不单独建文件**，它们挂在 `episode.json` 里 ——
> 因为它们描述的是"这一期"而不属于"某一条镜头"（`queue.json` 只装镜头任务）。

---

## 1. `account.json` — 客户档案（**问一次就记住**）

```json
{
  "client": "启元科技",
  "member": true,
  "memberLevel": "plus",
  "maxConcurrent": 3,
  "expireDate": "2026-12-31",
  "askedAt": "2026-09-16 16:45:00",
  "lastConcurrencyFail": null,
  "note": "客户开通了 plus 会员，支持 3 并发"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `member` | bool \| null | `null` = 还没问过（首次建客户时必须问） |
| `memberLevel` | string | `"plus"` / `"ultra"` / `""`。**决定能不能用 Ultra 档**（需 plus 及以上） |
| `maxConcurrent` | int | 后台并行条数。**默认 1（串行）**。撞 814 会自动降级到 1 |
| `expireDate` | string \| null | `YYYY-MM-DD`。距今 ≤5 天 → 看板黄色横幅 |
| `lastConcurrencyFail` | string \| null | 最近一次 814 的时间与原始响应（**跨重启保留提醒**） |

行为：
- `maxConcurrent` 缺失或 ≤0 → 后台按 **1** 处理
- 出现 814 → 写 `lastConcurrencyFail` + 看板横幅
- 看板切档位（`/api/instance`）会同时更新 `memberLevel`

---

## 2. `episode.json` — 期主数据

> 本版（通用版 v1.0）是**四阶段状态机** + **单图槽**，字段与定制版差别较大：
> 新增 `stage` / `script` / `voice` / `tts` / `cuts` / `allowTemplatePrompt`，
> 移除 `audioMode=voice_clone` 分支与 `images.scenes`（本版没有场景图）。

```json
{
  "client": "启元科技",
  "episode": "第01期-智能客服上线",
  "episodeId": "第01期-智能客服上线",
  "createdAt": "2026-09-17 10:31:00",

  "stage": "cuts",
  "script": "每天接进两百多个咨询，一半问题都是重复的。上线智能客服以后，客户三秒就能拿到答案。",

  "aspectRatio": "9:16 (Portrait Widescreen)",
  "maxSegSec": 15.0,
  "instanceType": "plus",
  "workflowId": "2102004118796718081",
  "allowTemplatePrompt": false,

  "hostDesc": "三十岁出头的男性，短发利落，藏青色西装外套",
  "hostDescEn": "a man in his early thirties with neat short black hair, wearing a navy suit jacket",
  "posture": "",

  "images": { "host": "assets/host.png" },

  "voice": { "timbre": "assets/voice.wav", "emo": null, "emoAlpha": 0 },

  "audioMode": "full_track",
  "audio": {
    "mode": "full_track",
    "file": "audio/clone.flac",
    "duration": 30.42,
    "segClips": [
      { "segment": "s1", "file": "audio/s1.wav", "start": 0.0,  "end": 10.18, "duration": 10.18 },
      { "segment": "s2", "file": "audio/s2.wav", "start": 10.18, "end": 20.03, "duration": 9.85 }
    ]
  },

  "tts": {
    "status": "done",
    "taskId": "20551234567890",
    "requestedAt": "2026-09-17 10:32:00",
    "finishedAt": "2026-09-17 10:33:40",
    "file": "audio/clone.flac",
    "expected": 33.0,
    "duration": 30.42,
    "truncated": false,
    "error": null
  },

  "cuts": {
    "confirmed": true,
    "confirmedAt": "2026-09-17 10:41:20",
    "plan": {
      "total": 30.42,
      "hardCut": false, "oversize": false,
      "notes": ["🔍 音频 30.42s · 检出静音段 7 处 · 吸附到真实停顿 2/2 个边界",
                "📦 切 2 段（每段 ≈15.21s）"],
      "segments": [
        { "id": "s1", "start": 0.0, "end": 10.18, "durationSec": 10.18,
          "line": "每天接进两百多个咨询，一半问题都是重复的。",
          "syllables": 22, "hard": false, "flag": "✅",
          "file": "audio/s1.wav", "bytes": 325640,
          "promptEn": "subject_definitions: …（agent 手写的六段式）" }
      ]
    }
  },

  "shots": [
    {
      "id": "s1", "label": "镜1",
      "line": "每天接进两百多个咨询，一半问题都是重复的。",
      "durationSec": 10.18, "syllables": 22,
      "audioFile": "audio/s1.wav",
      "promptEn": "subject_definitions: …（同 cuts.plan.segments[].promptEn）"
    }
  ],

  "plan": { "shotCount": 2 },
  "merge": { "lastOrder": ["s1:v1", "s2:v1"], "output": "成片_v1.mp4" }
}
```

### `stage` —— 四阶段状态机（**唯一事实来源**）

| 值 | 含义 | 进入条件 |
|---|---|---|
| `tts` | ① 生成语音中 | `new_episode.py` 建期时的初始值 |
| `cuts` | ② 等确认切割方案 | `tick_tts()` 下载语音 + `plan()` 完成后自动置 |
| `first` | ③ 首段验证 | 用户点「确认切割方案」后（`confirm_cuts()`） |
| `h3` | ④ 批量生成中 | 点「继续生成剩余」后（`continue_all()`） |
| `done` | ✅ 已完成 | 所有段都有 `done` 版本 |

> 老数据（定制版升级上来）没有 `stage` 字段 → `get_stage()` 会按 `queue`/`shots` 推断，
> **不能直接判死**（升级把客户卡住是最糟的故障）。

### 字段校验

| 字段 | 必填 | 校验 |
|---|---|---|
| `stage` | ✅ | `tts`/`cuts`/`first`/`h3`/`done`；缺失时按 queue/shots 推断 |
| `aspectRatio` | ✅ | **枚举全值**（`9:16 (Portrait Widescreen)` 这类）。传简写会在 RH 参数校验阶段 FAILED |
| `instanceType` | ✅ | `plus` / `ultra`；非法值回落 `plus` |
| `workflowId` | ✅ | 默认 `2102004118796718081`。**取 `/post/<数字>`**，不是 `/workflow/<数字>` |
| `allowTemplatePrompt` | ✅ | `false`（默认）= 必须有 `shots[].promptEn`，否则提交时**自检 FAIL** |
| `dualLock` | 可选 | 🔴 **v1.35（2026-10-27）新增，缺省 = 开**。控制模板是否把 `<Picture 1>` 同时声明为 `[Shot 1]` 的**首帧与尾帧**（并把任务类型写成 `[keyframe completion + audio reuse]`）。实测锁定后镜头静止率 6/6 vs 未锁定 1/5（p=0.0152），详见 `prompt-paradigm.md §2.3`。置 `false` 可回退老写法（复现老期 / 做对照实验）。**手写 `promptEn` 不受此字段影响** —— 手写稿由 `prompt_consistency.py` 判据 3 强制补齐 |
| `images.host` | ✅ | 形象照路径；全流**唯一**图槽（`node36`） |
| `voice.timbre` | ✅ | 音色样本；工作流内只取**前 12s** |
| `voice.emoAlpha` | ✅ | `0` = 不参考情绪（默认）/ `1` = 参考；只在 `voice.emo` 存在时注入 |
| `hostDescEn` | 🔴 强烈建议 | 缺了会回落到中文 → **自检 FAIL**（英文 prompt 混入中文） |
| `shots[].promptEn` | 🔴 必须 | agent 手写的六段式提示词；缺 → 提交被拦（见 `allowTemplatePrompt`） |
| `shots[].durationSec` | ✅ | `[1.0, 15.0]`；`>15` 自检 FAIL。**以真切出的 wav 实测时长为准** |
| `shots[].syllables` | 自动 | 汉字数 + 阿拉伯数字展开音节（`24` = 二十四 = 3） |
| `shots[].line` | ✅ | 本段文案；`promptEn` 里的 `<d>[Chinese]` 必须与之**逐字一致** |
| `audioMode` | ✅ | **恒为 `full_track`**；本版不存在 `voice_clone`（`/api/mode` 会 400 拒绝） |
| `voiceMode` | ✅ | `clone`（默认，音色样本→云端克隆）/ `direct`（客户上传的成品语音，2026-09-23 加）。**缺字段按 `clone` 解释** |
| `speech` | direct 必有 | `{source:"upload", file:"assets/xxx.wav", textSource:"user"|"asr", text:"…", asr:{...}, duration, preparedAt}`；clone 期为 `null` |
| `tts.kind` | — | `user_voice` = 这期的音轨是客户上传的，**没有克隆任务**（`submit_tts()` 会直接拒绝） |

### `audio` 对象

| 字段 | 说明 |
|---|---|
| `mode` | 恒为 `full_track`（与顶层 `audioMode` 同步） |
| `file` | 整条克隆音频（FLAC 优先；相对期目录或绝对路径均可） |
| `duration` | 整条时长；由 `plan()` 写入 |
| `segClips[]` | **每段切片**：`{segment, file, start, end, duration}`。`build_nodes()` 靠它把 `node34` 绑到正确的 `audio/sN.wav` |

### `tts` 对象

由 `submit_tts()` / `tick_tts()` 维护（**不进 `queue.json`**，因为它不是"一条镜头"）：

| 字段 | 说明 |
|---|---|
| `status` | `None`（未提交）/ `submitted` / `running` / `done` / `failed` |
| `truncated` | `true` = 实测时长明显短于预估 → 文案被 `max_mel_tokens` 截断，看板会亮黄条 |
| `file` | 下载回来的音频（FLAC 优先，其次 wav/m4a/mp3） |

### `cuts` 对象

| 字段 | 说明 |
|---|---|
| `confirmed` | 用户是否点过「确认切割方案」 |
| `plan` | `plan_cuts.plan()` 的完整返回（含 `segments`/`notes`/`hardCut`/`oversize`） |
| `plan.segments[].promptEn` | agent 在 `cuts` 阶段就能写提示词的地方（`write_prompts.py` 会同步写 `shots`） |

> ⚠️ `write_prompts.py` **同时**写 `cuts.plan.segments[].promptEn` 与 `shots[].promptEn`，
> `to_episode()` 会把段上的 `promptEn` 透传进 `shots` —— 所以任何时点写都安全。
> 详见 SKILL.md 的闸门说明。

---

## 3. `queue.json` — 任务队列（**唯一事实来源**）

```json
{
  "episode": "第01期-智能客服上线",
  "tasks": {
    "s1__v1": {
      "key": "s1__v1",
      "shotId": "s1",
      "vid": "v1",
      "status": "done",
      "taskId": "20461234567890",
      "instanceType": "plus",
      "createdAt": "2026-09-16 16:32:10",
      "submittedAt": "2026-09-16 16:32:11",
      "finishedAt": "2026-09-16 16:38:14",
      "file": "videos/s1_v1.mp4",
      "error": null,
      "costCoin": 176,
      "costTimeSec": 305,
      "retries": 0,
      "failCode": null,
      "note": ""
    }
  }
}
```

| 字段 | 说明 |
|---|---|
| `key` | `<shotId>__<vid>`，全局唯一 |
| `vid` | `v1` / `v2` / `v3`…（`next_vid()` 取已有 max+1，**永不覆盖**） |
| `status` | `queued` / `submitted` / `running` / `done` / `failed` / `blocked` |
| `taskId` | RH 任务号。**持久化的意义 = 重启后能接着轮询而不重提交** |
| `file` | 相对 episode 目录的路径（`videos/s1_v1.mp4`） |
| `retries` | 仅 814 重排队时递增，上限 2 |
| `failCode` | 414/810/803/805 等 |

> ⚠️ **不要手工删任务条目**（除非确实要清理）。删了 = 后台认不出这条，历史版本就丢了。
> 想重跑就追加新版本，不是覆盖老记录。

---

## 4. `state.json` — 看板投影

```json
{
  "episode": "第01期-智能客服上线",
  "client": "启元科技",
  "heartbeat": "2026-09-16 16:40:39",
  "updatedAt": "2026-09-16 16:40:39",
  "audioMode": "voice_clone",
  "instanceType": "plus",
  "banners": [],
  "shots": [
    {
      "id": "s1", "label": "镜1",
      "line": "每天接进两百多个咨询…",
      "durationSec": 12.0, "syllables": 56,
      "selectedVersion": "v1",
      "versions": [
        { "vid": "v1", "key": "s1__v1", "status": "done",
          "file": "videos/s1_v1.mp4", "taskId": "2046…",
          "instanceType": "plus",
          "createdAt": "2026-09-16 16:32:10",
          "finishedAt": "2026-09-16 16:38:14",
          "costCoin": 176, "costTimeSec": 305,
          "error": null, "progress": "", "retries": 0 }
      ]
    }
  ],
  "merge": {
    "status": "done",
    "order": [{ "shotId": "s1", "vid": "v1" }],
    "output": "videos/成片_v1.mp4",
    "history": [{ "file": "videos/成片_v1.mp4", "at": "2026-09-16 16:45:02", "n": 1 }]
  }
}
```

- **可随时重建**：`rebuild_state()` 由 `episode.json` + `queue.json` 重算，删掉它不影响任何事
- `progress` 是**运行时算的**（`已等 N 分`），不落盘语义
- `banners[]` 由后台按 `paused` / `degraded` / 会员临期生成，看板直接渲染

> 🔴 `rebuild_state()` 遇到**不存在的期**（`episode.json` 缺失）时直接返回空 state，
> **不建目录、不写历史** —— 只读路径不能有副作用。

---

## 5. `tasks/<key>.json` — taskspec 快照（排错用）

每次提交前落一份，含完整 `prompt` + `nodes` + `instanceType` + `durationSec`：

```json
{
  "project": "启元科技-第01期-智能客服上线-s1",
  "workflowId": "2099761270269505537",
  "instanceType": "plus",
  "aspectRatio": "9:16",
  "durationSec": 12.0,
  "prompt": "subject_definitions:\n…",
  "nodes": [
    { "nodeId": "14", "fieldName": "image", "fieldValue": "…/assets/host.png" },
    { "nodeId": "13", "fieldName": "image", "fieldValue": "…/assets/scene_office.png" },
    { "nodeId": "68", "fieldName": "image", "fieldValue": "…/assets/host.png" },
    { "nodeId": "73", "fieldName": "image", "fieldValue": "…/assets/host.png" },
    { "nodeId": "115", "fieldName": "audio", "fieldValue": "…/assets/voice_30s.wav" }
  ]
}
```

出问题时：① 看它的 `prompt` 是否符合范式 ② 看 `nodes` 的 5 个槽是否都有值且路径正确
③ 对比 `submittedAt` 与 RH 端任务详情。

---

## 6. `index.json` 与 `.hidden` — 历史列表怎么算出来的

### `index.json`

```json
{
  "client": "启元科技",
  "episodes": [
    {
      "episode": "第01期-智能客服上线",
      "createdAt": "2026-09-16 17:00",
      "shotCount": 2,
      "doneCount": 0,
      "updatedAt": "2026-09-16 17:31:02"
    }
  ]
}
```

- 按 `updatedAt` **倒序**（看板直接顺序渲染，不再排序）
- 里面只有「一眼能显示完」的汇总字段，真正的数据在 `episodes/<期>/` 下
- 🔴 **它是缓存，不是事实**。`sync_index()` 会在打开看板时**全量对齐**、每个 tick 与 `/api/state` **校验一次**：
  目录里有而索引里没有的期 → 补进去；索引里有而目录里没有的 → 剔出去
- 所以 `index.json` **删掉也安全**（会自动重建）；但**别手工往里塞不存在的期**

### `.hidden` —「移出历史」标记

- 位置：`episodes/<期>/.hidden`，内容是移出时间
- 效果：`episodes(visible=True)` 跳过它 → 不进历史列表、不参与调度、不出现在看板
- **视频文件一个都不动**（`videos/`、成片、`episode.json` 全留着）
- 找回：删掉这个文件，或调 `POST /api/unhide {ep}`
- 🔴 **为什么必须有这个标记**：只删 `index.json` 里的条目的话，下次索引被清空（或被重建）时，
  目录会被 `sync_index` 又扫回历史 —— 也就是**删了又活**。想「移出历史」必须落一个盘上可见的标记。
- 彻底删除（`purge=true`）才是 `rmtree` 整个期目录，那时不会有 `.hidden` 残留

### 删除前置校验（避免烧钱）

`POST /api/delete` 在动手前会数一遍该期的任务：

| 在途任务数 | 行为 |
|---|---|
| 0 | 正常执行 |
| >0 且没传 `force` | 返回 **409** + 提示「还有 N 条在排队/生成中」，**不动任何文件** |
| >0 且传了 `force` | 照删（调用方自己承担「已提交任务变孤儿」的后果） |

任务一旦 `submitted` 出去，钱就已经花了；删掉它只会得到一个**下载不回来的孤儿任务**。
所以默认拦下，而不是默默删。
