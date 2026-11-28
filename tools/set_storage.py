#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""set_storage.py — 设置「客户数据存放目录」（NORCY H3 数字人口播版）

为什么需要这个：出片会不断占空间（实测 **6 期 ≈ 1.08 GB**），而技能包默认装在 C 盘。
用户机器 C 盘常见只剩十几 GB，跑到后面会把系统盘撑爆。
所以把这个目录交给用户决定，**首次使用时问一次**，之后所有客户数据都放那儿。

用法（agent 与人都可以调）：
    python tools/set_storage.py                      # 看当前设置（含占用与剩余空间）
    python tools/set_storage.py --dir "D:/你的目录"  # 设置存放目录（会自动建好）
    python tools/set_storage.py --dir "D:/你的目录" --move   # 设置 + 把现有数据搬过去
    python tools/set_storage.py --local              # 配置写进技能目录（便携部署用）
    python tools/set_storage.py --reset              # 恢复内置默认（技能目录内 clients/）
    python tools/set_storage.py --json               # 机器可读（给 agent 判断用）

设计要点
--------
· 配置默认写在 `~/.workbuddy/norcy-h3-storage.json` —— **不在技能目录里**，
  这样升级技能 / 覆盖安装都不会把设置冲掉。
· 读取优先级：环境变量 `H3_CLIENTS_DIR` > 技能目录 `.storage.json` > 上一条 > 内置默认。
· `--move` 是**先完整复制、校验大小与文件数、再删源目录**，不是直接 rename：
  跨盘 rename 本来也是复制+删除，但那样中断就两头不全；先复制后删，中途失败源数据完好。
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_common import (                                          # noqa: E402
    SKILL_DIR, client_data_dir_configured, clients_dir, dir_size_bytes, free_gb,
    is_on_system_drive, load_storage_cfg, now_str, patch_stdio, save_storage_cfg,
    storage_status, STORAGE_CFG_HOME, STORAGE_CFG_LOCAL, STORAGE_ENV,
)

patch_stdio()

MARK = ".norcy-h3-data"          # 目录标记：确认这目录是给本技能用的，避免误搬/误删


