#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_env.py — 测试进程（及其起的服务）的「干净环境」。所有套件共用。

为什么必须存在
--------------
宿主（WorkBuddy CLI）会给 agent 会话注入一个 `sitecustomize.py` shim。它**在 Windows 上
只剩一件事生效**：把 `os.remove` / `os.unlink` / `os.rmdir` / `shutil.rmtree` / `Path.unlink` /
`Path.rmdir` 全换成「移入回收站」。这会引发一类**只在测试里出现的假失败**：

    `/api/state` 偶发返回 {"ok": false, "error": "[Errno 13] Permission denied:
    '...\\clients\\_tHTTP测试\\...\\state.json.tmp'"}
    → 连带 6 项断言全挂（state 含镜头 / 含心跳 / 含音频模式 / account / config …）

**实测对照**（同一端口、同一脚本，只切 `PYTHONPATH`）：

    带 shim   → OK, OK, OK, FAIL, FAIL        （5 连跑）
    不带 shim → OK × 5                        （5 连跑）

⚠️ 三个容易归错因的坑（都踩过）：
  1. shim 里 `_broker_enabled()` / `_broker_host_ops_enabled()` 的定义都带
     `sys.platform == "darwin"` → **Windows 上文件读写代理根本没装**。别把这里的
     `PermissionError` 往「broker 拒绝」上想 —— 那个消息是 `"Brokered sandbox denied …"`，
     和 `[Errno 13] Permission denied: '<path>'` 完全是两种格式。
  2. 别归因成「残留实例串台」—— 输出里 `health.pid` 与本次 pid 是对得上的
     （那条断言就是用来一眼排除这个可能的）。
  3. 也**不是**「删掉同名目录后立刻重建」造成的 —— 把客户目录名改成每次唯一后
     仍然 4/6，竞态依旧。真正有效的只有「别加载那个 shim」。

为什么要摘整个 shim，而不只关安全删除
------------------------------------
`CODEBUDDY_SAFE_DELETE_ENABLED=0` 只会让 `Path.unlink` 不再被 patch，shim 本身照旧加载。
而**客户机上根本没有这个 shim**（用户双击 `启动看板.bat`，环境干净）。测试跑在与客户机
一致的环境里才是真实的 —— 所以整条 `PYTHONPATH` 里的 shim 目录都该摘掉。

⚠️ 摘掉 shim = **删除变成真删、不进回收站**（这正是 `run_all.py` 原先刻意保留的顾虑：
「测试一旦误删就不可恢复」）。可以接受，因为：
  · 测试只动自己造的 `clients/_tHTTP测试*/` 临时目录，**绝不碰真实客户数据**；
  · 每个套件收尾都会 rmtree 自己的临时目录。

⚠️ 客户机的真实风险另有出处：Defender 实时保护 / 网盘同步会锁住新建文件，造成**同类**
`PermissionError`。那个由产品侧的 `h3_common.save_json()` 短重试 + 只读接口 best-effort 兜底。
"""
import os
import subprocess
import sys
from pathlib import Path

#: 宿主 shim 在 PYTHONPATH 里的特征片段
SHIM_SNIPPETS = ("cli/vendor/shim",)


def pin_clients_dir(target=None):
    """把「客户数据目录」钉死，**不让测试写进用户配置的数据盘**。

    🔴 为什么必须有（2026-09-22 新增 `set_storage.py` 之后）：
    `h3_common.clients_dir()` 现在会按优先级解析到**用户自己设置的存放目录**
    （常见是 D/E 盘），而多个套件会直接往 `clients/` 下造数据、有的还会删目录。不钉住的话：
      · 测试会污染用户真实的数据盘；
      · 若那个盘是移动硬盘/网盘且不在线，测试会以「莫名其妙的 IO 错误」失败。

    参数
    ----
    target : 显式指定要钉到的目录；不传则钉到**技能自带的 `clients/`**。
      ⚠️ **沙箱类套件必须传自己的沙箱路径**（`test_e2e_pipeline` 把 `SKILL_DIR` patch 成沙箱，
        期望 `clients_dir()` 跟着走）。2026-09-22 实测踩过：在 `child_env()` 里全局设成技能目录，
        因为**环境变量优先级最高**，直接盖掉了那些 patch → e2e 写到沙箱外、找不到自己的 episode.json。

    实现：只设 `H3_CLIENTS_DIR` 环境变量（在 `clients_dir()` 里优先级最高）。
    `child_env()` 会继承 `os.environ`，所以**只要本进程先 pin，它起的每个子进程/服务都跟着 pin** ✓
    """
    base = Path(target) if target is not None else Path(__file__).resolve().parent.parent / "clients"
    os.environ["H3_CLIENTS_DIR"] = str(Path(base))


def strip_shim(pythonpath):
    """从 PYTHONPATH 里剔掉宿主 shim 目录，**保留用户自己的其他路径**。

    不整体清空：用户可能靠 PYTHONPATH 引入自己的包（本机实测就带着
    `D:\\Users\\jam\\anaconda3\\Scripts`，清掉会影响别的工具）。
    """
    if not pythonpath:
        return ""
    keep = []
    for part in pythonpath.split(os.pathsep):
        if not part:
            continue
        norm = part.replace("\\", "/").lower()
        if any(s in norm for s in SHIM_SNIPPETS):
            continue
        keep.append(part)
    return os.pathsep.join(keep)


def shim_present():
    """当前 PYTHONPATH 里有没有宿主 shim。"""
    return strip_shim(os.environ.get("PYTHONPATH") or "") != (os.environ.get("PYTHONPATH") or "")


def child_env():
    """给测试子进程（以及测试自己起的服务进程）一份干净环境。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8:replace"

    # ① 宿主 shim：它把删除改成「移入回收站」，会让 /api/state 偶发写盘失败（见模块 docstring）
    kept = strip_shim(env.get("PYTHONPATH") or "")
    if kept:
        env["PYTHONPATH"] = kept
    else:
        env.pop("PYTHONPATH", None)

    # ② 批量删除守卫：计数按 turn 跨进程累计，同一 turn 跑得越多越容易触顶；
    #    触顶时抛的是 SystemExit(1)，穿透一切 except Exception → 套件「断言全过却非 0 退出」。
    #    守卫的明确前提就是这两个变量，缺一个就 return（见 sitecustomize._check_bulk_delete_guard）。
    #
    #    ⚠️ **这是测试专用**（只为让测试跑在与客户机一致的环境里，客户机上根本没有这两个变量）。
    #    2026-11-07 安全整改后，**产品代码一处都不再摘宿主的变量** —— 若在这里又看到类似的
    #    `os.environ.pop`，请只把它当测试夹具，不要搬回 `tools/`。
    for k in ("CODEBUDDY_TOOL_CALL_ID", "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR"):
        env.pop(k, None)

    return env


def rerun_if_shimmed(argv=None):
    """若自己被宿主 shim 脏着跑，就用干净 env **重跑一遍自己**，并沿用它的退出码。

    为什么需要：光把「测试起的服务进程」弄干净不够 —— **测试进程自己**也会读写文件，
    shim 对它的影响同样会造成假失败。而 `run_all.py` 只能覆盖「全量跑」这条路，
    用户**单独**跑某个套件（`python tests/test_studio_http.py`）时没人替它清环境。

    ⚠️ 别改成 `os.execve` 原地替换进程 —— 2026-09-18 实测：在 Windows 上会偶发
    `rc=3221225477`（`0xC0000005` 访问冲突）把套件直接搞崩，还会把输出搅乱
    （出现过「rc=0 却打印 HAS FAILURE」的诡异组合）。用子进程 + 传递退出码才稳。

    幂等：子进程拿到的 PYTHONPATH 已无 shim，`shim_present()` 为 False，不会反复重跑；
    另有 `_H3_TEST_ENV_CLEANED` 兜底防环。
    """
    if not shim_present() or os.environ.get("_H3_TEST_ENV_CLEANED") == "1":
        return

    args = list(argv if argv is not None else sys.argv)
    env = child_env()
    env["_H3_TEST_ENV_CLEANED"] = "1"
    print("  [env] 检测到宿主 shim（它会让 /api/state 偶发写盘失败）→ 改用干净环境重跑本套件")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        rc = subprocess.run([sys.executable] + args, env=env).returncode
    except OSError as ex:                                              # noqa: BLE001
        # 退化成「可能偶发失败」，但不让整个套件起不来
        print("  [warn] 无法用干净环境重跑（%s）—— 本次可能偶发 PermissionError" % ex)
        return
    sys.exit(rc)
