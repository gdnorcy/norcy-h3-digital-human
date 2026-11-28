#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_studio_http.py — 常驻后台 HTTP 层回归测试（H3 通用版）

**只测读接口 + 不花钱的写接口，绝不碰 `/api/submit`**（那条会真的提交任务、真的扣费）。

自包含：自己在技能 `clients/_tHTTP测试/` 下造一份测试客户（分镜从 `examples/episode.sample.json` 拷），
跑完自动删干净。不依赖任何真实客户数据。

覆盖：
  ① 服务能起来                         ② /api/health 的 pid / counts / heartbeat
  ③ /api/state 的镜头 / 心跳 / 音频模式 / 客户档案   ④ /api/history
  ⑤ 看板 HTML 关键区块齐全              ⑥ 访问不存在的期不崩
  ⑦ 音频用途切换（落盘 + 切回）          ⑧ 档位切换（落盘 + 切回）
  ⑨ 非法档位 / 非法音频模式 / 空合并顺序 / 缺 shotId → 400
  ⑩ /media 路径穿越 → 404
  ⑪ 落盘文件（state / board / queue / index）与离线快照

用法：python tests/test_studio_http.py
"""

import json
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request as U
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
PORT = 8793                                  # ⚠️ 每个测试脚本用不同端口，避免串到别的后台实例
BASE = "http://127.0.0.1:%d" % PORT
# 🔴 2026-09-18：客户目录名每次唯一（时间戳）。
#    好处：不在**同名**目录上「删了再建」，残留实例 / 残留目录一眼能认出来。
#    ⚠️ 但它**不是**那个偶发 PermissionError 的解 —— 实测改成唯一名之后仍然 4/6；
#    真正的解法是下面的 `_env.rerun_if_shimmed()`
#    （完整踩坑记录见 `tests/_env.py`）。
CLIENT = "_tHTTP测试_%d" % (time.time_ns() % 10**12)
EP = "第01期-测试"
EPQ = urllib.parse.quote(EP)

# 给第 1 镜的「agent 手写提示词」—— 存档原文**故意带引号**（引号是这个项目的头号事故源，
# 唯一的烧入字幕事故就是这么来的）。看板「✍ 提示词就绪」点一下复制走的就是它，
# 所以复制出口必须**已经剥好引号**：RAW = 存档原文，OK = 应当被复制走的那份。
EXPORT_PROMPT_RAW = 'integrated_multimodal_description: (test) the host says "hello" to the camera.'
EXPORT_PROMPT_OK = "integrated_multimodal_description: (test) the host says hello to the camera."

sys.path.insert(0, str(SKILL / "tools"))
import h3_common  # noqa: E402

# 🔴 2026-09-18：干净环境自愈 —— **必须在任何文件读写之前执行**。
#    测试进程自己也会被宿主 shim 脏着（删除变「移入回收站」），会让后面的
#    `/api/state` 偶发写盘失败 → 一批看着像「状态坏了」的假失败。
#    没有 shim 时 `rerun_if_shimmed()` 直接返回，不会重复重跑。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env                                    # noqa: E402

_env.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
_env.rerun_if_shimmed()

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


def get(path, timeout=10):
    try:
        with U.urlopen(BASE + path, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(path, body, timeout=15):
    req = U.Request(BASE + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    method="POST", headers={"Content-Type": "application/json"})
    try:
        with U.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def setup_client():
    root = h3_common.client_dir(CLIENT)
    if root.exists():
        shutil.rmtree(root)
    h3_common.save_json(root / "account.json",
                        {"client": CLIENT, "member": True, "memberLevel": "plus",
                         "maxConcurrent": 3, "expireDate": "2030-01-01",
                         "askedAt": h3_common.now_str(), "lastConcurrencyFail": None, "note": ""})
    e = json.loads((SKILL / "examples" / "episode.sample.json").read_text(encoding="utf-8"))
    e["client"] = CLIENT
    e["episode"] = e["episodeId"] = EP
    # 🔴 给第 1 镜补一份 agent 手写提示词 → 验证 /api/state 会把 promptText 透出来
    #    （看板「✍ 提示词就绪」点一下复制，靠的就是它）。
    #    第 2 镜**故意不写** → 后端必须给空串，绝不能回退成模板 prompt。
    e["shots"][0]["promptEn"] = EXPORT_PROMPT_RAW
    h3_common.save_json(h3_common.episode_dir(CLIENT, EP) / "episode.json", e)
    return root, e


root, samp = setup_client()
print("测试客户：clients/%s/  （分镜 %d 镜，来自 examples/episode.sample.json）"
      % (CLIENT, len(samp.get("shots") or [])))
EPDIR = h3_common.episode_dir(CLIENT, EP)

def _port_busy(port):
    """端口上有没有人在听。

    ⚠️ 用裸 socket 探，别走 urllib —— 本机 shell 注入了 HTTP_PROXY=127.0.0.1:10542，
       连 127.0.0.1 的请求也会被送去代理，那时看到的 502/超时都不是真相。
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


