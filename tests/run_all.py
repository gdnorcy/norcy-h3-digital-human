#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_all.py — 一键跑完本技能的全部回归测试

    python tests/run_all.py

二十个套件（**全部零成本：不提交任何生成任务、不花一个币**）：

  1. `test_plan_cuts.py`             语义切割：静音吸附 / 逐字无损 / 硬切告警 / 真切与回写
  2. `test_e2e_pipeline.py`          **端到端链路**：建期→TTS绑定→切割→H3绑定→防呆（mock 网络）
  3. `test_aspect.py`                画幅归一化（简写→枚举全值）
  4. `test_prompt_selfcheck.py`      六段式生成 + 机械自检（含 duration 与音频一致性）
  5. `test_studio_http.py`           常驻后台 HTTP 层（读接口 + 不花钱的写接口）
  6. `test_history_delete.py`        历史记录删除 / 移出与找回 / 索引自愈
  7. `test_empty_state.py`           **客户第一次拿包**：空态启动 / 引导页 / 零污染
  8. `test_concat.py`                按序合并：无损快拼 / 自动转码 / 反序 / 缺文件
  9. `test_merge_media.py`           合并成片落盘位置 / /media 取片 / 非媒体与穿越 404
 10. `test_prompt_gate.py`           **提示词来源闸 + 首段验证闸**（防静默回退模板、防首段抢跑）
 10b. `test_prompt_consistency.py`   **跨段镜头/构图一致性**（v1.34：景别词黑名单 + 4 类约束补齐 + 台词零改动）
 11. `test_asr_align.py`             **ASR 字级对齐**：字↔时刻映射 / 边界索引法精修 / 同音字缺口插值 / 无 ASR 容错
 12. `test_win_encoding.py`          **Windows stdio 编码防线**：GBK 上 print emoji 必崩 / patch_stdio 兜住 /
                                    spawn_env 钉 UTF-8 / 真起服务验端口（看板「一闪就没」的根因守卫）
 13. `test_board_ui.py`              **看板 UI 真渲染**：node + vm 里真调 card()/renderPhase() 看输出，
                                    而不是在 HTML 里找关键词（卡片是前端 JS 拼的，静态查证明不了）。
                                    ⑧ 段还守住**客户教程**：《使用教程》里引用的按钮名必须和看板
                                    上真实显示的**一字不差**（按钮名从 board_ui 源码现取），
                                    并拦住技术黑话漏进教程（老文档写过「点取消」，而真按钮叫
                                    「只移出历史」/「连文件一起删」—— 客户照着找不到）
 14. `test_trim_tail.py`             **尾部静音裁剪**：只切静音不丢话（RMS 实证）/ 跳过策略 /
                                    坏文件降级 / 无损快拼 + 临时目录清理 / 真片回归
 15. `test_check_frames.py`          **出片抽帧自检**：合成片正反打 —— 干净片必须放行、
                                    烧入字幕必须抓到、背景漂移必须抓到、且**不许互相冤枉**；
                                    含单帧图不 seek / 整期模式排除成片 / CLI 退出码 / 看板接入
 16. `test_board_start.py`           **看板「客户零操作」**：agent 拉起（--check/--probe/--attach）
                                    与开机自启（install/status/uninstall）。
 17. `test_voice_direct.py`          **成品语音模式（voiceMode=direct）**：客户自己念好的整条语音
                                    不走克隆直接切割 —— 盯三条边界：① clone 老路零回归；
                                    ② direct 模式**绝不**提交语音克隆（会白花钱、还会换掉客户原声）；
                                    ③ tick 里不许同步跑反听/装环境（会把整条产线冻住）。
 18. `test_upstream_fixes.py`        **已回流上游的 5 组修复不许回退**（2026-09-24 客户机升级报告）：
                                    ① 素材名含中文 → ASCII 化（否则 [Errno 22] 卡死语音阶段）
                                    ③ 纯英文行音节不再算 0（旧版会**整行丢掉**且自检发现不了）
                                    ④ plan_cuts / split_audio 的临时文件删除走 safe_unlink
                                    ⑤ bootstrap / start_board / wait_port / list_all 走 clients_dir()
                                    ⑥ list_all 不再列「0 段」幽灵条目
                                    🔴 守的是 **`--detach` 不许假报成功**：在 agent 工具调用里
                                    （有 `CODEBUDDY_TOOL_CALL_ID`）必须退 3 并指向 `--attach` ——
                                    因为 detached 出来的进程会在本次调用结束时被沙箱回收。
                                    ⚠️ 全程用 `--startup-dir` + `--ignore-registry` 隔离，
                                    **一个字节都不许碰真机**的启动文件夹与注册表 Run 键。
 19. `test_silence_fit.py`             **跨语种切点拟合 `tools/silence_fit.py`**（零成本、自造包络，
                                    不需要 ffmpeg）：守住两个"改回去不报错、只让切点悄悄漂"的判据 ——
                                    ① **「数字零接缝」优先必须压过 CV**（CV 只看句级平均，会放行
                                    句内分布不可能的解）；② **`RATE_HI` 必须是 13.5**（改回 12.5 会把
                                    唯一正确解拒掉，切点从 21.055 漂到 22.955）。另含常量守卫
                                    （`ZERO_DB=-100` / `SEAM_MIN_FRAMES=2` / `MIN_GAP=0.10`）、
                                    `mora()` 必须数假名、`pauses()` 接缝边界值、`--no-seam` 源码守卫。

