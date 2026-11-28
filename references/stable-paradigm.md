# H3 房产口播 · V30/V31 稳定范式（已实跑验证）

> 🔴 **【通用版 v1.0 适配说明 —— 读之前先看这段】**
> 本文件继承自 `NORCY数字人房产版V2-音色克隆`，是**房产多场景**时期的范式记录。
> 本技能（通用版）用的是 **单图槽**工作流 `2102004118796718081`（只有一个 `node36.image`），
> 并且**没有场景图**。因此：
>
> **✅ 仍然有效（可以直接照用）**
> - §1 官方 Ref2VA 六段式结构与顺序
> - §2 铁律 A/B/C/D：`[reference generation + audio reuse]` + `<Audio 1>: fully_copy`、
>   逐字 `<d>[Chinese] 原文</d>`、**0 NEGATIVE 段**、时间戳与说话人标签
> - §4 防字幕 / 防伪口播（正向陈述）
> - §8 稳定出片三防（人物不按文案说话 / 字幕 / 红斑）
> - §9 口播数字写法（`98万` → `九十八万`）——**本版同样适用**
>
> **❌ 在本版无效（看到就跳过）**
> - 任何 `<Picture 2/3/...>` / `<Subject 2/3/...>` 的**多场景锚点写法**
> - 「默认 4 传图节点」`node14/13/68/73(/98)` 的槽位分配表
> - §11 的 V2 音色克隆流 `2099761270269505537`（本版走 `2100559046238621698` 克隆、
>   再由 `2102004118796718081` 出片）
> - 每段 3 镜 / 镜内转场 `〈scenetrans〉` / 自拍机位
>
> **本版的权威文档是**：`SKILL.md`（流程与铁律）、`references/node-binding.md`（节点映射）、
> `references/segmentation-rules.md`（切割）、`references/prompt-paradigm.md`（提示词范式）。
> 本文件与上述文档冲突时，**一律以上述文档为准**。


> **来源**：V30（露台+客厅，2 镜 15s）+ V31（西北新城入户+客厅，2 镜 10s）连续稳定出片，
> 经用户确认"写法很稳定"。本文件是该写法的**唯一权威记录**，技能其它文档（prompt-template.md / prompt-mapping.md）
> 凡与本文件冲突的，一律以本文件为准。
>
> **沉淀时间**：2026-09-07。与 `NORCY数字人房产版` skill 的 `tools/build_board.py`（看板自出英文提示词）产出一致。

---

## 0. 一句话结论

稳定的核心是 **H3 官方 Ref2VA 六段式 + audio reuse/fully_copy + 逐字 `<d>` 口播 + 正向约束**，
**不写 NEGATIVE**（node 16 无 negative_prompt 参数，写了也无效，反而因双引号触发字幕）。

---

## 1. 六段式结构（必须按此顺序，缺一不可）

```
subject_definitions:
summary:
retention_analysis:
detailed_description:
overall_soundscape:
non_diegetic_music:
```

| 段 | 作用 | 必写要点 |
|---|---|---|
| subject_definitions | 锁形象 + 音频 + 场景锚点 | `<Subject 1>` 主播（来自 `<Picture 1>`）；`<Audio 1>` 映射给 S1；`<Picture 2/3/...>` 各场景锚点；`<Subject 2/3/...>` 对应环境 |
| summary | 一句话总览 | 开头 `[reference generation + audio reuse]`；`<Audio 1>` reused 1:1 作最终音轨 |
| retention_analysis | 留存点 | 每个 Subject 一行 `fully_preserved`；主播标 `(appears in [Shot N])`；`<Audio 1>: fully_copy` |
| detailed_description | 镜头/动作/运镜/口播时间线 | 见 §3 |
| overall_soundscape | 音轨 | 保留 `<Audio 1>` 完整信号里的环境音/呼吸 |
| non_diegetic_music | 配乐 | 仅保留源信号里已有的；不额外加 |

---

## 2. 五条铁律（V30/V31 实锤）

### 铁律 A · 音频复用写 `[reference generation + audio reuse]` + `<Audio 1>: fully_copy`
不是 "audio reference"，是 **audio reuse**（复用整段音频 1:1 作最终音轨）。
summary 与 retention_analysis 都要写。

