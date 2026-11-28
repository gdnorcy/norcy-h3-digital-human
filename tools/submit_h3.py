#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
submit_h3.py — 通用 RH 提交器（消费 taskspec.json）· 双阶段

职责边界：
  · agent 负责 taskspec.json 里的「英文 H3 prompt」和「节点绑定」（需要理解力）
  · 本脚本只负责 API 管道（需要稳定性和重试）—— upload → create → poll → outputs → download

两个阶段（taskspec 里的 `phase` 字段，默认 h3）：

  phase="tts"（IndexTTS2 带情绪参考 · 语音克隆流 2100559046238621698）
    node 13.audio        音色样本
    node 14.value        口播文案
    node 41.audio        情感参考音频（可选；不给就沿用工作流里预留的那条）
    node 12.emo_alpha    情绪参考权重（0=不参考 / 1=参考）

  phase="h3"（H3 数字人通用版流 2102004118796718081 · 单图槽）
    node 34.audio        本段口播音轨（1:1 复用）
    node 36.image        形象照
    注入 node 61.aspect_ratio（枚举全值）/ node 85.duration / node 95.value(prompt)

用法:
    # 1) 先干跑，检查绑定和 prompt 不真提交
    python submit_h3.py taskspec.json --dry-run

    # 2) 正式提交（前台轮询，最长 180 分钟，日志落盘）
    python submit_h3.py taskspec.json

    # 3) 只提交不轮询（交给常驻进程兜底）
    python submit_h3.py taskspec.json --no-poll

    # 4) 接管已提交的任务（key 被重置 / 进程被回收后用）
    python submit_h3.py --resume <taskId> --api-key <key> --out-dir <dir>

⚠️ 铁律：不要用 /task/openapi/create 做任何形式的"探测"——打到这个接口任务就真跑了。
   需要验证工作流/节点结构就用 tools/probe_workflow.py（只读），
   或本脚本的 --dry-run（dry-run 下不会触碰任何写接口）。
