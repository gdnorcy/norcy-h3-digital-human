# 固定机位口播范式（通用版唯一权威记录）

> 生成器：`tools/build_prompt.py` ｜ 校验：同文件 `self_check()`（见 §5）
> **提示词作者**：agent 调 `h3-prompt-writing` 技能现写，落到 `shot.promptEn`
> （`build_prompt()` 内置的六段式模板仅在 `allowTemplatePrompt=true` 时兜底）
> 本文件与生成器实现**必须保持一致**；改生成器就要同步改这里。
>
> 节点映射看 `references/node-binding.md`（本版是**单图槽**，不是 4/5 槽）；
> 切割规则看 `references/segmentation-rules.md`。

---

## 0. 一句话

**固定机位单镜 + 官方六段式 + 音频 1:1 复用/克隆 + `<d>[Chinese]` 逐字 + 0 双引号 + 0 自造约束块
+ 画面一致性三连（色彩 / 构图首末帧 / 机位距离）+ 静止声明**基本只一句**
（中文写法见 §2.2；v1.33 起影调首句的风格词里还有一处「固定镜头」，属**已知并接受**的第二处）。**

每个镜头 = **一个独立提交单元** = 一份完整六段式 prompt + 一份节点绑定。
多镜之间各自独立生成，最后按客户勾选顺序合并 —— 好处是**单条重跑只花一条的钱**。

---

## 1. 六段式（顺序固定，缺一不可）

```
subject_definitions:
summary:
retention_analysis:
detailed_description:
overall_soundscape:
non_diegetic_music:
```

---

## 2.0 🔴 为什么「越写别动，镜头越动」（2026-09-28 用户实锤，**改任何静止句前先读这节**）

> 用户原话：「现在的提示词堆叠了太多固定镜头的词，稀释了权重，导致镜头还是在运动。」

**实测量化**（旧模板跑 `build_prompt()` 一份完整 prompt）：全篇"静止"类表述 **19 处**
（静止同义词 15 + 首末帧锚 4），其中 `detailed_description` 的机位句 **35 词里塞了 6 个同义词**
（`locked off` / `fixed tripod` / `one fixed position` / `held completely steady` /
`Static Shot` / `remain still`）。

**三条成因**（叠加在一起才是 09-26 量到 25~33% 漂移率的全貌）：

| # | 成因 | 机制 |
|---|---|---|
| ① | **同义反复** | 同义词**不累加**约束力。它只挤掉"人物 / 环境 / 表演"这些**有效条件**的 token 预算，等于用一半篇幅说一件模型已经知道的事。 |
| ② | **`camera` 语义节点被反复激活** | 全篇 20 次提到镜头 → `camera` 与"运动"在训练数据里天然同现（运镜描述里 camera 是主语）→ 正好和「静图 + 音频 = Ken Burns 缓慢推近」的先验共振。 |
| ③ | **主动要求主体做手势** ⭐ | 旧句 `He presents with small, natural hand gestures`。模型对"**主体**在动"和"**镜头**在动"**没有强区分** —— 你要求了画面里有运动，它就顺带给运动"配"上推拉。**这条最可能是真凶。** |

**用户那版提示词真正有效的地方**（不是它那 16 行 `NO CAMERA MOVEMENT`，那些反而有害）：
把**手和躯干全锁死**、`Only natural facial performance is animated`、
`S1 remains at exactly the same scale and position in the frame`、
`Head movement must remain minimal and must never change the framing or cause the body to shift`
（最后一句把"头动"和"构图/身体"**绑**起来，是最有价值的一句）。

**治本三条**（本次已落地）：

1. **静止锚一处说清** —— 只留自检要的 `locked off` + 官方词表的 `Static Shot`，别处不复述；
   → **中文稿的落地写法见 §2.2**：`detailed_description` 里一句
   `摄影机全程保持固定镜头。`，`summary` 一个镜头词都不写
   （v1.33 起影调首句的风格词另含一处「固定镜头」，见 §2.2 的 v1.33 补充）；
   🔴 **镜头与景别本身也不单独描述** —— 只写 `机位和景别保持与<Picture 1>一致`（v1.33）；
2. **锁主体，而不是锁镜头** —— 手 / 躯干 / 髋全静止，只留面部微表演；
3. **用可校准的几何量替代抽象形容词** —— 依据 `tools/measure_camera_drift.py` 结论 ③：
   "光写'同景别 / 保持构图'这种**抽象目标**，模型会在整条片子里慢慢找目标，
   看起来就是轻推/轻拉" → 所以写**尺度 / 位置 / 头顶余量 / 左右间距**。

> ⚠️ **别学它写否定清单**：`NO ZOOM` 里的 `zoom`、`NO PAN` 里的 `pan` —— 文本编码器**不理解否定**，
> 这些词照样进上下文，等于给模型递了一份**运镜菜单**。实测那份 prompt 会被自检
> 第 3 条（`camera movement` / `dolly` / `orbit` / `pan` / `zoom`）和第 8 条（`must remain`）
> 双双判 **FAIL** —— 这不是自检太严，是那套写法本身就不该进 RH。

---

## 2. 标准句（常量，不要随手改）