### 铁律 B · 口播用 `<d>[Chinese] 原文</d>` 逐字容器
```
She speaks the supplied line verbatim: <d>[Chinese] 你敢相信吗？西北新城四号地铁口，单价不到一万。</d>
```
- 0 英文双引号包中文（官方 base-en 4.5：**双引号 = 屏幕文字 = 字幕元凶**）
- 阿拉伯数字**原文保留在 `<d>` 里**，读法交给 H3 原生中文 TTS，不人为加拼音/中文锁（官方六段式无此要求）
- 每镜 = 一个完整语义句（15-25 字），不切碎

### 铁律 C · 0 NEGATIVE 段
- 官方 base-en / ref-en：**节点无 negative_prompt 参数**，写了无效。
- 防字幕 / 防伪口播一律用**正向陈述**（见 §4），不用 "NO ..." 列表。
- ⚠️ 写 NEGATIVE 时极易顺手用双引号包中文 → 直接触发字幕。这是早期 V24 翻车的根因之一。

### 铁律 D · 时间戳与说话人标签
```
[Shot 1] Live-action, cinematic. The shot opens on ..., composed from the anchor in <Picture 2>.
[Shot 2] At 00:05.000, the shot cuts to ..., composed from the anchor in <Picture 3>.
```
- 第 1 镜**无时间戳**；第 2 镜起 `At 00:SS.000`（SS = 前面镜时长累计，补零 2 位）
- 说话人写 `<Subject 1> (S1)`；跨镜保留身份写 `keeping the same visible identity from <Picture 1>`
- 风格标签固定 `[Shot N] Live-action, cinematic.`
- `<Picture N>` 是**独立构图锚点**，换场景后编号跟着变（看板 `scenePicRef()` 自动处理）

### 铁律 E（已废弃 · 发音锁）

~~原「逐字拼音锁 + 数字中文发音锁」为自创推测项，官方 base-en/ref-en 与社区配方（aireiter）均未要求；
2026-09-07 按用户要求移除，口播朗读完全交给 H3 原生中文 TTS（`<d>[Chinese]` 逐字容器已足够）。~~

---

## 3. detailed_description 单镜写法（模板）

```
[Shot 1] Live-action, cinematic. The shot opens on <场景英文>, composed from the anchor in <Picture 2>.
<Subject 1> (S1), the host from <Picture 1>, stands <站位>, <运动(含手势)>. <运镜>.
She speaks the supplied line verbatim: <d>[Chinese] <口播原文>。</d>
```

- 站位/运动/运镜：优先取看板 `shot_en` 预置精确英文；用户改过中文则该镜回退翻译
- 闭嘴收尾用 **正向 `Across all shots`（按镜数自适应）约束**（见 §4），不写 NEGATIVE

---

## 4. 防字幕 / 防伪口播（正向陈述，替代 NEGATIVE）

放在 `detailed_description` 末尾的 `Across all shots`（按镜数自适应）段（build_board.py 的 `acrossDefault(n)` 默认值，已验证）：

```
Across all shots (按镜数自适应：2 镜=Across both shots / 3+ 镜=Across all N shots，build_board.py 的 `acrossDefault(n)` 已实现), the performance stays inside the real boundaries of <Audio 1>:
it neither completes an unfinished opening nor extends, repeats or continues the line
past the audio's actual ending, and the mouth rests closed during any silence or pause.
Natural blinking, breathing, slight eye movement and small head-and-shoulder motion are allowed;
there is no exaggerated waving beyond the host's natural presenting style,
no sudden turn and no sustained occlusion of the mouth.
```

- **防字幕**：靠"全程 0 引号 + 不写 NEGATIVE"实现 —— ⚠️ **0 引号包含 `<d>` 内部**
  （2026-09-18 实锤：6 个成片里**唯一**出字幕的那一镜，就是 `<d>` 唯一带中文引号的那一镜；
  画面字幕就是 `<d>` 原文按标点切块渲染的）。参考图自带招牌/字（如校门）要保留，
  但写法是 `... MUST remain visible`（**别把招牌上的文字写进 prompt** —— 那本身就会引入引号）
- **防伪口播（闭嘴定格）**：靠上面 `mouth rests closed during any silence or pause` +
  时长 = 净念稿 + 尾部 ≤0.5s（不主动加余量）；固定镜/静态展示镜务必给足动作指令占用尾段