"""
import argparse
import hashlib
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://www.runninghub.cn/task/openapi"
POLL_INTERVAL = 30      # 秒
UPLOAD_TIMEOUT = 120
API_TIMEOUT = 60

# 默认注入节点（2026-09-17 线上只读探针 + api.json 双实锤，禁止凭猜改）
#   h3  : node 61 = ResolutionSelector   → aspect_ratio（只有它认画幅，且只认枚举全值）
#         node 85 = TrimAudioDuration    → fieldName "duration"，单位秒，**必须 = 音频真实时长**
#         node 95 = PrimitiveStringMultiline → fieldName "value"，即 prompt
#   tts : node 13/41 = LoadAudio、node 14 = 文案、node 12.emo_alpha = 情绪权重
#   instanceType 无节点输入，只走 create 的顶层 instanceType 参数
NODE11_DEFAULTS = ("aspect_ratio",)          # 旧名保留：画幅字段名一致

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_common import (H3_NODES, TTS_NODES, H3_WORKFLOW_ID, TTS_WORKFLOW_ID,   # noqa: E402
                       ASPECT_ENUM, DEFAULT_ASPECT, resolve_aspect,
                       TTS_ENGINE_META, TTS_ENGINE_DEFAULT)

# 按阶段解析节点号（旧版写死 11/17/65，本版改为从 h3_common 的实锤表取）
def _nodes_for(phase: str, engine: str = None) -> dict:
    """按阶段（+ 语音引擎）取节点映射。

    🔴 2026-10-29：TTS 阶段现在有**两个引擎**，节点 id 完全不同
       （IndexTTS2: 13/14/41/12 · VoxCPM2: 58/64/61/60）。
       引擎从 `spec["engine"]` 传入；缺省按 IndexTTS2（向后兼容）。
    """
    if phase == "tts":
        meta = TTS_ENGINE_META.get(str(engine or "").strip().lower()) or TTS_ENGINE_META[TTS_ENGINE_DEFAULT]
        nd = meta["nodes"]
        return {
            "aspect":   None,                                    # TTS 阶段无画幅
            "duration": None,
            "prompt":   nd["text"],
            "prompt_field": nd["text"][1],
            "texts":    nd["text"],
            # VoxCPM2 没有 emo_alpha 这两路 → 显式给 None，
            # build_node_info 的注入分支就自然跳过（不要拿 IndexTTS2 的 12 号节点硬写）
            "alphas":   nd.get("alpha"),
            "alpha2":   nd.get("alpha2"),
            "engine":   meta,
        }
    return {
        "aspect":   H3_NODES["aspect"],
        "duration": H3_NODES["duration"],
        "prompt":   H3_NODES["prompt"],                          # node 95
        "prompt_field": "value",
        "texts":    None,
        "alphas":   None,
        "alpha2":   None,
        "engine":   None,
        "seed":     H3_NODES.get("seed"),                        # node 102 生成种子（钉死用）
    }

PHASE = "h3"
_D = _nodes_for(PHASE)
DURATION_NODE, DURATION_FIELD = (_D["duration"] or ("", ""))
PROMPT_NODE, PROMPT_FIELD = _D["prompt"]
ASPECT_NODE, ASPECT_FIELD = (_D["aspect"] or ("", ""))


# ==================== 网络层（urllib，零依赖） ====================

def _post_json(path: str, payload: dict, timeout: int = API_TIMEOUT) -> dict:
    req = urllib.request.Request(
        f"{BASE}/{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


V2_BASE = "https://www.runninghub.cn/openapi/v2"


def fail_reason(api_key: str, task_id: str, timeout: int = API_TIMEOUT) -> dict:
    """取平台侧的**真实失败原因**（只读、零成本、可反复调用）。

    🔴 为什么需要它（2026-09-20 实锤）：
      · `/task/openapi/status` 只回 `{"data": "FAILED"}`、`errorMessages: null` —— **不给原因**；
      · 只有 **v2 接口**给详情：

            {"errorCode": "805", "errorMessage": "工作流运行失败",
             "failedReason": {"exception_type": "torch.OutOfMemoryError",
                              "node_name": "SelfLiftAvatarH3Sampler",
                              "traceback": "[...]"}}

      以前我们把这个丢掉了，只往 `task["error"]` 写一句"平台侧失败" →
      同一个 shot 被**盲重试 3 次**（白花 3 次钱、还查不出原因）。
      现在 `poll_one()` 会把这里的结果落盘并写进 `studio.log`。
    """
    out: dict = {}
    # ① v2 接口给的最全 —— apiKey 必须放 **Header**（放 body 不生效，实测）
    try:
        req = urllib.request.Request(
            f"{V2_BASE}/query",
            data=json.dumps({"taskId": task_id}).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict):
            out.update({k: v for k, v in (data.get("failedReason") or {}).items()})
            for k in ("errorCode", "errorMessage", "status"):
                if data.get(k) is not None:
                    out.setdefault(k, data[k])
    except Exception as ex:                                     # noqa: BLE001
        out["queryError"] = f"v2 query 失败：{str(ex)[:140]}"

    # ② 落回老接口：它其实也带 failedReason（code=805 时），双保险
    if not out.get("exception_type"):
        try:
            r = _post_json("outputs", {"apiKey": api_key, "taskId": task_id})
            d = (r or {}).get("data") or {}
            for k, v in (d.get("failedReason") or {}).items():
                out.setdefault(k, v)
            out.setdefault("errorCode", str((r or {}).get("code") or ""))
            out.setdefault("errorMessage", (r or {}).get("msg") or "")
        except Exception as ex:                                 # noqa: BLE001
            out.setdefault("queryError", f"outputs 查询失败：{str(ex)[:140]}")

    # 只留有用的字段 —— traceback 整条灌进 queue.json 会让看板卡片爆掉
    tb = str(out.pop("traceback", "") or "")
    if tb:
        out["tracebackHead"] = tb[:300]
    return {k: v for k, v in out.items() if v not in (None, "", {})}


def upload_key_error_hint(http_code: int) -> str:
    """上传阶段 401/400 → 给出可操作的结论。

    ⚠ 实锤（2026-09-22）：上游服务 整个 OpenAPI 层**只有上传接口**会返回 HTTP 401，
    且**两种完全不同的根因报的是同一个 401**：
      ① Key 无效（只读探针返回 806）
      ② Key 有效但账号额度耗尽（只读探针返回 816）
    → 看到 401 就以为"Key 抄错了"是高频误判，必须先用只读探针分流。
    """
    if http_code == 400:
        return (
            "[400] 上传失败：请求里没有带上 API Key（apiKey is required）。\n"
            "  · 检查技能目录下的 .apikey 文件是否为空，或配置里的占位符没被替换。"
        )
    return (
        "[401] 上传素材时 API Key 验证失败 —— 上游服务 拒绝了这个 Key。\n"
        "  ⚠ 下面两种原因在上传这一步报的错一模一样，别只看 401 就断定是 Key 抄错了：\n"
        "     ① Key 无效 / 抄漏字符 / 前后带空格   （只读探针返回 806）\n"
        "     ② Key 有效，但账号额度已耗尽          （只读探针返回 816）← 最容易误判成 ①\n"
        "  只读分流（不提交任务、不扣费）：\n"
        "     POST https://www.runninghub.cn/openapi/v2/query\n"
        '     请求头 Authorization: Bearer <你的key>   body {"taskId":"999999999999999999"}\n'
        "     806 = Key 无效 ／ 816 = 额度耗尽 ／ 1004 = Key 正常\n"
        "  不想手敲就用《RH_API_Key_自检.py》，一键跑完直接给结论。\n"
        "  另注：Key 必须放在**请求头**里，写进 JSON body 是无效的（会报 1602）。"
    )


def _ascii_upload_name(path, data: bytes = b"") -> str:
    """上传给平台的**文件名必须是纯 ASCII**（中文名会让整个期卡死在语音阶段）。

    🔴 2026-09-24 实锤（客户机升级报告 + 本机复核，P0）：
    multipart 那行 `Content-Disposition: form-data; name="file"; filename="音色.mp3"`
    是**按字节写进请求头的**，而 HTTP 头字段只能 latin-1 —— 中文名会变乱码或被服务端拒，
    客户端侧表现为 `[Errno 22] Invalid argument`，**期直接卡死在 tts 阶段**。
    中文客户的素材名几乎必然带中文（`音色.mp3` / `形象照.png` / `客户念好的.wav`），
    所以这条是 100% 会踩的坑。

    做法：本来就是 ASCII 的原样放行；含非 ASCII 的 → `upload_<内容sha1前8位><扩展名>`。
    · 用**文件内容**算 hash（不是路径）→ 同一个文件重复上传得到同一个名字，平台侧可复用；
    · **保留扩展名** —— `mimetypes.guess_type()` 与平台侧的格式判断都看它。
    """
    p = Path(path)
    try:
        p.name.encode("ascii")
        return p.name
    except UnicodeEncodeError:
        pass
    seed = data if data else str(p.resolve()).encode("utf-8")
    ext = p.suffix.lower() or ".bin"
    return f"upload_{hashlib.sha1(seed).hexdigest()[:8]}{ext}"


def upload_image(api_key: str, file_path: str, max_retries: int = 3) -> str:
    """上传图片/音频 → 返回 fileUrl。带重试 + 线性退避。"""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"图片不存在: {file_path}")

    boundary = "----WB" + os.urandom(8).hex()
    file_data = p.read_bytes()
    # ★ 头里的文件名一律 ASCII 化（见 _ascii_upload_name 的实锤说明）。
    #   mime 仍按**原文件名**猜 —— ASCII 名保留了同样的扩展名，两者等价。
    filename = _ascii_upload_name(p, file_data)
    if filename != p.name:
        log(f"    ℹ 素材名含非 ASCII → 上传用 {filename}（原名 {p.name}）")
    mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"

    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="apiKey"\r\n\r\n{api_key}\r\n'.encode(),
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
        f"Content-Type: {mime}\r\n\r\n".encode(),
        file_data,
        f"\r\n--{boundary}--\r\n".encode(),
    ])

    last_err = None
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(
                f"{BASE}/upload",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            with urllib.request.urlopen(req, timeout=UPLOAD_TIMEOUT) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            if str(result.get("code")) == "0":
                data = result.get("data") or {}
                # RH 不同版本返回字段名不同：fileUrl / url / fileName（fileName 即 RH 资产路径）
                url = data.get("fileUrl") or data.get("url") or data.get("fileName")
                if not url:
                    raise RuntimeError(f"upload 返回无 fileName/fileUrl: {result}")
                return url
            raise RuntimeError(f"upload 业务失败 code={result.get('code')} msg={result.get('msg')}")
        except urllib.error.HTTPError as e:
            # 401 / 400 属永久性错误：重试毫无意义（原本白等 15s+30s），
            # 且裸抛 "HTTP Error 401" 看不出根因 —— 立即失败并给出可操作结论。
            if e.code in (401, 400):
                raise RuntimeError(upload_key_error_hint(e.code)) from None
            last_err = e
            if attempt < max_retries - 1:
                wait = 15 * (attempt + 1)
                log(f"    ↻ 上传重试 {attempt + 1}/{max_retries}: HTTP {e.code}；退避 {wait}s")
                time.sleep(wait)
        except Exception as e:                                   # noqa: BLE001
            last_err = e
            if attempt < max_retries - 1:
                wait = 15 * (attempt + 1)
                log(f"    ↻ 上传重试 {attempt + 1}/{max_retries}: {e}；退避 {wait}s")
                time.sleep(wait)
    raise RuntimeError(f"upload 失败 {max_retries} 次: {last_err}")


def create_task(api_key: str, workflow_id: str, node_info_list: list, instance_type: str) -> str:
    result = _post_json("create", {
        "apiKey": api_key,
        "workflowId": workflow_id,
        "nodeInfoList": node_info_list,
        "instanceType": instance_type,
    })
    if str(result.get("code")) != "0":
        raise RuntimeError(f"create 失败 code={result.get('code')} msg={result.get('msg')} data={result.get('data')}")
    data = result.get("data") or {}
    task_id = data.get("taskId") or (data if isinstance(data, (str, int)) else None)
    if not task_id:
        raise RuntimeError(f"create 返回无 taskId: {result}")
    return str(task_id)


def create_task_raw(api_key: str, workflow_id: str, node_info_list: list,
                    instance_type: str) -> dict:
    """返回 RH 原始响应（**不抛异常**）—— 常驻进程要靠 code 判断处置方式：

      814 队列满 / 并发受限 → 自动降级串行（会员可能到期）
      414 欠费 / 额度不足   → 暂停整条队列，不重试
      810 workflowId 无效   → 配置错误，立即停止
      803 / 805 参数节点错  → 配置错误，立即停止
      -1 网络异常           → 保持排队，下一轮重试
    """
    try:
        return _post_json("create", {
            "apiKey": api_key,
            "workflowId": workflow_id,
            "nodeInfoList": node_info_list,
            "instanceType": instance_type,
        })
    except Exception as e:                                   # noqa: BLE001
        return {"code": "-1", "msg": f"网络异常: {e}"}


def get_status(api_key: str, task_id: str) -> str:
    result = _post_json("status", {"apiKey": api_key, "taskId": task_id}, timeout=30)
    if str(result.get("code")) != "0":
        raise RuntimeError(f"status 失败 code={result.get('code')} msg={result.get('msg')}")
    return result.get("data")


def get_outputs(api_key: str, task_id: str) -> list:
    result = _post_json("outputs", {"apiKey": api_key, "taskId": task_id})
    if str(result.get("code")) != "0":
        raise RuntimeError(f"outputs 失败 code={result.get('code')} msg={result.get('msg')}")
    return result.get("data") or []


def download(url: str, dest: Path, max_retries: int = 3) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                dest.write_bytes(resp.read())
            return dest
        except Exception as e:                                   # noqa: BLE001
            if attempt < max_retries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError(f"下载失败: {url} → {e}")


# ==================== 工具 ====================

_LOG_PATH = None


def log(msg: str = ""):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    if _LOG_PATH:
        try:
            with open(_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:                                        # noqa: BLE001
            pass


def looks_like_local_path(v) -> bool:
    """判断 fieldValue 是不是本地路径（需要 upload）"""
    if not isinstance(v, str):
        return False
    if v.startswith(("http://", "https://", "data:")):
        return False
    # Windows 盘符 / Unix 根 / 相对路径且带图片后缀
    if len(v) > 1 and v[1] == ":":
        return True
    if v.startswith(("/", "./", "../", "~")):
        return True
    return Path(v).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp",
                                       ".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg")


def is_image_node(n: dict) -> bool:
    return str(n.get("fieldName", "")).lower() in ("image", "ref_image", "ref_image_0",
                                                   "ref_image_1", "ref_image_2", "ref_image_3",
                                                   "ref_image_4", "ref_image_5")


def is_audio_node(n: dict) -> bool:
    """V2 音色克隆：识别 ref_audio_* 节点（节点 115/116），需要上传音频文件。
    fieldName 可能是 'audio' / 'ref_audio' / 'ref_audio_0' / 'ref_audio_1'。"""
    return str(n.get("fieldName", "")).lower() in ("audio", "ref_audio",
                                                    "ref_audio_0", "ref_audio_1")


def find_prompt(spec: dict, phase: str = None):
    """prompt 可写在顶层 `prompt`，也可写在 nodes[] 里 fieldName=value 的项。
    返回 (nodeId, text)；都没有 → (None, "")

    ⚠️ 已知陷阱（2026-09-05 打包复查时发现，于旧工作流）：prompt 若是**别的节点的连线**，
    写它不生效 —— 必须写被连线那个节点的 value。本技能两条流的 prompt 源节点都已实锤：
      · h3  → node 95（PrimitiveStringMultiline.value）
      · tts → node 14（口播文案，同样是 PrimitiveStringMultiline.value）
    """
    D = _nodes_for(phase or spec.get("phase") or "h3")
    pnode, pfield = D["prompt"]
    if spec.get("prompt"):
        return (pnode, spec["prompt"])
    for n in spec.get("nodes", []):
        fn = str(n.get("fieldName", "")).lower()
        if fn in ("prompt", pfield):
            nid = str(n.get("nodeId", pnode))
            return (nid, n.get("fieldValue", ""))
    return (None, "")


def truncate(v, n=64):
    v = str(v)
    if v.startswith("http"):
        return v[:n] + "…"
    if len(v) > n or "\n" in v:
        return v[:n].replace("\n", "⏎") + f"…（{len(v)} 字符）"
    return v


# ==================== 主流程 ====================

def build_node_info(spec: dict, upload_cache: dict, api_key: str, dry: bool = False) -> list:
    """把 nodes[] 里的本地路径换成 RH fileUrl，并按阶段注入受控参数。

    phase=h3 : 注入 node61.aspect_ratio（枚举全值）/ node85.duration / node95.value(prompt)
    phase=tts: 只做上传（音色 13 / 情感参考 41）；可选注入 node12.emo_alpha

    dry=True 时只标注待上传项，不产生任何网络 IO。
    """
    phase = str(spec.get("phase") or "h3").lower()
    # 🔴 2026-10-29：TTS 阶段要按引擎取节点表（IndexTTS2 13/14/41/12 · VoxCPM2 58/64/61/60）
    D = _nodes_for(phase, spec.get("engine"))
    nodes = [dict(n) for n in spec.get("nodes", [])]

    # 1) 上传本地图片（按绝对路径去重）
    for n in nodes:
        val = n.get("fieldValue")
        if is_image_node(n) and looks_like_local_path(val):
            p = Path(val)
            if dry:
                n["fieldValue"] = f"<待上传: {p.name}{'' if p.exists() else '  ⚠ 文件不存在'}>"
                continue
            key = str(p.resolve())
            if key not in upload_cache:
                log(f"  ↑ 上传 {p.name}  → node {n.get('nodeId')} …")
                upload_cache[key] = upload_image(api_key, val)
                log(f"    ✓ {upload_cache[key][:72]}…")
            else:
                log(f"  ↻ {p.name}  → node {n.get('nodeId')} (复用已上传)")
            n["fieldValue"] = upload_cache[key]

    # 2) 上传本地音频（音色样本 / 本段口播音轨 / 情感参考，统一走 upload 接口）
    for n in nodes:
        val = n.get("fieldValue")
        if is_audio_node(n) and looks_like_local_path(val):
            p = Path(val)
            if dry:
                n["fieldValue"] = f"<待上传音频: {p.name}{'' if p.exists() else '  ⚠ 文件不存在'}>"
                continue
            key = str(p.resolve())
            if key not in upload_cache:
                log(f"  ↑ 上传音频 {p.name}  → node {n.get('nodeId')} …")
                upload_cache[key] = upload_image(api_key, val)  # RH upload 接口统一处理图+音
                log(f"    ✓ {upload_cache[key][:72]}…")
            else:
                log(f"  ↻ {p.name}  → node {n.get('nodeId')} (复用已上传)")
            n["fieldValue"] = upload_cache[key]

    existing = {(str(n.get("nodeId")), n.get("fieldName")) for n in nodes}
    inject = []

    # 3) h3 阶段：画幅 + 时长
    if phase == "h3":
        if spec.get("aspectRatio") and (D["aspect"][0], D["aspect"][1]) not in existing:
            # ★ 必须归一化：ResolutionSelector 只认 ASPECT_ENUM 里的全值（'16:9 (Widescreen)'），
            #   传 '16:9' 会在参数校验阶段 FAILED（2026-09-17 实锤）
            asp = resolve_aspect(spec["aspectRatio"])
            log(f"  ↳ 画幅归一化: {spec['aspectRatio']!r} → {asp!r}")
            inject.append({"nodeId": D["aspect"][0], "fieldName": D["aspect"][1], "fieldValue": asp})
        dur_node = str(spec.get("durationNodeId") or D["duration"][0])
        if spec.get("durationSec") and (dur_node, D["duration"][1]) not in existing:
            inject.append({"nodeId": dur_node, "fieldName": D["duration"][1],
                           "fieldValue": spec["durationSec"]})
        # ★ 2026-11-13：钉死生成种子 → 各段场景色温一致、省掉后期色彩校准。
        #   根因：提交链从不注入 seed，上游每次提交随机化 seed（同输入重跑色差已实锤），
        #   导致段间背景色温漂移。spec["seed"] 优先，缺省用 DEFAULT_H3_SEED（全期共用一值）。
        if ("seed" in D) and (D["seed"][0], D["seed"][1]) not in existing:
            seed_val = spec.get("seed")
            if seed_val is None:
                try:
                    from h3_common import DEFAULT_H3_SEED
                    seed_val = DEFAULT_H3_SEED
                except Exception:                                       # noqa: BLE001
                    seed_val = None
            if seed_val is not None:
                inject.append({"nodeId": D["seed"][0], "fieldName": D["seed"][1],
                               "fieldValue": int(seed_val)})
                log(f"  + 钉死生成种子 node{D['seed'][0]}.{D['seed'][1]} = {int(seed_val)}")

    # 4) tts 阶段：情绪参考权重（显式给了才注入，没给就沿用工作流里的 0）
    #    ★ 必须**两路都注入**：IndexTTS2Run 有 emo_alpha（一阶段）与 emo_alpha_s2（二阶段），
    #      只改一路会出现"前半句带情绪、后半句回到默认"的不一致。
    if phase == "tts" and spec.get("emoAlpha") is not None:
        for key in ("alphas", "alpha2"):
            pair = D.get(key)
            if not pair:
                continue
            nid, fld = pair
            if (nid, fld) in existing:
                continue
            inject.append({"nodeId": nid, "fieldName": fld,
                           "fieldValue": spec["emoAlpha"]})
            log(f"  + 情绪参考权重 node{nid}.{fld} = {spec['emoAlpha']}")

    if inject:
        if not dry:
            log(f"  + 注入受控参数：{', '.join(x['nodeId'] + '.' + x['fieldName'] for x in inject)}")
        nodes.extend(inject)

    # 5) 顶层 prompt → 注入被连线节点的 value（nodes[] 里已写了就不覆盖）
    pnode, pfield = D["prompt"]
    if spec.get("prompt") and not any(str(n.get("nodeId")) == pnode
                                      and str(n.get("fieldName")).lower() == pfield
                                      for n in nodes):
        if not dry:
            log(f"  + 注入 node {pnode} {pfield}（prompt，来自 taskspec 顶层 prompt 字段）")
        nodes.append({"nodeId": pnode, "fieldName": pfield, "fieldValue": spec["prompt"]})

    return nodes


def dry_run(spec: dict, node_info: list):
    phase = str(spec.get("phase") or "h3").lower()
    log("=" * 72)
    log(f"DRY RUN（phase={phase}）—— 不会调用 create，不会真提交")
    log("=" * 72)
    log(f"project     : {spec.get('project')}")
    wid = str(spec.get("workflowId"))
    if phase == "tts":
        # 🔴 2026-10-29：TTS 有两个引擎，登记值要按引擎取，否则 dry-run 会误报"与登记值不一致"
        meta = TTS_ENGINE_META.get(str(spec.get("engine") or "").strip().lower()) \
            or TTS_ENGINE_META[TTS_ENGINE_DEFAULT]
        want = meta["workflowId"]
        log(f"引擎        : {spec.get('engine') or TTS_ENGINE_DEFAULT}（{meta['label']}）")
    else:
        want = H3_WORKFLOW_ID
    log(f"workflowId  : {wid}" + ("" if wid == want else f"  ⚠ 与登记值 {want} 不一致，确认一下再跑"))
    log(f"instanceType: {spec.get('instanceType')}")
    if phase == "h3":
        log(f"aspectRatio : {spec.get('aspectRatio')} → 提交值 {resolve_aspect(spec.get('aspectRatio'))}")
        log(f"durationSec : {spec.get('durationSec')}  （必须 = 音频片段真实时长）")
    elif spec.get("emoAlpha") is not None:
        log(f"emoAlpha    : {spec.get('emoAlpha')}  （0=不参考情绪 / 1=参考）")
    else:
        log("emoAlpha    : —（本引擎没有情绪参考这一路）")
    log(f"outDir      : {spec.get('outDir')}")
    log("")
    log(f"nodeInfoList ({len(node_info)} 项):")
    for n in node_info:
        log(f"  [{str(n.get('nodeId')):>3}] {n.get('fieldName'):<14} = {truncate(n.get('fieldValue', ''))}")
    log("")

    prompt_node, prompt = find_prompt(spec)
    log(f"prompt: {len(prompt)} 字符 / 约 {len(prompt.split())} 词（node {prompt_node}）")
    if phase == "tts":
        log("  （tts 阶段没有 prompt，上面这行是口播文案，属正常）")
    elif not prompt:
        log("  ❌ 没找到 prompt！顶层 prompt 字段 或 nodes[] 里 fieldName=value 至少要有一个")
    else:
        for key in ("subject_definitions", "summary", "retention_analysis",
                    "detailed_description", "overall_soundscape", "non_diegetic_music"):
            log(f"  {'✓' if key in prompt else '✗'} {key}（6 段式）")
        # V28 官方范式已删 PRONUNCIATION 段（逐字发音锁改在每镜内联）和 NEGATIVE 段（节点无 negative_prompt 参数）—— 改为兼容判定
        has_pronunciation_inline = "Mandarin syllables" in prompt or "tone" in prompt.lower() or "pinyin" in prompt.lower()
        has_negative = "NEGATIVE PROMPT" in prompt
        if has_pronunciation_inline:
            log("  ✓ PRONUNCIATION（内联在 detailed_description 逐字锁）")
        else:
            log("  · 无独立 PRONUNCIATION 段（V28 官方范式已删；口播以 <d>[Chinese] 原文为准即可）")
        if has_negative:
            log("  ✓ NEGATIVE PROMPT（中文锁）")
        else:
            log("  ⚠ NEGATIVE PROMPT 未找到（V28 官方范式已删；正向陈述句 OK）")
    log("")
    log("确认无误后去掉 --dry-run 再跑一次。")


def poll_and_fetch(api_key: str, task_id: str, out_dir: Path, max_minutes: int,
                   exts: tuple = None):
    """轮询到 SUCCESS 后把产出下载到 out_dir。

    `exts` 给了就**只下载这些后缀**的产出。为什么要这个开关（2026-10-29）：
    VoxCPM2 那条流里除了 SaveAudio（node 59），还挂着一整支用不上的图像分支
    （node 68~93，最后 node 90 打一个 zip）。不过滤的话每次克隆都会顺带把
    无关的 zip / png 拖下来 —— 既慢又脏。默认 None = 全都下（老行为不变）。
    """
    deadline = time.time() + max_minutes * 60
    log(f"开始轮询（每 {POLL_INTERVAL}s，最长 {max_minutes} 分钟）…")
    last = None
    while time.time() < deadline:
        try:
            status = get_status(api_key, task_id)
        except Exception as e:                                   # noqa: BLE001
            log(f"  ! status 查询异常: {e}（继续等）")
            time.sleep(POLL_INTERVAL)
            continue

        if status != last:
            log(f"  status = {status}")
            last = status

        if status == "SUCCESS":
            log("")
            log("=" * 72)
            log("✅ SUCCESS —— 取回产出")
            outputs = get_outputs(api_key, task_id)
            if not outputs:
                log("⚠ outputs 为空")
                return []
            saved = []
            skipped = 0
            for i, o in enumerate(outputs, 1):
                url = o.get("fileUrl")
                if not url:
                    continue
                ext = Path(url.split("?")[0]).suffix or ".mp4"
                if exts and ext.lower() not in tuple(e.lower() for e in exts):
                    skipped += 1
                    continue
                name = f"{spec_project}_{task_id}_{i}{ext}"
                dest = out_dir / name
                log(f"  ↓ 下载 {name}  (耗时 {o.get('taskCostTime')}s / {o.get('consumeCoin')} 币)")
                download(url, dest)
                log(f"    ✓ {dest}")
                saved.append({"path": str(dest), "costTime": o.get("taskCostTime"),
                              "consumeCoin": o.get("consumeCoin"), "nodeId": o.get("nodeId")})
            (out_dir / f"outputs_{task_id}.json").write_text(
                json.dumps(outputs, ensure_ascii=False, indent=2), encoding="utf-8")
            if exts and skipped:
                log(f"  ℹ 按后缀过滤跳过 {skipped} 个非音频产出（只保留 {', '.join(exts)}）")
            return saved

        if status == "FAILED":
            log("❌ FAILED —— 任务失败（FAILED 基本不扣费）")
            log("   排查：workflowId 810 / 参数枚举 805 / 队列满 814 / 欠费 414")
            return []

        time.sleep(POLL_INTERVAL)

    log(f"⏱ 轮询超时（{max_minutes} 分钟），任务仍在跑。用 --resume {task_id} 接管。")
    return []


spec_project = "h3"


def main():
    ap = argparse.ArgumentParser(description="通用 H3 提交器（消费 taskspec.json）")
    ap.add_argument("taskspec", nargs="?", help="taskspec.json 路径")
    ap.add_argument("--dry-run", action="store_true", help="只打印绑定和 prompt，不真提交")
    ap.add_argument("--no-poll", action="store_true", help="提交后不轮询，留给 automation 兜底")
    ap.add_argument("--poll-minutes", type=int, default=180, help="轮询最长分钟数（默认 180）")
    ap.add_argument("--resume", metavar="TASK_ID", help="接管已提交的任务，只做轮询+下载")
    ap.add_argument("--api-key", default=None, help="覆盖 taskspec 里的 apiKey")
    ap.add_argument("--out-dir", default=None, help="覆盖 taskspec 里的 outDir")
    args = ap.parse_args()

    global _LOG_PATH, spec_project

    # ---------- resume 模式 ----------
    if args.resume:
        api_key = args.api_key
        if not api_key:
            print("[ERROR] --resume 必须配 --api-key", file=sys.stderr)
            return 1
        out_dir = Path(args.out_dir or ".")
        out_dir.mkdir(parents=True, exist_ok=True)
        _LOG_PATH = out_dir / f"h3_{args.resume}.log"
        log(f"接管任务 {args.resume}")
        poll_and_fetch(api_key, args.resume, out_dir, args.poll_minutes)
        return 0

    if not args.taskspec:
        print("[ERROR] 缺少 taskspec.json 路径", file=sys.stderr)
        return 1

    spec = json.loads(Path(args.taskspec).read_text(encoding="utf-8"))
    spec_project = spec.get("project", "h3")
    api_key = args.api_key or spec.get("apiKey")
    if not api_key:
        print("[ERROR] 缺 apiKey（taskspec 里没写，也没给 --api-key）", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir or spec.get("outDir") or ".")
    out_dir.mkdir(parents=True, exist_ok=True)

    log("=" * 72)
    log(f"RH 提交 · {spec_project}   [phase={spec.get('phase') or 'h3'}]")
    log(f"  workflowId  = {spec.get('workflowId')}")
    log(f"  instanceType= {spec.get('instanceType')}   duration = {spec.get('durationSec')}s")
    log(f"  aspectRatio = {spec.get('aspectRatio')}")
    log(f"  apiKey      = {api_key[:8]}****{api_key[-4:]}")
    log(f"  outDir      = {out_dir}")
    log("=" * 72)

    # 1) dry-run 不上传（避免无用网络 IO），只标注待上传项
    if args.dry_run:
        dry_run(spec, build_node_info(spec, {}, api_key, dry=True))
        return 0

    # 2) 上传 + 拼 nodeInfoList
    log("")
    log("[1/4] 上传素材（图片+音频，同文件去重 + 重试退避）…")
    node_info = build_node_info(spec, {}, api_key)
    log(f"  ✓ nodeInfoList 共 {len(node_info)} 项")

    # 3) create
    log("")
    log("[2/4] create …")
    task_id = create_task(api_key, spec["workflowId"], node_info,
                          spec.get("instanceType", "plus"))
    log(f"  ✓ taskId = {task_id}")
    _LOG_PATH = out_dir / f"h3_{task_id}.log"
    log(f"  日志落盘 → {_LOG_PATH}")

    info = {k: v for k, v in spec.items() if k != "apiKey"}
    info["taskId"] = task_id
    info["submit_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (out_dir / f"taskspec_{task_id}.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    log("")
    log("[3/4] 首检（30s）…")
    time.sleep(30)
    try:
        log(f"  status = {get_status(api_key, task_id)}")
    except Exception as e:                                       # noqa: BLE001
        log(f"  ! status 查询失败: {e}")

    if args.no_poll:
        log("")
        log(f"✅ 已提交 · taskId = {task_id}")
        log(f"   接管命令: python submit_h3.py --resume {task_id} --api-key <key> --out-dir {out_dir}")
        return 0

    # 4) 轮询 + 下载
    log("")
    log("[4/4] 轮询 + 取回产出 …")
    saved = poll_and_fetch(api_key, task_id, out_dir, args.poll_minutes)

    log("")
    log("=" * 72)
    if saved:
        log(f"✅ 完成 · {len(saved)} 个文件")
        for s in saved:
            log(f"   {s['path']}   ({s['costTime']}s / {s['consumeCoin']} 币)")
    else:
        log(f"⏳ 未完成 · taskId = {task_id}（用 --resume 接管）")
    log("=" * 72)
    return 0 if saved else 2


if __name__ == "__main__":
    sys.exit(main())