```python
# 🔴 2026-09-28：17 词 / 2 个锚（自检要的 locked off + 官方词表的 Static Shot）。
#    旧句 35 词 / 6 个锚 —— 见 §2.0。
STATIC_CAM_EN = ("The camera stays locked off on a fixed tripod and holds a Static Shot "
                 "throughout the clip.")

# 🔴 2026-09-28：**不再主动要求手势**（旧句 presents with small, natural hand gestures
#    是镜头漂移真凶，见 §2.0 ③）。一律"照形象照锁姿势"。
#    需要手势时由 `shot.motionEn` 显式给（agent 按文案设计，见 §6.1）。
MOTION_EN = ("{He} stays in exactly the pose shown in <Picture 1>, keeping {his} torso, "
             "shoulders, hips, arms and hands in the same position, with only the faintest "
             "natural finger movement.")

# 🔴 2026-09-28：旧句硬编码 `framed from the chest upward` —— 与规矩 3.5 ④
#    「**景别照原图**、别默认套胸上特写」直接打架，而且会催出"整条片子慢慢往胸上推"。
POSITION_EN = "framed as in <Picture 1>"

# 可校准的几何锚点（治"模型全片慢慢找目标"）—— **只在 detailed_description 出现一次**
GEO_ANCHOR_EN = ("S1 keeps exactly the same scale and position in the frame as in <Picture 1>, "
                 "with the same margin above {his} head and the same spacing to the left and "
                 "right edges of the frame.")

# 面部微表演（吸收用户那版 SUBJECT MOTION 的内核）
# ⚠️ 用户原句写的是 `must remain` —— 那是自检第 8 条的 FORBIDDEN_BLOCKS，会判 FAIL。
#    所以改写成**陈述式**（`never changes`），语义一样、不进否定清单。
FACE_ONLY_EN = ("The only movement is the facial performance: {his} lip movement matches "
                "<Audio 1>, with natural blinking, subtle eye movement, subtle eyebrow movement, "
                "subtle breathing and very small natural head movement that never changes the "
                "framing or shifts {his} body.")

CLOSE_EN      = ("Throughout the shot, the performance stays inside the real boundaries of the "
                 "audio: it neither completes an unfinished opening nor extends, repeats or "
                 "continues the line past the audio's actual ending, and the mouth rests closed "
                 "during any silence or pause. Natural blinking, breathing, slight eye movement "
                 "and small head-and-shoulder motion are allowed; there is no exaggerated waving "
                 "beyond the host's natural presenting style, no sudden turn and no sustained "
                 "occlusion of the mouth.")
```

> 🔴 `STATIC_CAM_EN` 里**刻意不写** "no zoom / no pan" —— 按铁律「0 自造约束块」，
> 否定式罗列既不是官方写法，又可能反向诱发运镜（编码器不理解否定，见 §2.0）。只用**正向静止陈述**。

---

## 2.1 🔴 画面一致性锁：防**段间色彩偏移**（2026-09-19 用户实测实锤）

```python
# `<Picture 1>` 的参考范围 —— 必须**列全**（旧版只写"外貌 + 开帧构图"太松）
# 🔴 2026-09-28 扩：原范围**漏了姿态与手部** —— 而"坐姿 / 手上的饰品"正是用户 09-26
#    逐条点名要锁的六项之二（规矩 3.5）。没列进参考范围 = 允许模型自由发挥（同色彩偏移根因）。
PICTURE_REF_SCOPE_EN = ("is the strict visual reference for {his} facial identity, hairstyle, "
                        "clothing, accessories, body proportions, {his} seated or standing pose, "
                        "{his} hand positions, any prop in {his} hands, framing, camera position, "
                        "camera angle, composition, subject scale and background.")

COMPOSITION_LOCK_EN  = ("The visual composition remains identical to <Picture 1> from the first "
                        "frame to the last frame.")
COLOR_LOCK_EN        = "Maintain consistent image color."
CAM_DISTANCE_LOCK_EN = ("The distance between the camera and S1 remains constant for the entire "
                        "clip.")
# ★ 2026-09-28：原 `STATIC_SHOT_LOCK_EN` **已撤销**（它把 `Static Shot` 又复述一遍 = §2.0 的"堆叠"）。
#   它要治的"缓慢推拉"改由 **`GEO_ANCHOR_EN`（可校准几何量）** 承担，且**只在
#   detailed_description 出现一次** —— 一开始我把它同时塞进 summary，等于又造了一处复述，已撤。
```

**现象**：多段各自独立生成、拼成一条之后，**段与段之间的色彩对不上** ——
色温 / 饱和度 / 肤色整体偏移，切镜处一眼可见（同一张形象照、同一个影棚，却像换了白平衡）。

**根因**（和「背景漂移」同源）：`node36` 进的是 `ref_images.ref_image_0`，
是**参考图不是首帧**（`_diag/h3_api.json` 实锤）→ 模型重绘整幅画面，
**色彩也属于"它自己可发挥的部分"**；而旧模板**一个字都没提色彩**。

**解法（三条缺一不可，都要落在 prompt 里）**：

| # | 写什么 | 落点 |
|---|---|---|
| ① | `<Picture 1>` 参考范围**列全**：`pose, hand positions, props, framing, camera position, camera angle, composition, subject scale and background` | `subject_definitions` |
| ② | `The visual composition remains identical to <Picture 1> from the first frame to the last frame.` | `summary`（＋ `retention_analysis` 的 `<Picture 1>` 行） |
| ③ | `Maintain consistent image color.` ＋ `The distance between the camera and S1 remains constant for the entire clip.` | `summary` |
| ④ | 🔴 2026-09-28：机位锁（`locked off` + 官方 `Static Shot`，**一处**）＋ 可校准几何量（`GEO_ANCHOR_EN`，**一处**）＋ 主体锁定（`MOTION_EN`：不锁镜头锁人） | `detailed_description` |