- **身份防漂移**：靠 `retention_analysis` 的 `fully_preserved` + `check_identity.py` 机械核对 hostDesc（见 prompt-mapping.md §0）
- **环境防漂移（2026-09-18 新增）**：`<Subject 2>` **不许是纯指代**
  （`the setting visible behind the host in <Picture 1>` 这种）。H3 是**参考图条件生成、
  非首帧锁定** → 描述越空，重跑时背景越容易漂（实锤：同一镜提交参数**逐字节相同**，
  上部灰度却从 74 变 130，形象照是 57）。要写实：墙色/家具位置/灯与光源/桌面物件/色调/照度。
  本技能用 `episode.json["envDescEn"]` + `env_def()` 自动接进
  `<Subject 2>` / `summary` / `retention_analysis` 三处。

---

## 5. 语速与时长（已重校）

| 指标 | 值 |
|---|---|
| 目标语速 | **4.8 字/s**（音节÷4.8 反算单镜时长，填满不留空档）|
| 告警语速 | 5.2 字/s |
| 硬极限 | **5.5 字/s**（超过才开始有吞字风险）|
| 时长定法 | 🔴 **时长服从口播** —— `时长 = 音节 ÷ 4.8`（取 0.5s 倍数）；禁止压台词、禁止留空档 |
| 单镜时长 | **3-8s 常规；>8s 也可（user 2026-09-15 明确「超过 8s 一镜没有问题」）** ｜ 硬上限 15s |
| 段总长 | ≤15s（能压进 15s 就单段一次跑，省拼接）|

> ⚠️ 旧值 3.0/3.5 目标、4.0/4.5 极限**已被实测推翻**（V21 每镜 5s 装 25 字 = 5.0 字/s 是最稳一版）。
> 语速按**总音节**算：总音节 = 汉字数 + 阿拉伯数字展开后的音节数（100→一百=2）。

---

## 6. V30 vs V31 写法对照（同一范式，两种交付形态）

| 项 | V30（看板自出）| V31（taskspec 直接提交）|
|---|---|---|
| 六段式 | ✅ | ✅ |
| audio reuse + fully_copy | ✅ | ✅ |
| `<d>[Chinese]` 逐字 | ✅ | ✅ |
| 0 双引号 / 0 NEGATIVE | ✅ | ✅ |
| 门在画面右侧（V31 专项）| — | summary + Shot1 写 `front door on the right side of the frame` |

**结论**：两版写法同根同源、均稳定，都是官方六段式 + audio reuse/fully_copy + `<d>` 逐字 + 0 NEGATIVE + 正向 CLEAN-FRAME 约束，**均不含自创发音锁**（口播朗读交 H3 原生中文 TTS）。差异仅在交付形态（看板自出 vs taskspec 直提）与"门位置"等专项。

---

## 7. 完整实战样例（西北新城 V31 结构，已验证）

```
subject_definitions:
<Subject 1> is the female real-estate host from <Picture 1>, the only visible person and the only visible speaker, assigned (S1). <Picture 1> provides her visible facial identity, hairstyle, clothing, accessories and body proportions.
<Audio 1> is the complete supplied audio segment for the target video, mapped to <Subject 1> (S1) as the performing voice.
<Picture 2> is the composition anchor for [Shot 1], showing the entrance dining and kitchen area.
<Subject 2> is the entrance dining and kitchen environment from <Picture 2>.
<Picture 3> is the composition anchor for [Shot 2], showing the finished living room.
<Subject 3> is the finished living room environment from <Picture 3>.

summary:
[reference generation + audio reuse] A 9:16 vertical real-estate showcase in two shots. <Subject 1> (S1) first pushes open the front door located on the right side of the frame of <Subject 2> and walks forward into the entrance dining and kitchen area, then steps backward through the finished living room of <Subject 3> after the cut at 00:05.000, presenting the property to the viewer with crisp, decisive host gestures. As the only visible speaker, her mouth, jaw, breath pauses and expression follow the actual vocal activity in <Audio 1>, which is reused 1:1 as the complete final audio track.

retention_analysis:
<Subject 1> (appears in [Shot 1], [Shot 2]): fully_preserved - the visible identity from <Picture 1> is retained.
<Picture 2> ([Shot 1] composition anchor): fully_preserved - the entrance dining and kitchen area is retained.
<Subject 2> (appears in [Shot 1]): fully_preserved - the entrance dining and kitchen environment is retained.
<Picture 3> ([Shot 2] composition anchor): fully_preserved - the finished living room is retained.
<Subject 3> (appears in [Shot 2]): fully_preserved - the finished living room environment is retained.
<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as the target video's complete final audio track.

detailed_description:
[Shot 1] Live-action, cinematic. The shot opens on the entrance dining and kitchen area of <Subject 2>, composed from the anchor in <Picture 2>. <Subject 1> (S1) stands at the doorway on the right side of the frame, framed from the knees upward at the camera distance shown in <Picture 2>. She pushes the front door on the right side of the frame open, steps through the doorway, and walks forward into the room, moving from the right toward the centre while her left and right hands gesture naturally in alternation. She speaks the supplied line verbatim: <d>[Chinese] 你敢相信吗？西北新城四号地铁口，单价不到一万，端头南北通透双阳台设计。</d>

[Shot 2] At 00:05.000, the shot cuts to the finished living room of <Subject 3>, composed from the anchor in <Picture 3>. <Subject 1> (S1), keeping the same visible identity from <Picture 1>, stands in front of the living room facing the camera and steps backward while speaking with natural crisp real-estate-host gestures in alternation. She speaks the supplied line verbatim: <d>[Chinese] 6米阔景大横厅，130平四房，空间开阔敞亮，通透感直接拉满，低预算超级改善尺度。</d>

Across both shots, the performance stays inside the real boundaries of <Audio 1>: it neither completes an unfinished opening nor extends, repeats or continues the line past the audio's actual ending, and the mouth rests closed during any silence or pause. Natural blinking, breathing, slight eye movement and small head-and-shoulder motion are allowed; there is no exaggerated waving beyond the host's natural presenting style, no sudden turn and no sustained occlusion of the mouth.

overall_soundscape:
The ambient sound, breath and non-musical vocal detail present in <Audio 1> are retained with the complete supplied signal.

non_diegetic_music:
Any music already contained in <Audio 1> is retained only as part of the reused source signal. No additional non-diegetic music is introduced.
```