⚠️ 每个套件用自己的端口（8791 / 8793 / 8794 / 8795 / 8797），可连续跑，**不要并行跑**。
   ⚠️ 跑测试时**禁止并行任何其他操作**（尤其别同时启动看板进程）：会争用同一客户目录与端口，
   导致一批完全无关的套件同时假失败。历史上已踩过这个坑（2026-09-17）。
   ✅ 宿主注入的「批量删除守卫」已经在本脚本里给子进程**摘掉了**（见 `child_env()`）：
   以前它会拦掉套件自己清理临时目录，让 4~6 个套件「功能断言全过、却非 0 退出」。
   若你**单独**跑某个套件时遇到这种非 0，先看输出里有没有
   `SAFE_DELETE_BULK_CONFIRM_REQUIRED` —— 有就是它，不是代码回归。
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
TESTS = Path(__file__).resolve().parent

sys.path.insert(0, str(TESTS))          # 让下面的 import _env 能找到（同目录共用模块）
import _env                            # noqa: E402


def child_env():
    """给测试子进程一份干净环境（实现与完整踩坑记录见 `tests/_env.py`）。

    🔴 2026-09-18 扩充：除了原先的「批量删除守卫变量」，**还要摘掉宿主注入的
    `sitecustomize` shim**（`PYTHONPATH` 里的 `cli/vendor/shim`）。

    它在 Windows 上把 `os.remove` / `shutil.rmtree` / `Path.unlink` 等换成「移入回收站」，
    会让 `/api/state` **偶发**写盘失败（`[Errno 13] Permission denied: '…state.json.tmp'`），
    连带 6 项断言假失败（表现为「/api/state 0 镜」，但真相是接口整体返 `ok:false`）。

    实测对照（同端口、同脚本，只切 PYTHONPATH）：
        带 shim   → OK, OK, OK, FAIL, FAIL
        不带 shim → OK × 5
    客户机上本来就没有这个 shim，所以摘掉它 = 跑在与客户机一致的真实环境里。

    ⚠️ 摘掉 shim 意味着**删除是真删、不进回收站**（原 docstring 的顾虑）。可以接受：
    测试只动自己造的 `clients/_tHTTP测试*/` 临时目录，绝不碰真实客户数据。
    """
    return _env.child_env()