> 🔴 **实测结论（用户 2026-09-19）**：按①②③改完提示词后**连跑 ~10 条视频，
> 色彩偏移有效解决**。所以这是**硬规矩**，agent 手写 prompt 时必须带上；
> 漏了不会 FAIL，但自检会报 **WARN** 提醒（措辞允许自己组织，语义在场即可）。
>
> 🔴 **2026-09-28 补④的理由**：①②③ 管的是**构图 / 色彩 / 机位距离**，
> 「镜头到底有没有在推拉」**它们管不到**（09-26 实锤：三连锁都在的片子照样推了 +27~33%）。
> 但补法**不是再加一句"别动"** —— 那是 §2.0 说的堆叠。正确补法是
> **一处说清 + 换维度（几何量）+ 把主体锁死**。
>
> ⚠️ 全部写成**正向陈述** —— **不许**改写成 "no color shift / don't change color"
> 这类否定列表，那是「0 自造约束块」铁律明令禁止的（还可能反向诱发）。
>
> ⚠️ `color` 是用户实测原文的拼写，本文件其他地方写 `colour`；**短语别改**。

---

## 2.2 🔴 静止声明的**唯一写法**：「摄影机全程保持固定镜头。」（2026-10-13 用户定稿 v1.32）

> 用户 2026-10-13 原话：「沉淀一下这版提示词的关于镜头稳定的写法」。
> 这一节是**当前默认**，与 `build_prompt.CN_LEAN_STATIC` 逐字一致 ——
> 改这句话就要**同步改**这里、`build_prompt.py`、`check_prompt.py` 的三处词表。

### 写什么

| 位置 | 写什么 | 为什么 |
|---|---|---|
| `summary` | **不写任何镜头/机位词**，只写 `… 目标视频为 {时长} 秒**单镜**口播：…` | 官方 `ref-en` §3 定义 summary = 「任务类型标记 + 主要引用关系」，**不含镜头行为**；而「固定机位」是官方运镜词表的 motion type 名，写在开篇等于**提前点亮 camera 节点**（§2.0 ②） |
| `detailed_description` | **只一句**：`摄影机全程保持固定镜头。` | §2.0 治本第 1 条「静止锚一处说清」；官方要求写成**自然动作句**（见下），所以用动词「保持」，不写「本镜**为**静态镜头」那种名词判断句 |

**不再写**（都是同义复述，删掉）：
- `本镜为静态镜头，摄影机锁在三脚架上，机位与镜头全程静止。` ← 一句里塞 3 个同义说法
- `机位与镜头都不动`、「三脚架」、以及额外再补「首末帧」「距离恒定」的**机位句**

### 🔴 v1.33 补充（2026-10-14 用户手改稿定稿）：影调首句里的「固定镜头」

| 位置 | v1.33 起写什么 |
|---|---|
| `detailed_description` 首句（影调） | `目标视频采用**固定镜头**真人口播风格，**机位和景别保持与<Picture 1>一致**，…构图稳定。` |
| `detailed_description` 的 `[Shot 1]` | `画面从 <Picture 1> 的构图状态开始并保持：**景别不变**，…` |
| `summary` | **不变** —— 仍不写任何镜头/机位词 |

⚠️ **这是与上面「静止声明只一句」唯一被接受的张力**：`固定镜头` 现在共 **2 处**
（影调首句 + `CN_LEAN_STATIC`）。用户手改稿就长这样、**已知并接受**；
相应地 `check_prompt.py` 的**中文「静止同义词」基线 1 → 2**。
**别再"顺手优化"回 1 处**，也不要把基线改回 1（那样每份稿都会假告警）。

🔴 **同批定的另一条**：**镜头与景别一律不单独描述** ——
首句**不写景别名**（近景 / 中景 / 特写）、**不写机位**（正面平视 / 略俯），
也不写「景别既不收紧也不放宽」；`[Shot 1]` 里同样只写「景别不变」，统统指向 `与<Picture 1>一致`。
理由与 §2.0 同源：把景别写具体 = **在参考图之外另立一套景别**，模型会把它当成"要达成的目标"
而在整条片子里慢慢靠过去 —— 那就是缓慢推近（与 `⑯i`「chest upward 会催出推近」同机制）。
配套改动：`episode.json` 的 **`shotCn` 降级为「可选构图补充」**（只写人物在画面中的位置/占比，
例：`双肩抵到画面左右两侧、双手位于画面底部`），**缺省为空**；`styleCn` 缺省改为
`固定镜头真人口播风格`（`build_prompt.CN_LEAN_STYLE`）。

📏 同批还改了：`summary` 里的秒数**取一位小数**（`10.8 秒`，不再是 `10.751 秒`）——
摘要只交代片长，真实时长由 node85/node71 按音频实测值处理。

### 官方口径（`h3-prompt-writing/references/base-en.txt` §4.3，原文）

> 运镜三档：**motion type + amplitude + speed**。
> `Static Shot` —— *The camera position and lens remain still*。
> *Camera motion should be written as a **natural English action within the shot**, rather than
> stacked as separate labels at the end of a sentence:*
> `The camera pushes in with small amplitude at slow speed toward the folded letter in her hands.`
> `The camera holds a static shot as the runner exits the frame.`

两条要点：

1. `Static Shot` 是**官方 token**；中文等价说法 = **「固定镜头」**（「静态镜头」同为官方口径）。
2. 官方示例的动词是 **`holds`**（动作陈述），不是 `is`。想让它停 → 用 `Static Shot`；
   想让它动 → 必须写明**幅度 + 速度**。**不写 = 交给默认**，而"静图 + 音频"的默认
   就是 Ken Burns 缓慢推近。
   > 旁证（2026-10-13 实测）：A 臂量到的伪影正是 `x0.912→x1.238 = +35.7%`，
   > 即官方鼓励写清的那个 `pushes in with small amplitude at slow speed` 组合。

### ⚠️ 已知的**未决冲突**：社区主张写「否定清单」，本技能铁律主张不写

社区（HF `MINIMAX_H3_PROMPTING_GUIDE.md` **Rule 50**，2026-09）主张：