## 8. 稳定出片三防（抽卡治理 · 2026-09-07 新增）

> 目标：减少抽卡概率、提高稳定出片。按严重程度排序；prompt 层已兜底，节点层待工作流对接。
> 依据：官方 h3-prompt-writing SKILL.md（六段式 / audio reuse / `<d>`） + 社区 HuggingFace #55（红斑实锤） + agihunt #2（H3 指令遵循弱）。

### 防①（主要）：人物不按口播文案说话
- **根因**：audio reuse 未生效 -> H3 回退 free generation 自己 TTS（念错/加词）；社区实锤 H3 指令遵循弱，单靠 `<d>` 自读不稳。
- **prompt 层（已落地）**：① 铁律 A 锁 `[reference generation + audio reuse]` + `<Audio 1>: fully_copy`；② 铁律 B `<d>[Chinese] 原文</d>` 逐字。
  ~~③ 新增 VERBATIM 硬约束（locks 首条）：口播=`<d>` 块内逐字，禁止增删改任何字/音节，末字即闭嘴。~~
  → **2026-09-13 按用户指令全删**：`CRITICAL VERBATIM CONSTRAINT` 属自造 imperative 块（官方 refs 中 `CONSTRAINT` 出现 0 次；官方逐字机制就是 `<d>` 容器本身，用 `says:` 句式即可），用户实测此类自造块会污染视频。不再写。
- **节点层（待对接）**：确认 audio 槽位传=文案的音频文件（命根子；音频对不上=人物不按文案说）。

### 防②（次要）：字幕
- **根因**：引号包中文（base-en 4.5 双引号=屏幕文字） + NEGATIVE（顺手双引号） + audio reuse 失效时 H3 自 TTS 自动加字幕。
  ⚠️ **2026-09-18 补一条实锤**：`<d>` **内部不豁免** —— 画面字幕就是 `<d>` 原文按标点切块渲染的
  （连动效 emoji 都带上）。6 个成片里唯一出字幕的那一镜，正是 `<d>` 唯一带中文引号的那一镜。
  且**引号是概率性触发而非开关**：同一提示词（sha1 相同）重跑两次，一次出字幕一次干净
  → 既要做**强制剥离**（`write_prompts.py` / 提交路径两道），也要靠**抽帧自检**兜住复发。
- **prompt 层（已落地）**：0 引号（含 `<d>` 内） + 0 NEGATIVE + CLEAN-FRAME 五约束 + **summary 显式写 "no subtitles, no on-screen text"**。（~~VERBATIM 约束覆盖~~ 已于 2026-09-13 按用户指令删除，见 §8 防①）
- **检测层（已落地 · 2026-09-18）**：`tools/check_frames.py` —— 底部字幕带的**边缘密度时序波动**
  ≥ 3.0 即可疑（真片实测：坏 6.0 / 好 0~1.6）。它同时导抽帧拼图给人一眼确认。
  ⚠️ 已弃用「纵向行剖面峰值比」（实测无区分度：干净的 2.09 反高于有字幕的 1.70）。