# 🔴 2026-09-18 实测踩过的坑（表现为「/api/state 0 镜，其他接口全 ok」的假失败）：
#    上一次跑完 /api/stop 之后，旧实例还没完全退出；下一次跑立刻在**同一个端口**
#    起新实例 → 新实例绑不上端口（静默失败），而 get("/api/health") 打到的却是
#    **旧实例**。旧实例的 client 目录已被上一轮清理，于是 state 里 0 镜、还没有 heartbeat。
#    看着像 state 坏了，其实是「测试打到了别人身上」。
#    两道防线：① 起服务前等端口真空出来；② 起来后拿 pid 对身份。
for _ in range(30):
    if not _port_busy(PORT):
        break
    time.sleep(0.5)
else:
    print("  [warn] 端口 %d 一直有人占着，本次结果可能串到别的实例" % PORT)

p = subprocess.Popen([PY, str(SKILL / "tools" / "h3_studio.py"),
                      "--client", CLIENT, "--port", str(PORT)],
                      cwd=str(SKILL), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      text=True, encoding="utf-8", errors="replace",
                      env=_env.child_env())    # 🔴 服务也必须跑在无 shim 的干净环境里
try:
    up = False
    for _ in range(40):
        try:
            st, _b = get("/api/health", timeout=2)
            if st == 200:
                # 只有当应答者就是本次起的进程，才算真起来了
                try:
                    if int(json.loads(_b).get("pid") or 0) == p.pid:
                        up = True
                        break
                except Exception:                               # noqa: BLE001
                    pass
        except Exception:                                       # noqa: BLE001
            pass
        time.sleep(0.5)
    chk("服务启动 :%d" % PORT, up)
    if not up:
        print(p.stdout.read()[:3000] if p.stdout else "(无输出)")
        raise SystemExit(1)

    print("\n--- 读接口 ---")
    st, body = get("/api/health")
    j = json.loads(body)
    chk("/api/health", st == 200 and j.get("ok"), "pid=%s counts=%s" % (j.get("pid"), j.get("counts")))
    chk("  heartbeat 有值", bool(j.get("heartbeat")), j.get("heartbeat"))
    # 身份校验：状态类断言全依赖「应答者就是本次实例」，串了就必须在这里报出来，
    # 而不是让它伪装成「state 里没镜头」。这一条在 2026-09-18 那次假失败里能一眼定位根因。
    chk("  应答者就是本次起的进程（防串到残留实例）",
        int(j.get("pid") or 0) == p.pid,
        "health.pid=%s / 本次 pid=%s" % (j.get("pid"), p.pid))

    st, body = get("/api/state?ep=" + EPQ)
    j = json.loads(body)
    shots = (j.get("state") or {}).get("shots") or []
    chk("/api/state", st == 200 and j.get("ok"), "%d 镜" % len(shots))
    chk("  state 含镜头", len(shots) >= 1, shots[0]["label"] if shots else "")
    chk("  state 含心跳", bool((j.get("state") or {}).get("heartbeat")))
    chk("  state 含音频模式", (j.get("state") or {}).get("audioMode"), 
        (j.get("state") or {}).get("audioMode"))
    chk("  account 有 maxConcurrent", (j.get("account") or {}).get("maxConcurrent") == 3)
    # 看板「✍ 提示词就绪」点一下 = 复制这一镜的提示词 → 正文必须从 /api/state 透出来
    _pt = [x.get("promptText") for x in shots]
    chk("  就绪的镜透出 promptText（看板一键复制要用）",
        bool(_pt) and _pt[0] == EXPORT_PROMPT_OK, repr(_pt[:1])[:110])
    chk("  透出前**已剥引号**（复制出去不会再出烧入字幕）",
        bool(_pt) and bool(_pt[0]) and '"' not in _pt[0] and "hello" in _pt[0],
        repr(_pt[:1])[:110])
    chk("  未写的镜 promptText 是空串（**不许**回退成模板货）",
        len(_pt) > 1 and _pt[1] == "", repr(_pt[1:2])[:90])
    chk("  config 含 workflowId", bool((j.get("config") or {}).get("workflowId")),
        (j.get("config") or {}).get("workflowId"))

    st, body = get("/api/history")
    j = json.loads(body)
    chk("/api/history | 1 期", st == 200 and len(j.get("history") or []) == 1)

    st, html = get("/")
    chk("/ 看板 HTML", st == 200 and len(html) > 5000, "%d 字节" % len(html))
    for kw in ("数字人成片台", "phase", "renderPhase", "segInst", "btnMerge",
               "历史记录", "再跑一版", "confirmCuts", "继续生成剩余"):
        chk("  HTML 含 %s" % kw, kw in html)
    # 2026-09-18 去重：单镜重跑只剩一个入口。这里查的是**真的按钮**（带 </button> 收尾、
    # 以及 onclick 绑定），不能直接查整串文字 —— board_ui.py 的史实注释里会引用旧按钮原文。
    chk("  HTML 不含第二个按钮 / 旧的 genOne 绑定（冗余已收掉）",
        'onclick="genOne(' not in html
        and "＋ 单独生成一版</button>" not in html
        and "重新生成这条</button>" not in html)
    # 本版音频恒为「克隆音轨切片 1:1 复用」→ 不该再出现音频用途切换开关
    chk("  HTML 不含已废弃的 segMode（音频用途开关）", "segMode" not in html)
    chk("  HTML 含四阶段步骤（生成语音/确认切割/首段验证/批量生成）",
        all(k in html for k in ("生成语音", "确认切割", "首段验证", "批量生成")))

    st, _b = get("/api/state?ep=" + urllib.parse.quote("不存在的期"))
    chk("不存在的期不崩", st == 200, "HTTP %d" % st)

    print("\n--- 写接口（不花钱的） ---")
    # 本版没有音频用途开关：full_track 是幂等的，voice_clone 必须被明确拒绝
    st, body = post("/api/mode", {"ep": EP, "audioMode": "full_track"})
    chk("/api/mode → full_track", st == 200 and json.loads(body).get("ok"), body[:60])
    st, body = post("/api/mode", {"ep": EP, "audioMode": "voice_clone"})
    chk("/api/mode 拒绝参考音色（本版恒 1:1 复用）", st == 400, body[:70])
    st, body = post("/api/mode", {"ep": EP, "audioMode": "sing"})
    chk("非法音频模式被拒", st == 400, body[:70])

    st, body = post("/api/instance", {"ep": EP, "instanceType": "ultra"})
    chk("/api/instance → ultra", st == 200 and json.loads(body).get("ok"), body[:60])
    chk("  已落盘", json.loads((EPDIR / "episode.json").read_text(encoding="utf-8"))["instanceType"]
        == "ultra")
    st, _b = post("/api/instance", {"ep": EP, "instanceType": "plus"})
    chk("/api/instance 切回 plus", st == 200)

    st, body = post("/api/instance", {"ep": EP, "instanceType": "turbo"})
    chk("非法档位被拒", st == 400, body[:70])
    st, _b = post("/api/merge", {"ep": EP, "order": []})
    chk("空顺序合并被拒", st == 400)
    st, _b = post("/api/rerun", {"ep": EP})
    chk("缺 shotId 被拒", st == 400)
    st, body = get("/media?ep=%s&f=%s" % (EPQ, urllib.parse.quote("../episode.json")))
    chk("路径穿越被拒", st == 404, body[:60])

    print("\n--- 落盘检查 ---")
    for f in ("state.json", "board.html", "queue.json", "episode.json"):
        chk("  " + f, (EPDIR / f).exists())
    idx = json.loads((root / "index.json").read_text(encoding="utf-8"))
    chk("  index.json 有该期", any(x.get("episode") == EP for x in idx.get("episodes", [])),
        "%d 期" % len(idx.get("episodes", [])))
    snap = (EPDIR / "board.html").read_text(encoding="utf-8", errors="replace")
    chk("  离线快照含提示", "后台" in snap or "重启" in snap or "快照" in snap, "%d 字节" % len(snap))

    # ---------- 安全整改（2026-11-07）----------
    # 三件必须端到端证明的事：
    #   ① 就算有人按旧文档把 key 写进 account.json，/api/state 也不许回吐；
    #   ② 写接口不许顺手把 key 落盘；
    #   ③ 看板只认本机来源（挡 DNS rebinding 与 CSRF）。
    print("\n--- 安全整改：密钥不回吐 · 只认本机来源 ---")
    # ⚠️ 故意**不写成十六进制字面量**：这是假 Key，但打包自检（package.scan_key_leaks）
    #    只会看"像不像真 Key"，分不出真假 → 直接写字面量会让整个包被判拒发。
    #    2026-11-13 又踩一次：`"0123456789abcdef" * 2` 只躲开了"32 位"这一种形状，
    #    16 位的十六进制串照样被判中。现改成一眼能看出是假货的纯英文，
    #    语义不变（它只是塞进 account.json 再断言不被回吐）。
    FAKE_KEY = "fake-secret-notreal"
    acc_p = h3_common.client_dir(CLIENT) / "account.json"

    def raw_req(path, headers=None, method="GET", body=None):
        req = U.Request(BASE + path,
                        data=(json.dumps(body, ensure_ascii=False).encode("utf-8")
                              if body is not None else None),
                        method=method, headers=headers or {})
        try:
            with U.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    acc = json.loads(acc_p.read_text(encoding="utf-8"))
    acc["apiKey"] = FAKE_KEY                       # 模拟「按旧文档把 key 写进 account.json」
    h3_common.save_json(acc_p, acc)
    st, body = get("/api/state")
    chk("/api/state 仍正常", st == 200, st)
    chk("★ account.json 里的 apiKey 不会经 /api/state 回吐", FAKE_KEY not in body, "命中密钥")
    _acc = (json.loads(body) or {}).get("account") or {}
    _allow = {"client", "member", "memberLevel", "maxConcurrent", "expireDate",
              "askedAt", "lastConcurrencyFail", "note"}
    chk("★ account 只回白名单字段（多一个都不给）", set(_acc) <= _allow, sorted(_acc))

    acc.pop("apiKey", None)
    h3_common.save_json(acc_p, acc)
    st, _b = post("/api/account", {"apiKey": FAKE_KEY, "note": "安全整改"})
    chk("/api/account 正常返回", st == 200, st)
    chk("★ /api/account 不接受 apiKey 字段（不落盘）",
        "apiKey" not in (json.loads(acc_p.read_text(encoding="utf-8")) or {}),
        json.loads(acc_p.read_text(encoding="utf-8")).keys())

    st, _b = raw_req("/api/state", {"Host": "evil.example.com"})
    chk("★ 外部域名 Host → 403（挡 DNS rebinding）", st == 403, st)
    st, _b = raw_req("/api/account",
                     {"Origin": "http://evil.example.com", "Content-Type": "application/json"},
                     method="POST", body={"note": "csrf"})
    chk("★ 跨站 Origin 的 POST → 403（挡 CSRF）", st == 403, st)
    st, _b = raw_req("/api/state", {"Host": "127.0.0.1:%d" % PORT})
    chk("本机 Host 照常放行", st == 200, st)

    st, _b = post("/api/stop", {})
    chk("/api/stop", st == 200)
finally:
    try:
        p.wait(timeout=15)
    except Exception:                                           # noqa: BLE001
        p.kill()
    if root.exists():
        shutil.rmtree(root)
    print("已清理测试客户目录")

print("\n" + "=" * 66)
print("RESULT: " + ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