> 光说 static shot、或干脆不提运镜，H3 在 **10–15s 片子里照样会缓慢推近 / 侧移 / 重新构图**。
> 解法 = **五参数全锁**（机位距离 / 人物尺度 / 构图 / 背景位置 / 人物位置）
> ＋ 一条 mandate **显式拒绝**（no panning / no tilting / no zooming / no push-in / no recomposition）。
> 另一份 HF 指南把 **camera refusals 列为 A/B 实测 "load-bearing"**。

而 §2.0 写的是「别写否定清单 —— 文本编码器不理解否定，等于递运镜菜单」。

**目前的调和理解**：§2.0 的实锤场景是 **19 处静止表述堆叠 + 16 行 `NO CAMERA MOVEMENT`**
的极端案例，当时把成功**归因**给了别的句子、把否定句判成有害，**并非对照实验**。
所以「否定句到底有害还是 load-bearing」**尚无定论**，已立对照实验（下）。

### 🧪 正在跑的对照实验（2026-10-13 立，用户自己提交；结果未回）

同素材 / 同音频 / 同 duration，**只改静止口径**；判据 `tools/measure_camera_drift.py`
（|净变化| ≥ 2% 判漂移）＋ **首末帧人工对比**做裁判。

| 臂 | 改什么 | 静止同义词密度 |
|---|---|---|
| **A** 旧稿 | summary 带「固定机位」＋ detailed 3 处静止锚 | **3**（▲ 超基线，正是要被点出来的堆叠样本） |
| **B** 官方收敛 | summary 去「固定机位」；静止声明一句、官方动词句；**保留**三条一致性锁 | 1 |
| **C** Rule 50 | B ＋ 五参数锁 ＋ 显式拒绝句（中文译法，闸放行） | 1 |
| **D** 用户版 | 一句 `摄影机全程保持固定镜头。`，**删掉**三条锁与几何锚 | 1 |
| **D1** | D ＋ 只加回几何锚句 | 1 |

> 📌 **单变量对照关系**：**D vs D1** 判「几何量有没有用」；**B vs C** 判「否定清单」；
> **A vs B** 判「堆叠 → 一句」。
>
> 🔴 **结果未回之前，默认按本节「写什么」执行** —— 即 D 的**措辞**，但**三条一致性锁保留**：
> 删锁是 D 臂的**被测变量**，未验证前不作为默认；多段期尤其不能丢「色彩一致」（§2.1，09-19 实锤）。

### 词表对齐（三处，2026-10-13 补齐，别再漏）

| 判据 | 位置 | 认哪些词 |
|---|---|---|
| 闸 #2 机位静止声明 | `build_prompt.CN_STATIC_WORDS` | 固定机位 / 机位固定 / **固定镜头** / 镜头固定 / 机位锁定 / 镜头锁定 / 机位静止 / 镜头静止 / 机位锁死 / 静态镜头 / 静态机位 |
| 闸 2.5 官方口径 | `build_prompt.CN_LOCK_PATTERNS` | 静态镜头 / 静止镜头 / **固定镜头 / 镜头固定** / `Static Shot` |
| 密度体检 | `check_prompt.STATIC_GROUPS` | 上列中文词 ＋ 全程静止 / 保持不动 |

> 🔴 **为什么必须对齐**：v1.32 换词当天实测踩到 —— `固定镜头` 只被闸 #2 认，
> 闸 2.5 与密度表都不认 → 新模板**每一份稿**都误报「缺官方 Static Shot 口径」，
> 同时密度被读成 0（看着"很干净"，其实是没认出来）。**换静止句用词 = 三处一起改。**

---

## 2.3 🔴 首尾帧双端锁定：把参考图声明成「首帧 = 尾帧」（2026-10-27 v1.35 定稿，默认开）

> **一句话**：口播版只有一张图，那就让模型**两头都回到这张图** —— 它只能在中间做面部表演，
> 没有"自己重新构图"的空间。

### 为什么加（根因，不是猜的）

出片流 `node36` 走的是 `ref_images.ref_image_0` + `MiniMaxH3ReferenceToVideo`，是
**参考图条件生成、不是首帧锁定**（31 个节点里没有任何 `first_frame` / `start_image` 通道）。
模型每次**重绘整幅画面**，构图属于"它自己可发挥的部分"。实测形态有两种：

| 形态 | 例子 | 背景中位差 |
|---|---|---|
| 段内缓慢推拉 | v1.20 之前的主诉 | 小 |
| **整幅重绘成另一个景别** | 新闻播报 s2_v1：从大特写一路拉到中景 | **51.0** 🔴 |

### 官方出处（这不是我们编的写法）

| 依据 | 原文 |
|---|---|
| `ref-en.txt` §2.2 | `Use a standalone <Picture N> when the reference image itself serves as a shot's first frame, keyframe, last frame, edited keyframe, or composition anchor` |
| `ref-en.txt` §4 任务类型表 | `keyframe completion` — `An image serves as the target video's first frame, keyframe, last frame, edited keyframe, or another concrete frame anchor` |
| `ref-en.txt` §4.1 示例句式 | `<Picture 2> ([Shot 1] first frame): fully_preserved - ...` |

### 四处写法（缺一不可，代码里是常量，别手写变体）

| # | 位置 | 写什么 |
|---|---|---|
| ① | `subject_definitions` **最前面** | `<Picture 1> 是 [Shot 1] 的首帧，同时也是 [Shot 1] 的尾帧：本镜的第一帧与最后一帧都是 <Picture 1> 本身。` |
| ② | `summary` 任务类型 | `[keyframe completion + audio reuse]`（旧：`[reference generation + audio reuse]`） |
| ③ | `retention_analysis` | `<Picture 1> ([Shot 1] 首帧与尾帧): fully_preserved - 本镜首帧与尾帧都与 <Picture 1> 完全一致。` |
| ④ | `[Shot 1]` 首句 | `以 <Picture 1> 为首帧与尾帧：画面构图以 <Picture 1> 为准，本镜第一帧就是 <Picture 1> 本身，最后一帧精确回到 <Picture 1> 本身，中间全程不产生任何构图变化：` |