- **节点层（待对接）**：确认工作流无自动字幕节点。

### 防③（次要）：红斑（面部红块 artifact）
- **根因（社区 HuggingFace #55 实锤）**：Ref2VA 模型固有 **temporal colour drift**，脸颊卡通式红块；参考图无、prompt 未要求；**去掉颜色/红/blush 措辞验证无效**；改采样步数（8->20）无效；Realism LoRA 能压（strength 1.0 消失）但脆弱（某些分辨率仍出现）。
- **prompt 层（弱，已落地）**：subject_defs 加 `natural even skin tone, no blush, no red patches`；locks 加 `CRITICAL SKIN CONSTRAINT`。仅弱缓解，不指望解决。
- **节点层（待对接 · 真压制）**：① 工作流挂 **Realism LoRA**；② 提高 anchor（guide frame）密度；③ `reference_image_size = max`（社区 @xDFINx 建议提脸保真）；④ 避 wide shot（讨论 #30：wide shot 脸小更易形变）。

### 高效率原则（不堆约束）
- 三防均用**正向陈述**，不写 NEGATIVE（铁律 C）。
- 红斑 prompt 层只加 1 句弱声明，真解在节点层 -> 不浪费 token。
- 主要问题靠 **audio reuse 命根子 + `<d>[Chinese]` 逐字容器** 双保险（不用自造 imperative 块）。

## 9. 口播数字写法（TTS 误读治理 · 2026-09-08 实锤）

> 依据：官方 h3-chinese-narration 技能 路线A 第 3 条「歧义 token 写显式中文读音」（如 AI 必须写成 ai-ai，禁止读字母）；叠加本次实听失败（口播 "98 万" 被 H3 中文 TTS 读成 "九雷八万"）。
> 性质：不是发音锁（发音锁=自创逐字拼音/强迫转换约束，已按用户 9/7 指令删除）。本规则是口播文本直接写成正确的中文说法——本来就该这么读，技能字数核算 digitSyllables 也一直按 "98=九十八=3 音节" 算。

### 铁律：口播 line 字段一律用中文数字写法
- 阿拉伯数字在逐字口播块里会被 TTS 歧义读作错音。口播文案里的数字必须写成中文读音：
  - 85 平 -> 八十五平
  - 98 万 -> 九十八万
  - 3000 多 -> 三千多（本就是中文，无需改）
- 改完后逐字口播块内不得再出现阿拉伯数字（如 98 / 85）；若需说明，只能写在 notes 字段（notes 不被朗读）。
- 中文字数 = 原阿拉伯数字的音节数（九十八万=4 字 = 98万 的 1+3 音节），语速核算不受影响。

### 配套：音频源必须同源
- 本技能默认 audio reuse + fully_copy：音频 1 即最终音轨。若音频 1 是用 "98万" 这种阿拉伯文本生成的，音频本身就会念错，与逐字口播块改中文无关——嘴型对但声音错。
- 因此：生成音频 1 的音色/克隆音频时，文案也必须用中文数字写法（九十八万 / 八十五平），与 line 字段保持一致。

---

## 10. V34 参考基线（2026-09-08 用户实测稳定，定为技能默认结构）

> 来源：用户测过 `board_jiangnan_v34.html` 多次稳定，明确"技能就参考这一版"。本技能默认输出结构 = V34。

### V34 项目事实
- 项目：江南壹号（台州三门，85 平两室两厅，98 万，月供三千多）
- 结构：1 段 / 3 镜 / 15.0s，语速 5.0 / 5.0 / 4.8 字/s（全 ≤ 5.5 硬极限）
- 图片：host（黑色西装销售，node14 单绑）+ 客厅A（node13）+ 客厅B（node68，客厅全景·卧室门洞）= 3 图 2 场景
- 成本：≈ 855 RH 币 ≈ 3.42 元

