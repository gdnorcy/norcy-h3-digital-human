# -*- coding: utf-8 -*-
"""接力模式「暂停」口径守卫 —— 2026-11-19 用户定：

    「这样我们暂时取消掉接力模式，你修改一下技能。」

背景（实测收据）：同一期、同一套提示词，只换起步方式 ——
  · 并发版 ΔV −1.6~−2.2，色相正常；接力版 −2.5~−3.5，且第 3~4 代深蓝压黑、橙色发灰、背景偏绿（不可逆）
  · 耗时 9min（并发）vs 27min（接力串行）
  · 段间：构图锁 + 固定镜头 + 双端锁定已经把段间压住，接力收益≈0

钉死四件事，谁改回去谁红：
  ① §0.1 说的是「接力已暂停、走并发 + 构图锁」，**不再是**「先提示走接力」
  ② 接力章节挂了暂停横幅，但**工具保留**（chain_relay.py 接口不变，用户主动要才手工跑）
  ③ 接缝口径不变：一律**硬切**（v1.41 的结论不因暂停而失效）
  ④ 版本号 / 更新说明对得上（首行当前版本 + 有对应 H2 段）

零成本：纯文本断言，不联网、不提交任务。
"""
import pathlib
import re
import sys

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("   ✅ " if cond else "   ❌ ") + name + (("   " + detail) if detail and not cond else ""))


md = (SKILL / "SKILL.md").read_text(encoding="utf-8")
upd = (SKILL / "更新说明.md").read_text(encoding="utf-8")
relay = (SKILL / "tools" / "chain_relay.py").read_text(encoding="utf-8")
seam = (SKILL / "tools" / "seam_check.py").read_text(encoding="utf-8")

print("\n▶ 1) §0.1：接力已暂停，默认走并发")
check("§0.1 小节在位", "### 0.1" in md)
check("§0.1 明写接力暂停", ("接力模式暂时停用" in md) or ("接力已暂停" in md) or ("接力已停" in md))
check("§0.1 明写走并发", "走并发" in md or "默认一律走并发" in md)
check("§0.1 保留了识别信号清单", all(k in md for k in ("一镜到底", "边走边说", "连续运镜")))
check("§0.1 写清了并发上限（不许许诺 3）",
      "421" in md and ("只跑得动 2" in md or "只跑 2 个" in md or "只跑 2" in md))
check("§0.1 明确「不许自己悄悄调 chain_relay」", "不许自己悄悄" in md)

print("\n▶ 2) 旧口径必须已作废（防止回潮）")
check("文档不再有「先提示走接力模式」这个主动推荐口径", "先提示走接力模式" not in md)
check("「这条要主动提」已标注作废或已改写",
      ("这条已作废" in md) or ("这条要主动提" not in md))
check("接力章节挂暂停横幅", "本模式暂停" in md or "接力模式暂停" in md or "接力模式暂时停用" in md)

print("\n▶ 3) 工具保留（暂停 ≠ 删除）")
check("chain_relay.py 还在包里", (SKILL / "tools" / "chain_relay.py").exists())
check("chain_relay 仍是可跑的 CLI", "--client" in relay and "--episode" in relay)
check("--blend 默认 0（硬切）",
      "default=0.0" in relay or bool(re.search(r'"--blend".{0,80}default=0\.0', relay, re.S)))
check("文档写明「用户主动要才手工跑」", "手工" in md)

print("\n▶ 4) 接缝口径不因暂停而变：一律硬切")
check("文档仍有「接缝一律硬切」", "接缝一律硬切" in md)
check("seam_check 不再推荐淡化", '"局部淡化' not in seam)
check("seam_check 判据横幅不推淡化", "0.12~0.16s 淡化" not in seam)

print("\n▶ 5) 版本号与更新说明对得上")
_m = re.search(r"^> \*\*版本 (v[\d.]+)", md, re.M)
cur = _m.group(1) if _m else ""
first = upd.split("\n")[0]
check("取到当前版本号", bool(cur), cur)
check("首行标注当前版本 " + cur, cur in first, first[:80])
check("有当前版本的 H2 段", ("## " + cur + " 有什么变化") in upd)
check("更新说明里讲了「接力暂停」", "接力" in upd and ("暂停" in upd or "停了" in upd))

print("\n" + "=" * 70)
if FAIL:
    print("❌ FAIL %d 项：" % len(FAIL))
    for x in FAIL:
        print("   -", x)
    sys.exit(1)
print("✅ ALL OK（%d 项）—— 接力暂停口径一致" % len(OK))