> ⚠️ **①必须放在最前面**：官方 §2.2 要求先定义 `<Picture N>` 的角色再引用它。
> ⚠️ **④里「画面构图以 <Picture 1> 为准」这半句不能删** —— 它同时是
> `prompt_consistency` **K1 类（构图指向参考图）**的合法锚。2026-10-27 实测：第一版只写
> "以图为首帧尾帧"，把旧锚句换掉后 K1 被掏空，英文稿 fix 完仍报缺类。英文同理，要用
> `the framing opens on <Picture 1>` 而不是 `the clip opens on <Picture 1>`。

### 实测（两轮 n=12，同一音轨 / 同一工作流 / 唯一变量 = 提示词）

| 轮次 | 素材 | 臂 B（双端锁定） | 臂 A（默认模板） |
|---|---|---|---|
| 1 | 演播室女主播 · 坐姿（新闻播报 s2） | **3/3 静止** | 1/2（另 1 段整幅重画成大特写，背景中位差 51） |
| 2 | 办公室女性 · 站姿（灰马甲），实测用的措辞 | **3/3 静止** | **0/3** |
| 3 | 同素材，**最终发布措辞**（多了「画面构图以 <Picture 1> 为准」）6 个样本 | **4/6 静止**（失败两条是 +4.8% / +10.0% 轻推） | — |
| **合计** | | **10/12 静止** | **1/5 静止** |

**Fisher 精确检验（10/12 vs 1/5）双尾 p = 0.0276**，已过显著线。
⚠️ 第 3 轮单独看 **p = 0.24（样本太少不显著）** —— 但它是**发布出去的措辞**，所以按 4/6 记录，不粉饰。

**失败形态变轻了（这点比成功率更重要）**：

| | 旧稿的坏样本 | 双端锁定的坏样本 |
|---|---|---|
| 背景中位差 | **51**（整幅重画成另一个景别） | **15 / 16**（轻微前推 ~5~10%） |
| 观感 | 段与段直接跳 | 几乎看不出，混剪也能用 |

### 判据（`tools/measure_camera_drift.py` **自动抠背景掩膜法**，2026-10-27 定的主判据）

**主读数：背景区中位差**（用开头连续两帧自动抠出"背景"像素，再量首帧 vs 末帧的差）

| 背景中位差 | 判读 |
|---|---|
| **≤ 3.5** | ✅ 机位静止（实测静止样本：0.9 / 1.2 / 1.8 / 2.0 / 2.0 / 2.0 / 3.0） |
| 3.5 ~ 10 | ⚠️ 可疑（背景局部重绘，人眼看一眼首末帧；**不计入退出码 1**） |
| **≥ 10** | 🔴 机位动了（实测：轻推 +5% → 15.0；大后拉 → 54.6） |

> 🔴 **这一天换了两版，两版的教训都要记住**：
> **第 0 版「整幅平均差」** = 主体占比 × 主体变化量 → 人物占画面一半时，她自己的衣服重绘就能把读数从 3 抬到 35，而相机没动。
> **第 1 版「固定外圈」**（距任一边 ≤12%）→ 构图一紧（头顶贴上沿、手臂触边），人物侵占外圈，一段静止片读到 66%。**"人物在哪"不能写死。**
> **第 2 版（现行）= 自动抠背景**：不预设人在哪。
> 旧的 1-D 剖面法已降级为**旁证**（它在会说话的人脸画面上误报，同一段判 +9.0%、实际 0%）。

### 闸门（手写稿走这一道）

- `prompt_consistency.py` **判据 3**：用了 `<Picture 1>` 却没声明首尾帧 → **FAIL**，
  `--fix` / `write_prompts.py` 会自动补齐上面四处（**幂等**，模板稿零改动）。
- `build_prompt.self_check` **6.6 条**：缺锁定只报 **WARN**（不硬 FAIL）——
  免得历史期重提交全被卡；生产路径靠 `write_prompts` 的自动修复兜住。

### 关掉它 / 边界

- 回退：`episode.json` 置 `"dualLock": false`（复现老期、做对照实验用）。
- 🔴 **这不是根治**：末帧**并没有真的**精确回到 `<Picture 1>`（没有尾帧通道，物理做不到）。
  3 段末帧都没回去，但成片确实变稳了 → 现在是**模型行为变稳了（概率↓）**，
  不是**约束被强制了**。根治仍要换首帧锁定工作流（I2VA / `first_frame` 通道）。
- 仍**不能归因**到四处里哪一处（两轮都是套餐，没隔离单变量）。
- 与 §2.2 的关系：**静止声明仍然只写一句**（`摄影机全程保持固定镜头。`），
  双端锁定是**另一件事**（约束首末帧），别混在一起写，也别借机把静止词堆回去。

---

## 3. 音频模式：本版**只有一种**（`full_track` / 1:1 复用）

> 🔴 本版**不存在** `voice_clone`（参考音色）分支：音色在**语音克隆那一步**就定死了，
> 出片阶段拿到的 `audio/sN.wav` 就是**最终音轨**。
> `/api/mode` 收到 `voice_clone` 会直接 **400 拒绝**；自检里出现 `voice clone` 一律 **FAIL**。

