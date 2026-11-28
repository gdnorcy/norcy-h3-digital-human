# examples · 样例文件

放在这里的都是**示意数据**，不用来真跑。真跑请按下面命令建你自己的客户与期。

| 文件 | 是什么 | 怎么用 |
|---|---|---|
| `account.sample.json` | 客户档案样例（会员档位 / 并发 / 到期日） | 看清字段含义；真建客户用 `new_episode.py --init` |
| `episode.sample.json` | 一期主数据样例（**四阶段 + 切割 + 镜头全字段**） | 对着它理解 `episode.json`；完整字段说明见 `references/data-schema.md` §2 |
| `口播文案示例.txt` | 三段式中文口播词 | 拿来当 `--text-file` 的输入试跑 |

## 本版流程长什么样（4 步，2 道人闸）

```bash
# ① 建客户（第一次做这一步要问清会员档位）
python tools/new_episode.py --client 启元科技 --init --member plus --concurrent 3

# ② 建期（素材会被收进 assets/，画幅按形象照自动判定）
python tools/new_episode.py --client 启元科技 --episode 第01期-智能客服上线 \
    --host-img   D:/素材/形象照.png \
    --host-desc  "三十岁出头的男性，短发利落，藏青色西装外套" \
    --host-desc-en "a man in his early thirties with neat short black hair, wearing a navy suit jacket" \
    --voice      D:/素材/音色.wav \
    --text-file  examples/口播文案示例.txt

# ②b 另一条路：客户自己念好了整条语音（不走语音克隆）
#     文案可给可不给；不给就用本地反听出文字（见下面「两条语音路」）
python tools/new_episode.py --client 启元科技 --episode 第02期-原声口播 \
    --voice-mode direct \
    --host-img   D:/素材/形象照.png \
    --voice      D:/素材/客户念好的.wav

# ③ 起看板 → 点「生成语音」（direct 模式是「开始切割」）→ 等语音 + 切割方案
#    然后 agent 用 h3-prompt-writing 写每段提示词：
python tools/write_prompts.py --episode clients/启元科技/episodes/第01期-智能客服上线/episode.json \
    --prompts prompts.json

# ④ 看板：确认切割方案 → 生成首段 → 满意 → 继续生成剩余 → 勾选 → 合并成片
```

## 两条语音路（`voiceMode`，2026-09-23 新增）

| | `clone`（默认） | `direct` |
|---|---|---|
| 客户给什么 | **10~20s 音色样本** + 文案 | **他自己念好的整条语音**（文案可选） |
| 走什么 | 云端语音克隆出整条语音 | 不走克隆，直接切片当音轨 |
| 样例字段 | `voice.timbre` 有值、`speech: null` | `voice.timbre` 为 `null`、`speech` 有值 |
| 阶段① | 「生成语音」 | 「准备语音」→ 按钮「▶ 开始切割」 |

`direct` 模式下没有文案时，会先用本地语音识别**反听**出文字（机器听写，同音字与中英混杂
容易错），所以在闸① 那一步**必须让客户逐段核对** —— 看板每段右侧有 **✎** 可以直接改。
字段细节见 `references/data-schema.md` §2 的 `voiceMode` / `speech` / `tts.kind`。

## `episode.sample.json` 看点

**① 有两个地方都能放提示词，它们必须一致（工具会自动同步两边）**

- `cuts.plan.segments[].promptEn` —— 切割阶段就能写（此时还没有 shots）
- `shots[].promptEn` —— 提交时**真正被读**的地方

`write_prompts.py` 一次写两边、`to_episode()` 会把段上的 prompt 透传进 shots，
所以**任何时点写都安全**。样例里故意留空并设 `allowTemplatePrompt: true`，
是为了让 `build_prompt.py` 能演示内置模板；**真跑时必须是 agent 手写**，
否则自检会硬拦（见 `references/prompt-paradigm.md` §5 第 0 条）。

**② 段长由「真实音频 + 不切断语句」共同决定，不是按字数凑**

样例是 2 段（12.2s + 9.3s），边界落在句号后、并吸附到音频里的真实停顿。
`plan_cuts.py` 先按音节估个大概，再吸附到实际停顿 —— 这就是为什么成片不会出现
"半句话被劈开"或"尾音被剪"。详见 `references/segmentation-rules.md`。

**③ `durationSec` 是切出来那个 wav 的实测时长**

不是算出来的理论值。`node85.duration` 直接用它，所以天然与音频对齐
（自检里 `DUR_MATCH_TOL = 0.15` 是兜底）。

## 想验证样例

样例里的素材路径写成 `assets/host.png` / `audio/s1.wav` 这种**相对期目录**的形式，
但 `examples/` 下并没有这些文件，所以直接跑会因「素材文件不存在」被自检第 12 项拦下
—— 这是**预期行为**，不是 bug（`allowTemplatePrompt:true` 让模板那条路能演示）。

```bash
python tools/build_prompt.py examples/episode.sample.json --dry-run
# 输出：六段式 prompt + 节点绑定（node36 形象照 / node34 对应切片）
# 预期：两条 ❌ 素材文件不存在（占位符）、两条 ⚠ 模板回退
```

要真验证，按上面的「本版流程长什么样」建一个真期，把素材换成真文件即可。