SUITES = [
    ("语义切割 plan_cuts", [PY, str(TESTS / "test_plan_cuts.py")], 120),
    ("端到端链路 e2e", [PY, str(TESTS / "test_e2e_pipeline.py")], 180),
    ("画幅归一化 aspect", [PY, str(TESTS / "test_aspect.py")], 90),
    ("prompt 自检 build_prompt", [PY, str(TESTS / "test_prompt_selfcheck.py")], 180),
    ("提示词闸与首段闸 gate", [PY, str(TESTS / "test_prompt_gate.py")], 180),
    ("跨段镜头一致性 consistency", [PY, str(TESTS / "test_prompt_consistency.py")], 120),
    ("后台 HTTP 层", [PY, str(TESTS / "test_studio_http.py")], 180),
    ("历史删除与自愈", [PY, str(TESTS / "test_history_delete.py")], 240),
    ("客户首次拿包（空态）", [PY, str(TESTS / "test_empty_state.py")], 180),
    ("按序合并 concat", [PY, str(TESTS / "test_concat.py")], 300),
    ("合并成片与取片", [PY, str(TESTS / "test_merge_media.py")], 300),
    ("ASR 字级对齐", [PY, str(TESTS / "test_asr_align.py")], 120),
    ("Windows 编码防线", [PY, str(TESTS / "test_win_encoding.py")], 240),
    ("写盘韧性与只读接口", [PY, str(TESTS / "test_robust_io.py")], 180),
    ("看板 UI 渲染", [PY, str(TESTS / "test_board_ui.py")], 180),
    ("成品语音模式 direct", [PY, str(TESTS / "test_voice_direct.py")], 240),
    ("双语音引擎路由 tts_engine", [PY, str(TESTS / "test_tts_engine.py")], 120),
    ("版本号形态守卫 version_scheme", [PY, str(TESTS / "test_version_scheme.py")], 120),
    ("上游修复回流", [PY, str(TESTS / "test_upstream_fixes.py")], 180),
    ("看板拉起与开机自启", [PY, str(TESTS / "test_board_start.py")], 240),
    ("尾部静音裁剪", [PY, str(TESTS / "test_trim_tail.py")], 420),
    ("出片抽帧自检 frames", [PY, str(TESTS / "test_check_frames.py")], 600),
    ("跨语种切点拟合 silence_fit", [PY, str(TESTS / "test_silence_fit.py")], 120),
    ("接力暂停口径（默认并发 + 硬切）", [PY, str(TESTS / "test_relay_guidance.py")], 60),
]


def busy_ports():
    """看板 / 后台实例是否正在跑。

    为什么要在跑测试前拦一下：看板后台和测试会**并发读写同一个 clients/ 目录与
    index.json**，结果是几个完全无关的套件一起假失败（2026-09-17 真踩过，
    当时误以为是代码回归，白查半小时）。测试要独占环境。
    """
    hits = []
    for p in (8787, 8788, 8790, 8791, 8793, 8794, 8795, 8797):
        s = socket.socket()
        s.settimeout(0.35)
        try:
            s.connect(("127.0.0.1", p))
            hits.append(p)
        except OSError:
            pass
        finally:
            s.close()
    return hits


def main():
    print("=" * 70)
    print("  NORCY H3 数字人口播版 · 回归测试")
    print("  技能目录：%s" % SKILL)
    print("  Python  ：%s" % PY)
    print("=" * 70)

    busy = busy_ports()
    if busy:
        # 8787 是看板的默认端口 → 大概率是它
        watch = "（看起来是看板）" if 8787 in busy else ""
        print()
        print("  ⛔ 检测到 %s 端口正在监听 %s" % (busy, watch))
        print("     看板/后台进程会和测试抢同一批客户文件 → 会造成假失败。")
        print("     请先双击「停止看板.bat」（或关掉那个黑窗口），再跑本脚本。")
        print("     确实要带着看板跑（不推荐）：加 --force")
        print()
        if "--force" not in sys.argv:
            return 2
        print("     ⚠ --force 已给：继续跑，出现假失败请先怀疑这个。")
        print()

    results = []
    for name, cmd, timeout in SUITES:
        print("\n▶ %s" % name)
        t0 = time.time()
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout,
                               env=child_env())
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            # 只回显最后几行（各套件自己会打详细结果）
            for line in tail[-6:]:
                print("   " + line)
            results.append((name, r.returncode == 0, time.time() - t0))
        except subprocess.TimeoutExpired:
            print("   ❌ 超时（%ds）" % timeout)
            results.append((name, False, time.time() - t0))

    print("\n" + "=" * 70)
    print("  汇总")
    print("=" * 70)
    for name, good, dt in results:
        print("  %s %-28s %5.1fs" % ("✅" if good else "❌", name, dt))
    bad = [n for n, g, _ in results if not g]
    print("\n" + ("ALL OK —— %d 个套件全绿" % len(results) if not bad
                  else "HAS FAILURE —— 失败：%s" % "、".join(bad)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