| 段落 | 本版写法（固定，不要自由发挥） |
|---|---|
| **summary 首句** | `[reference generation + audio reuse]` |
| **subject_definitions** 的 `<Audio 1>` 行 | `<Audio 1> is the complete supplied audio segment for this clip, mapped to <Subject 1> (S1) as the performing voice.` |
| **summary 末句** | `As the only visible speaker, his mouth, jaw, breath pauses and expression follow the actual vocal activity in <Audio 1>, which is reused 1:1 as the complete final audio track.` |
| **retention_analysis** | `<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as this clip's complete final audio track.` |
| **时长** | **必须 = 本段音频真实时长**（`node85.duration`，差 >0.15s → FAIL） |
| **node 34 传什么** | **本段**切好的口播音频（`audio/sN.wav`，由 `plan_cuts.write_segments()` 产出） |

> ⚠️ 历史遗留的 `[reference generation + audio voice clone]` 写法在**本版无效**。
> 写成 voice clone 会让模型**重建音色**，结果是口型对不上、音色也变了。
> 自检会把 `voice clone` 当硬 FAIL 拦下。

---

## 4. 槽位映射（**单图槽 + 单音频槽**）

> 🔴 本版是**单图槽**工作流 `2102004118796718081`：全流只有 `node36` 一个图槽，**没有场景图**，
> 也没有 13/68/73/98/99 那些多槽位。**不要**照搬"4 图槽必满 + 填充形象照"的做法
> —— 本版不存在空槽残留风险（每次提交都显式覆盖 node36）。

| 槽 | 节点 | 传什么 | prompt 里的身份 |
|---|---|---|---|
| 形象 | **36** | 用户形象照（**全流唯一图**） | `<Picture 1>` / `<Subject 1>`（唯一可见的人、唯一说话人） |
| 音频 | **34** | **本段**口播音频（`audio/sN.wav`） | `<Audio 1>` |
| 文案 | **95** | agent 手写的六段式 prompt | — （换代前是 89） |
| 画幅 | **61** | 枚举全值（如 `9:16 (Portrait Widescreen)`） | — |
| 时长 | **85** | 本段音频**真实**时长 | — |

因为只有一张图，`subject_definitions` 里**只写 `<Subject 1>`**，
环境描述直接写进 `<Subject 2>`（**环境本身，不是第二个人**）或用自然语言描述背景，
**不要**出现 `<Picture 2>` / `<Picture 3>` 这类引用 —— 引用了不存在的图会让模型乱猜。

> 历史文档里的"填充槽声明句"（`<Picture 3> and <Picture 4> are additional identity frames…`）
> 在本版**必须删除**，写了反而会让模型以为画面里应该有多个人。

---

## 5. 自检清单（`build_prompt.py` 的 `self_check()`）

**提交前逐条跑，任何 FAIL 都直接拦下、不浪费一次提交。**

| # | 检查 | 级别 |
|---|---|---|
| **0** | **提示词来源**：`shot.promptEn` 存在（agent 手写）；没有则拦（`allowTemplatePrompt=true` 时降级 WARN） | **FAIL** |
| 1 | 六段式齐全**且顺序正确** | FAIL |
| 2 | 机位静止声明（英文 `locked off` / `held completely steady`；**中文见 §2.2**，如「固定镜头」） | FAIL |
| **2.5** | 🔴 **画面一致性锁**：① 色彩一致 ② 构图首末帧全等 ③ 机位距离恒定（§2.1，漏了段间会**色彩偏移**）＋ ④ 官方 `Static Shot` 口径在场（09-26 补，治缓慢推拉；中文认「静态镜头 / **固定镜头**」） | WARN |
| 3 | 无运镜词（orbit / pan / dolly / zoom / tracking / handheld / tilt / crane / …） | FAIL |
| 4 | 语速偏离舒适区（本版语速由 TTS 决定，改不了 → 只提示） | WARN |
| 5 | 时长 ≤ 15.0s（模型硬上限）；<1.0s 提示过短 | FAIL / WARN |
| 6 | 音频 1:1 复用声明齐全（`fully_copy` / `reuse` / `1:1`）；**出现 `voice clone` 即 FAIL** | FAIL |
| 7 | **0 双引号**（含中文引号 “ ”） | FAIL |
| 8 | 无自造约束块（`CONSTRAINT` / `HAIRSTYLE` / `must remain` / `VERBATIM` / `NEGATIVE PROMPT`） | FAIL |
| 9 | `<d>[Chinese] …</d>` 存在，且内容与 `line` **逐字一致** | FAIL |
| 9b | `<d>` 块内有阿拉伯数字（TTS 易歧义读错） | WARN |
| 10 | **单图槽** node36 有值 + 音频槽 node34 有值 | FAIL |
| **10.5** | 🔴 **`duration` 与音频真实时长一致**（容差 `DUR_MATCH_TOL = 0.15s`）；音频片段本身 >15s 也拦 | **FAIL** |
| 11 | **英文 prompt 里不得混入汉字**（`<d>` 块内除外） | FAIL |
| 12 | 节点绑定的素材文件**必须存在** | FAIL |

**几条关键项的来由**：

- **#0（本版新增）**：曾经"确认切割"就顺手入队第 1 段，agent 来不及写 prompt，
  于是**静默回退模板** —— 成片质量降级但看板显示成功，最难发现。
  现在既把它变成硬 FAIL，又把「确认切割」和「生成首段」拆成两步。
- **#10.5（本版新增）**：`node85.duration` 只做**截断**，`node71` 又按**音频真实长度**算帧数；
  两者不一致 → 尾音被剪或末尾留黑。所以比对的是**真切出来的 wav** 的实测时长。
- **#6**：本版音频就是最终音轨，写成 `voice clone` 会让模型重建音色、口型对不上。
- **#11 / #12**：防「`hostDescEn` 漏填导致中文渗进英文 prompt」与「素材路径写错，提交才发现」。

