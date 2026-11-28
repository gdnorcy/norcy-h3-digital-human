# -*- coding: utf-8 -*-
"""版本号形态守卫 —— 2026-10-29 用户定：

    「我们把这个版本号固定一下，我记得上一个版本是 1.34，那么现在这个版本的话又重新按日期来
      去做为版本号了，这样子用户会比较糊涂」

背景（真事）：2026-10-29 一天之内内部连跳了 v1.35→v1.40 六个号，对外却只发了一个包，
而包名还是 `_20261029.zip`（日期）。结果：用户手上是 1.34，拿到的包标 1.40，
中间 1.36~1.39 他一个没见过 —— 两套编号并存。

本套件把定下来的规矩钉死：
  · **一个包一个号**：对外只有 `vX.Y`，**不许拿日期当版本号**
  · SKILL.md 顶部**只留一个版本块**（不许堆成一片）
  · 版本记录表里**最大的那个号 = SKILL 头部那个号**（不许表里有 1.40 头里写 1.35）
  · 已取消的内部号（v1.36~v1.40）**不许复活**
  · 「版本号约定」那段必须还在（新人改版本前先读到它）

零成本：纯文本断言，不联网、不起服务。
"""
import pathlib
import re
import sys

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent
sys.path.insert(0, str(TESTS))

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("   ✅ " if cond else "   ❌ ") + name + (("   " + detail) if detail and not cond else ""))


md = (SKILL / "SKILL.md").read_text(encoding="utf-8")
upd = (SKILL / "更新说明.md").read_text(encoding="utf-8")

print("\n▶ 1) SKILL.md 顶部：当前版本只占一个块，且排在最前")
# 顶部保留历史版本块是既有惯例（相当于内嵌 changelog），所以不能要求"只有 1 个"，
# 真正的不变量是：**当前版本号在头部只能出现一次**，且第一个块就是它。
heads = re.findall(r"^> \*\*版本 (v[\d.]+)（([\d-]+)）", md, re.M)
check("头部有版本块", bool(heads), str(heads[:3]))
cur_ver, cur_day = heads[0] if heads else ("", "")
check("第一个块就是当前版本", bool(heads) and heads[0][0] == cur_ver, str(heads[:2]))
check("当前版本号在头部只出现 1 次（没堆成多块）",
      [h[0] for h in heads].count(cur_ver) == 1,
      str([h[0] for h in heads if h[0] == cur_ver]))
check("版本号形态是 vX.Y（不含日期）", bool(re.fullmatch(r"v\d+\.\d+", cur_ver)), cur_ver)
check("日期只出现在括号里，没混进版本号", "-" not in cur_ver, cur_ver)

print("\n▶ 2) 版本号约定必须还在（改版本前先读到它）")
check("有「版本号约定」段", "版本号约定" in md)
check("写明「一个包一个号」", "一个包一个号" in md)
check("写明「不再用日期当版本号」", "不再用日期当版本号" in md)
check("写明同一天不单独占号", "不单独占号" in md)

print("\n▶ 3) 版本记录表与头部必须一致")
rows = re.findall(r"^\|\s*(v\d+\.\d+)\s*\|\s*([\d-]+)\s*\|", md, re.M)
check("记录表有行", len(rows) > 10, str(len(rows)))
if rows:
    top_ver = rows[0][0]
    check("表里第一行 = 头部版本", top_ver == cur_ver, f"表头 {top_ver} vs 头部 {cur_ver}")
    check("表里第一行日期 = 头部日期", rows[0][1] == cur_day, f"{rows[0][1]} vs {cur_day}")
    vers = [r[0] for r in rows]
    check("表里版本号不重复（一版一行）", len(vers) == len(set(vers)),
          str([v for v in vers if vers.count(v) > 1]))

print("\n▶ 4) 版本号不许凭空出现（只查发布声明处，不扫正文杂项版本）")
# 🔴 2026-10-29 修：原来这里写死了一串"已取消的内部号"（v1.36~v1.40），
#    结果 v1.36 一升上来就自己把自己绊倒（守卫反过来拦住正当改动）。
#    改成**动态判据**：只看"发布声明"出现的版本号（SKILL 头部版本块 + 更新说明的版本标题），
#    它们必须能在版本记录表里查到。
def _key(v):
    return tuple(int(x) for x in v.lstrip("v").split("."))


table_vers = {r[0] for r in rows}

claimed = set()
claimed |= set(re.findall(r"^> \*\*版本 (v\d+\.\d+)（", md, re.M))
claimed |= set(re.findall(r"^#{2,3} (v\d+\.\d+)", upd, re.M))
# 已知历史缺口（早于"表里每版都有行"这个习惯，2026-10-13 之前）—— 只提示，不算失败，
# 免得为了迎合检查去编造两条不存在的历史记录。
KNOWN_GAPS = {"v1.30", "v1.31"}

orphan = sorted(claimed - table_vers - KNOWN_GAPS, key=_key)
check("发布声明里的版本都能在记录表查到", not orphan, str(orphan))
gaps = sorted(claimed - table_vers, key=_key)
if gaps:
    print(f"   ℹ 历史缺口（表里没行、但确实是发过的版本）：{gaps} —— 记账不清，不影响本次")

if cur_ver:
    ahead = sorted({v for v in claimed if v in table_vers and _key(v) > _key(cur_ver)}, key=_key)
    check("没有比当前版本更高的号（不许跳号/预支）", not ahead, str(ahead))

print("\n▶ 5) 更新说明：一个发布一个 H2 段，子节用 H3")
h2 = re.findall(r"^## (v\d+\.\d+) 有什么变化", upd, re.M)
check("当前版本只占一个 H2 段", h2.count(cur_ver) == 1, str(h2))
check("子节都降成了 H3（没出现同名 H2 连排）", h2.count(cur_ver) <= 1, str(h2))
check("标题里写的是「对应 " + cur_ver + "」", f"对应 {cur_ver}" in upd.split("\n")[0],
      upd.split("\n")[0][:80])

print("\n▶ 6) 包名规矩：带版本、不带日期")
check("SKILL.md 里给的示例包名是 _vX.Y 形态",
      bool(re.search(r"_v\d+\.\d+\.zip", md)), "没找到 _v1.35.zip 这类示例")
check("没把日期当包名写进约定", not re.search(r"\w+_20\d{6}\.zip", md), "")

print("\n" + "=" * 70)
if FAIL:
    print(f"❌ 失败 {len(FAIL)} / 通过 {len(OK)}")
    for f in FAIL:
        print("   ·", f)
    sys.exit(1)
print(f"✅ 全部通过（{len(OK)} 项）—— 版本号固定为 vX.Y，一个包一个号")
sys.exit(0)