def human(n_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n_bytes < 1024 or unit == "GB":
            return f"{n_bytes:.1f} {unit}"
        n_bytes /= 1024
    return f"{n_bytes:.1f} GB"


def show(as_json: bool = False) -> dict:
    st = storage_status()
    st["cfgHome"] = str(STORAGE_CFG_HOME)
    st["cfgLocal"] = str(STORAGE_CFG_LOCAL)
    st["envVar"] = STORAGE_ENV
    st["skillDir"] = str(SKILL_DIR)
    st["defaultDir"] = str(SKILL_DIR / "clients")
    if as_json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return st

    print("═══ 客户数据存放位置 ═══")
    print(f"  当前位置  : {st['dir']}")
    print(f"  设置来源  : {st['source']}")
    print(f"  已配置    : {'是' if st['configured'] else '⚠️ 否（还在用技能目录内的默认位置）'}")
    print(f"  当前占用  : {st['size_mb']} MB")
    print(f"  所在盘剩余 : {st['free_gb']} GB" + ("   ⚠️ 这是系统盘" if st["on_system_drive"] else ""))
    print(f"  配置文件  : {st['cfgHome']}")
    if not st["configured"]:
        print()
        print("  💡 还没设置过。建议**不要**把出片数据放在系统盘（C 盘）：")
        print("     · 6 期实测就要 1 GB 以上，越跑越多；")
        print("     · C 盘一般还要留给系统和其他软件。")
        print('     设置方法：python tools/set_storage.py --dir "D:/你的目录" --move')
    return st


def do_move(src: Path, dst: Path) -> bool:
    """先整树复制 → 校验文件数/字节数 → 再删源。中途失败源数据完好。"""
    if not src.exists():
        print(f"  ℹ️  源目录不存在，没什么可搬的：{src}")
        return True
    src_files = sorted(str(p.relative_to(src)) for p in src.rglob("*") if p.is_file())
    src_bytes = dir_size_bytes(src)
    if not src_files:
        print("  ℹ️  源目录是空的，跳过搬迁。")
        return True

    dst.mkdir(parents=True, exist_ok=True)
    print(f"  → 复制 {len(src_files)} 个文件 / {human(src_bytes)} …")
    for i, rel in enumerate(src_files, 1):
        s = src / rel
        d = dst / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
        if i % 50 == 0 or i == len(src_files):
            print(f"     {i}/{len(src_files)}", flush=True)

    # 校验
    dst_files = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
    miss = [f for f in src_files if f not in set(dst_files)]
    dst_bytes = dir_size_bytes(dst)
    print(f"  → 校验：源 {len(src_files)} 个 / {human(src_bytes)}，"
          f"目标 {len(dst_files)} 个 / {human(dst_bytes)}")
    if miss:
        print(f"  ❌ 目标目录缺 {len(miss)} 个文件（例：{miss[:3]}）—— **源目录保持不动**，请手工检查。")
        return False
    if dst_bytes < src_bytes:
        print("  ❌ 目标目录字节数小于源目录 —— **源目录保持不动**，请手工检查。")
        return False

    print("  ✅ 复制并校验通过 → 删除源目录（只删已校验过的这份）")
    shutil.rmtree(src, ignore_errors=True)
    if src.exists():
        print("  ⚠️ 源目录未能完全删除（可能被占用），数据是安全的，你手工删掉即可。")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(
        description="设置NORCY H3 数字人的客户数据存放目录（别让它撑爆 C 盘）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--dir", default="", help="新的存放目录（会作为 clients 的父目录使用）")
    ap.add_argument("--move", action="store_true", help="把现有客户数据搬过去（复制+校验+删源）")
    ap.add_argument("--local", action="store_true", help="配置写进技能目录（便携部署用）")
    ap.add_argument("--reset", action="store_true", help="清除配置，恢复内置默认")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--note", default="", help="备注（例如客户名/机器名）")
    a = ap.parse_args()

    if a.reset:
        removed = []
        for p in (STORAGE_CFG_LOCAL, STORAGE_CFG_HOME):
            if p.exists():
                p.unlink()
                removed.append(str(p))
        print("已清除配置：" + ("、".join(removed) if removed else "（本来就没有）"))
        print(f"→ 现在回到内置默认：{SKILL_DIR / 'clients'}")
        print("  注意：数据没有动。如果你之前搬走过，手工搬回来或重新 --dir 指过去即可。")
        show()
        return 0

    if not a.dir:
        show(a.json)
        return 0

    old = clients_dir()
    new_root = Path(a.dir).expanduser()
    if new_root.name.lower() in ("clients",) and (new_root / ".norcy-h3-data").exists():
        new_clients = new_root            # 用户直接指到了 clients 本身
    else:
        new_clients = new_root / "clients"

    print("═══ 设置客户数据存放目录 ═══")
    print(f"  原位置 : {old}")
    print(f"  新位置 : {new_clients}")
    new_clients.mkdir(parents=True, exist_ok=True)
    (new_clients / MARK).write_text(
        f"这个目录由「NORCY H3 数字人口播版」使用。\n标记文件，请勿删除。\n建立于 {now_str()}\n",
        encoding="utf-8")

    fg = free_gb(new_clients)
    print(f"  目标盘剩余 : {fg} GB" + ("   ⚠️ 仍是系统盘，建议换到 D/E 盘" if is_on_system_drive(new_clients) else ""))

    moving = a.move and old.exists() and Path(old).resolve() != new_clients.resolve()
    if moving:
        print()
        print("  ⚠️ 即将搬迁现有数据（先复制、校验、再删源；源数据在校验通过前不会被删）")
        ok = do_move(Path(old), new_clients)
        if not ok:
            print("\n❌ 搬迁未通过校验 → **配置未写入**，当前设置保持不变。")
            return 2
    elif a.move:
        print("  ℹ️  原位置不存在或与新位置相同，跳过搬迁。")

    cfg = save_storage_cfg(new_clients, note=a.note, local=a.local)
    print()
    print(f"  ✅ 已写入配置：{cfg}")
    print("  ✅ 完成。所有客户数据（含以后新建的期）都会放在新位置。")
    print()
    show()
    print()
    print("  📌 如果看板正在运行，请重启它（配置在进程启动时读一次）：")
    print("     停止看板.bat  →  启动看板.bat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