> ⚠️ 语速类检查在本版**只是提示**（读什么速度由语音克隆那一步决定），
> 出现 WARN 不代表要改 prompt —— 先去看 TTS 那边是不是念太快。

### 5.1 🔴 测试层的防回潮守卫（`tests/test_prompt_selfcheck.py` ⑯g / ⑯h / ⑯i）

上面那张表是 `self_check()` 在**提交前**拦人的；下面这三条是把 §2.0 的诊断
**钉成机器闸门**，防以后又堆回去（跑 `python tests/test_prompt_selfcheck.py` 即生效）：

| 断言 | 守什么 | 为什么 |
|---|---|---|
| **⑯g** | 模板**不含** `hand gesture` | `presents with small, natural hand gestures` 是镜头漂移真凶（§2.0 ③）。要手势必须 `shot.motionEn` 显式给 |
| **⑯h** | 全篇 `locked off` / `fixed tripod` **各 ≤1 次** | 防"堆叠"回潮。旧模板这两项各 2 次、静止类合计 19 处 |
| **⑯i** | 模板**不含** `chest upward` | 硬编码景别与规矩 3.5 ④「景别照原图」打架，且会催出"慢慢往胸上推" |

> 另外 **⑯c** 已放宽（不再要求 `the camera position and the lens remain still` 那半句复述），
> **⑯f** 的源码守卫从 `STATIC_SHOT_LOCK_EN` 换成 `GEO_ANCHOR_EN`。
>
> 🔴 **2026-10-13（v1.32）**：`BASELINE_CN` 从 `3/1/0/0/1` 收紧到 **`1/1/0/0/1`** ——
> 静止声明收敛成一句后，默认模板实测就是 1 处。从此**旧堆叠稿会被 ▲ 点出来**
> （A 臂实测 3 → ▲ 偏高），这正是这条体检想干的事。
> ⚠️ 注意上面 ⑯g / ⑯h / ⑯i 三条守卫只管**英文模板**；中文侧的守卫是
> `check_prompt.py --stats` 的密度表 + `BASELINE_CN`（见 §2.2 词表对齐）。


---

## 6. 完整实例（**生成器实跑输出，单图槽 / audio reuse**）

`examples/episode.sample.json` 的镜 1（1 段 / 42 音节 / 12.2s / `full_track` / 9:16）。
下面这段是 `build_prompt.py` 一次性跑出来的**原文**，可以直接对照着写：

```
subject_definitions:
<Subject 1> is a man in his early thirties with neat short black hair, wearing a navy suit jacket over a white shirt and thin black-framed glasses, with a composed, professional manner from <Picture 1>, the only visible person and the only visible speaker, assigned (S1).
<Picture 1> is the strict visual reference for his facial identity, hairstyle, clothing, accessories, body proportions, his seated or standing pose, his hand positions, any prop in his hands, framing, camera position, camera angle, composition, subject scale and background.
<Audio 1> is the complete supplied audio segment for this clip, mapped to <Subject 1> (S1) as the performing voice.
<Subject 2> is the interior setting visible behind the host in <Picture 1>. It stays exactly as pictured: the same wall treatment, the same furniture and shelving flanking the frame, the same lamps and light sources, the same desk surface and the same objects resting on it, in the same colour palette and the same lighting level. It stays unchanged throughout the clip and no additional environment is introduced.

summary:
[reference generation + audio reuse] A 9:16 vertical digital-human talking-head clip in a single uninterrupted shot. <Subject 1> (S1) stays in exactly the pose shown in <Picture 1> within the setting of <Subject 2>, and speaks straight to the camera in Mandarin Chinese with only the natural facial performance of the line. The visual composition remains identical to <Picture 1> from the first frame to the last frame. Maintain consistent image color. The distance between the camera and S1 remains constant for the entire clip. As the only visible speaker, his mouth, jaw, breath pauses and expression follow the actual vocal activity in <Audio 1>, which is reused 1:1 as the complete final audio track. Clean, frameless footage with no subtitles, no captions and no on-screen text.

retention_analysis:
<Subject 1> (appears in [Shot 1]): fully_preserved - the visible identity from <Picture 1> is retained.
<Picture 1> ([Shot 1] camera and composition anchor): fully_preserved - the camera holds a Static Shot at the same position, height, angle and distance from the host as <Picture 1>, and the framing, subject scale and overall image color are retained from the first frame to the last frame.
<Subject 2> (appears in [Shot 1]): fully_preserved - the setting behind the host is retained exactly as in <Picture 1>, including its wall treatment, furniture, lamps, desk objects, colour palette and lighting level.
<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as this clip's complete final audio track.

detailed_description:
[Shot 1] Live-action, cinematic. The shot opens on the framing established by <Picture 1>, in the setting of <Subject 2>. <Subject 1> (S1) is the host from <Picture 1>. He stays in exactly the pose shown in <Picture 1>, keeping his torso, shoulders, hips, arms and hands in the same position, with only the faintest natural finger movement. The camera stays locked off on a fixed tripod and holds a Static Shot throughout the clip. S1 keeps exactly the same scale and position in the frame as in <Picture 1>, with the same margin above his head and the same spacing to the left and right edges of the frame. The only movement is the facial performance: his lip movement matches <Audio 1>, with natural blinking, subtle eye movement, subtle eyebrow movement, subtle breathing and very small natural head movement that never changes the framing or shifts his body. He speaks the supplied line verbatim: <d>[Chinese] 每天接进两百多个咨询，一半问题都是重复的。上线智能客服以后，客户三秒就能拿到答案。</d>

Throughout the shot, the performance stays inside the real boundaries of the audio: it neither completes an unfinished opening nor extends, repeats or continues the line past the audio's actual ending, and the mouth rests closed during any silence or pause. Natural blinking, breathing, slight eye movement and small head-and-shoulder motion are allowed; there is no exaggerated waving beyond the host's natural presenting style, no sudden turn and no sustained occlusion of the mouth.

overall_soundscape:
The ambient sound, breath and non-musical vocal detail present in <Audio 1> are retained with the complete supplied signal. The room tone of the location stays low and even, matching the quiet interior of the setting.

non_diegetic_music:
Any music already contained in <Audio 1> is retained only as part of the reused source signal. No additional non-diegetic music is introduced.
```