### V34 写法（= 技能默认结构，已沉淀进 §0-§9）
- 官方六段式（§1）+ `[reference generation + audio reuse]` + `<Audio 1>: fully_copy`（铁律 A）
- 口播 `<d>[Chinese] 原文</d>` 逐字（铁律 B），**阿拉伯数字写中文读音**（§9：八十五平 / 九十八万）
- 0 双引号 + 0 NEGATIVE（铁律 C）
- 三防（§8）：CLEAN-FRAME（防字幕）+ SKIN 弱声明（防红斑，真压制靠节点层 Realism LoRA）；防"不按文案说"靠 audio reuse 命根子 + `<d>[Chinese]` 容器本身（~~VERBATIM 硬约束~~ 已于 2026-09-13 按用户指令删除）
- `Across all shots` 按镜数自适应闭嘴约束（§4，build_board.py `acrossDefault(n)`）
- host 单绑 node14（V34 实测稳，不再双绑 node98 兜底；见 `segmentation-rules.md` §4）

### 默认 4 传图节点（用户 2026-09-08 要求）

> 🔴 **【通用版 v1.0 起对本节不适用】** 本版工作流 `2102004118796718081` 只有**一个**图槽
> `node36.image`，没有场景图、也没有 13/68/73/98/99 这些槽位。
> 本版绑定规则见 `references/node-binding.md` §2。以下内容**仅作为房产版历史记录保留**。

- V34 本身用 3 图已稳；按用户要求技能**默认开启 4 个传图节点** = host(node14) + 3 场景(node13/68/73)。
- 第 4 张场景图走 node98（extended-4scene）；node99 默认关闭（见 `node-binding.md` §1 + `segmentation-rules.md` §4）。
- 新项目出 storyboard 时，场景图默认给到 3 张（共 4 图），装配节点映射 host→14 / 场景→13/68/73。

---

## 11. 🔊 V2 音色克隆范式（2026-09-15 新增 · 仅 V2 工作流 `2099761270269505537`）

> V2 在 V34 范式基础上**仅改动音频相关部分**，其余六段式结构、三防、数字写法全部保留。

### 11.1 与 V1 的核心差异

| 项 | V1（full_track 模式） | V2（voice_clone 模式） |
|---|---|---|
| `<Audio 1>` 是什么 | 完整口播音频，1:1 复用为最终音轨 | 音色参考音频，H3 从中提取音色特征 |
| 口播内容来源 | 音频本身就是口播 | prompt 里的 `<d>[Chinese] 原文</d>` |
| 口型同步 | 跟音频走，完全精确 | 跟合成语音走，精确同步 |
| summary 标签 | `[reference generation + audio reuse]` | `[reference generation + audio voice clone]` |
| retention 写法 | `<Audio 1>: fully_copy - 1:1复用` | `<Audio 1> (voice timbre reference): fully_preserved - 音色一致` |
| 所需节点 | 无（V1 工作流无 ref_audio） | node 115（ref_audio_0）+ node 116（预留） |

### 11.2 V2 subject_definitions 追加

在主播定义后追加一行：

```
<Audio 1> is the voice reference sample from ref_audio_0 — a clear recording of <Subject 1>'s
natural speaking voice, used as the timbre reference for all spoken dialogue in this clip.
```

### 11.3 V2 summary 写法

把 V1 的 "As the only visible speaker, his mouth...which is reused 1:1 as the complete final audio track." 替换为：

```
in a voice cloned from the timbre and natural speaking cadence of <Audio 1>.
The mouth and jaw movements synchronize naturally with the cloned voice delivering the line.
```

### 11.4 V2 retention_analysis 写法

把 V1 的 `<Audio 1>: fully_copy` 行替换为：

```
<Audio 1> (voice timbre reference for <Subject 1>): fully_preserved — the character's voice
stays consistent with the reference timbre and natural speaking cadence throughout the clip.
```

### 11.5 其余部分不变

- 六段式结构不变（subject_definitions / summary / retention_analysis / detailed_description / overall_soundscape / non_diegetic_music）
- detailed_description 每镜写法不变（`<d>[Chinese] 原文</d>` 仍是逐字容器）
- 三防不变（CLEAN-FRAME / SKIN / 防乱说话）
- 数字写法不变（阿拉伯数字写中文读音）
- `Across all shots` 闭嘴约束不变
- 图槽映射不变（14 形象 / 13 场景1 / 68 场景2 / 73 场景3）
- 槽位必满铁律不变（场景图不够用形象照填充）

### 11.6 切换方式

在 storyboard.json 的 enBlock 里设置 `"audioMode": "voice_clone"` 或 `"audioMode": "full_track"`，
`build_board.py` 的 JS 会根据此字段自动选用对应的 prompt 模板。默认值 = `full_track`（兼容 V1 看板）。