**这段该怎么读（搬去写 agent 手写 prompt 时的骨架）**：

| 段 | 关键动作 | 换成你要写的内容时 |
|---|---|---|
| `subject_definitions` | 只有 `<Picture 1>`；`<Subject 1>` 是人、`<Subject 2>` 是**环境**（不是第二个人）；**`<Picture 1>` 的"严格参考范围"句必须列全**（§2.1 ①） | 把 `<Subject 1>` 那段换成 `hostDescEn`；`<Subject 2>` 换成形象照里的环境描述 |
| `summary` | `[reference generation + audio reuse]` + 竖屏画幅 + 单镜 + **画面一致性三连**（§2.1 ②③） + 末句声明口型跟 `<Audio 1>` | 画幅按 `aspectRatio` 改（`16:9 horizontal` 等）；**三连句照抄别删** |
| `retention_analysis` | 四条：人 / **camera + composition 合并锚**（含 `Static Shot`、`subject scale`、`image color`）/ 环境 / 音频 `fully_copy` | 这条**不要删** —— 少一条音频声明就被自检拦 |
| `detailed_description` | **顺序即权重**：① 主体锁定（`MOTION_EN`）② 机位一句（`STATIC_CAM_EN`）③ 几何锚点（`GEO_ANCHOR_EN`）④ 面部表演（`FACE_ONLY_EN`）⑤ `<d>[Chinese]` 逐字 | 🔴 **别再往里加"别动"的同义词** —— 见 §2.0 |
| `overall_soundscape` / `non_diegetic_music` | 保留音频原声、不加音乐 | 基本不用改 |

> 🔴 注意这里**没有** `<Picture 2>` / `<Picture 3>`，也没有"填充槽"声明句。
> 本版只有一个图槽，写出不存在的图引用会让模型自由发挥背景。

### 6.1 唯一可以自由发挥的地方：手势与表情

其余部分是**结构**（改了就 FAIL），只有"做什么动作"是按内容设计的。

> 🔴 **2026-09-28 新增前提**：模板**默认不给手势**（`MOTION_EN` = 照形象照锁姿势）。
> 要动手势必须由 agent 显式写进 `shot.motionEn` —— 因为"手势 = 主体运动"正是镜头漂移的
> 真凶（§2.0 ③）。**默认口播一律不加手势**；只有文案确实需要时才给，且只到"小幅度"这一层。

| 文案里说到 | 可以设计的动作 |
|---|---|
| 评论区见 / 关注我 | 抬手朝下或朝上比一下（指向虚拟的评论区） |
| 我身后 / 大家看 | 侧头向后示意，或抬手往旁边引 |
| 第一点、第二点 | 抬手比数（一到三） |
| 价格 / 数字 | 手掌摊开做一个"就这么多"的手势 |
| 结尾道谢 | 微微点头 + 微笑收尾 |

约束不变：**固定机位、人物不走动、不大幅度运动**；
动作只到"小幅度手势 + 表情 + 轻微头部动作"这一层。
写进 `detailed_description` 的 `He presents with …` 那句里，不要另起自造段。

## 7. 与本技能其他文档的关系

| 文档 | 管什么 |
|---|---|
| **本文件** | 固定机位口播范式的**唯一权威**（六段式结构、标准句、自检清单） |
| `references/node-binding.md` | **两条工作流的节点映射**（单图槽 node36 / 音频 node34 / 画幅 node61 / 时长 node85）、只读探针、错误码 |
| `references/segmentation-rules.md` | **真实音频的语义切割**（静音吸附 + DP 装箱，每段 ≤15s 不切断语句） |
| `references/data-schema.md` | `account` / `episode`（含 `stage`/`tts`/`cuts`）/ `queue` / `state` 的 schema |
| `references/studio-architecture.md` | 常驻后台、四阶段状态机、HTTP 契约、错误码处置 |
| `references/stable-paradigm.md` | 官方六段式的历史背景 + V30/V31 实跑记录（**通用部分仍有效**，多场景部分已废弃） |
| `references/self-check-checklist.md` | **出片后**的抽帧自检（画面/口型/字幕）—— 本文件管的是**提交前**的机械自检 |
| `tools/measure_camera_drift.py` | **出片后**量机位到底动没动。🔴 **2026-10-27 起主判据 = 自动抠背景掩膜法**（背景中位差 ≤3.5 判静止 / ≥10 判机位动了），只重跑判"机位动了"的那一镜；旧剖面配准**降级为旁证**（会说话的人脸上会误报，见 §2.3）—— §2.0 那三条成因的判据来源，改静止句前先看它的实测数据 |
| `tools/check_prompt.py` | **提交前**单独给一份手写 prompt 过闸（复用同一套 `self_check()`，不用先跑整条 episode）；`--stats` 顺带做 §2.0 的"静止类密度"体检 |

冲突时：**本文件 > `node-binding.md` > 其他**。
唯一例外：节点 ID 以 `tools/h3_common.py` 的 `H3_NODES`/`TTS_NODES` 常量为准
（那是代码事实，文档只是它的说明书）。
