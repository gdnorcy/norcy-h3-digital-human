# Studio 架构 · 进程 / 队列 / 状态机 / 错误码

> 适用：`NORCY H3数字人口播版` v1.0+ ｜ 实现：`tools/h3_studio.py`（页面在 `tools/board_ui.py`）
>
> 本版新增：**期级四阶段状态机**（§3.0）、**语音克隆阶段**（tts）、**切割确认闸**、
> **首段验证闸**、`write_prompts.py` 提示词写入入口。

---

## 1. 一句话

**磁盘是唯一事实来源，进程只是执行者。**

客户关机、进程被杀、API Key 换掉 —— 重启后从 `queue.json` 接着跑，**不丢任务、不重复提交、不重复扣费**。

---

## 2. 进程模型

```
┌─ h3_studio.py ───────────────────────────────────────────────┐
│                                                              │
│  线程 1：ThreadingHTTPServer  (127.0.0.1:<port>)              │
│     GET  /            看板 HTML                               │
│     GET  /api/state   看板数据（每 5s 拉一次）                 │
│     POST /api/submit  入队并开始跑                             │
│     ...                                                      │
│                                                              │
│  线程 2：调度循环 loop()  —— 每 10s 一轮                       │
│     1. 拉取 running 任务状态 → 成功则下载、失败则标错           │
│     2. 在并发额度内提交 queued 任务                            │
│     3. 重算 state.json + 心跳 + 离线快照 board.html            │
│                                                              │
└──────────────────────────────────────────────────────────────┘
```

启动方式：

| 命令 | 用途 |
|---|---|
| `python tools/h3_studio.py --client <客户>` | 前台（Ctrl+C 停，调试用） |
| `python tools/h3_studio.py --client <客户> --background` | **客户机用这个**；幂等，端口已占则跳过 |
| `python tools/h3_studio.py --client <客户> --once` | 只跑一轮（排错、自检，**会真提交队列里的任务**） |
| `python tools/h3_studio.py --client <客户> --no-server` | 只跑调度，不起 HTTP |

> `--background` 的 idempotency 由 **端口探测**实现：`port_ready(port)` 为真 → 直接返回
> `[SKIP] 端口已有服务在跑`。所以 `启动看板.bat` 可以反复双击。
> Windows 分支用 `subprocess.Popen(creationflags=DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP)`
> 让子进程脱离控制台；父进程立即退出，后台继续跑。

---

## 3. 任务状态机

### 3.0 期级状态机（**本版新增**，四阶段三闸）

```
tts ──▶ cuts ──▶ first ──▶ h3 ──▶ done
 ①       ②        ③        ④
 (自动)  (人闸①)  (人闸②)  (自动)  (人闸③)
```

| 阶段 | 谁推进 | 触发 |
|---|---|---|
| `tts` | 自动 | `submit_tts()` 提交克隆 → `tick_tts()` 轮询 → 下载 → **自动** `PC.plan()` → 置 `cuts` |
| `cuts` | **人** | 「✅ 确认切割方案」→ `confirm_cuts()` 真切 + 生成 shots → 置 `first`（**不入队**） |
| `first` | **人** | 「▶ 生成首段」→ `submit_first_round()` → 只入队 `s1` |
| `h3` | 自动 | 「▶ 继续生成剩余」→ `continue_all()` → 剩余段全部入队，置 `h3` |
| `done` | **人** | 全部段有 `done` 版本 → 勾选 → 「合并成片」 |

> ⚠️ **`cuts → first` 与「第 1 段入队」必须是两次独立动作。**
> 合成一次会让 agent 来不及写 `shot.promptEn`，第 1 段就用模板 prompt 提交了（静默降级）。
> `tests/test_prompt_gate.py` 有源码守卫钉住这条（确认分支里不许出现 `enqueue(`）。
>
> `tts` 的状态**不放在 `queue.json`** —— 它是"整期一条"，不属于"某一条镜头"，
> 落在 `episode.json` 的 `tts` 字段里（见 `data-schema.md` §2）。

`submit_first_round()` 的判据是**「队列里有没有 shot1 的任务」（任意状态）**，
不是另立一个"是否已开始"状态位 —— 状态位会被重跑/重试冲散，**队列才是事实**。

### 3.1 单条任务的调度状态机

```
                 enqueue
                    │
                    ▼
   ┌──────────── queued ────────────┐
   │  提交成功                      │ 814 队列满（≤2 次）
   ▼                                │ → degraded=True   ────────┘
submitted ──► running ──► done
   │              │
   │              ├─ FAILED / ERROR / CANCELED  ──► failed（不重试）
   │              │
   │              └─ 超 90 分仍在跑 ──► 保持 running + 卡片标注（不取消）
   │
   ├─ 414 欠费     ──► blocked（整条队列 paused）
   ├─ 810/803/805  ──► failed（配置错误）
   └─ 提交前自检 FAIL ──► failed（**不浪费一次提交**）
```

| 状态 | 看板显示 | 含义 |
|---|---|---|
| `queued` | 正在生成…（排队中） | 已入队，等并发额度 |
| `submitted` / `running` | 正在生成…（已等 N 分） | RH 侧在跑 |
| `done` | 可播放视频 | 已下载到 `videos/<镜>_<版本>.mp4` |
| `failed` | 红色报错块 + 错误信息 | 不自动重试 |
| `blocked` | 红色报错块「队列已暂停」 | 414 欠费，充值后恢复 |

**版本规则（硬约束）**：重跑 = 追加 `v2` / `v3`；`v1` 的文件**永不删除、永不覆盖**。
`next_vid()` 从已有版本号取 max + 1。

---

## 4. 调度循环（每 10s）

```python
limit = 0 if paused else (1 if degraded else max(1, account.maxConcurrent))
for ep in 所有期:                       # 客户可能切期，但其他期的任务照跑
    for t in 该期任务（按 createdAt 排序）:
        if t.status in (submitted, running): poll_one(t)      # 先拉状态
    running = 计数(submitted/running)
    for t in queued:
        if running >= limit: break
        if submit_one(t): running += 1
    save_queue(); rebuild_state()          # 落盘 + 重算看板投影
```

**并发额度优先级**：`paused(0) < degraded(1) < account.maxConcurrent`。

`paused` / `degraded` 是**进程内状态**吗？—— `degraded` 会同时写进 `account.lastConcurrencyFail`（跨重启保留提醒）；
`paused` 重启后重置为 False（充值后重跑一次即恢复），但 `blocked` 的任务状态留在 `queue.json` 里。

---

## 5. 错误码处置表

| 码 / 情况 | 含义 | 处置 | 为什么 |
|---|---|---|---|
| **814** | 队列满 / 并发受限 | **自动降级串行**（`degraded=True`）+ 重新排队（≤2 次）+ 写 `lastConcurrencyFail` + 看板黄色横幅 | 钱还没花出去，且原因是瞬时的 |
| **414** | 欠费 / 额度不足 | **暂停整条队列**（`paused=True`），任务标 `blocked`，红色横幅 | 重试也是白试，还会刷失败记录 |
| **810** | workflowId 无效 | 立即停止（任务 `failed`） | 配置错误，必须人工改 |
| **803 / 805** | 参数节点 / 枚举不匹配 | 立即停止 | 配置错误 |
| **811 / 1010** | 工作流不可用 / 账号异常 | 立即停止 | 配置错误 |
| **-1**（本脚本造的码） | 网络异常 | 任务保持 `queued`，下一轮重试；轮询期网络异常继续等 | 网络抖动不该算失败 |
| **FAILED（无码）** | 任务失败 | 卡片报错，**不自动重试** | FAILED 基本不扣费，但盲目重试会真花钱 |
| 轮询超 90 分钟 | 仍在跑 | **不取消**，卡片标注「已超 90 分钟仍在生成」 | RH 长任务真实存在 |

> 🔴 设计原则：**只有「钱还没花出去 + 原因是瞬时」的 814 才自动重试。**

---

## 6. 心跳与自愈

- 每次 `rebuild_state()` 写 `state.heartbeat = now_str()`
- 看板每 5s 拉一次 `/api/state`，算 `now - heartbeat`：
  - `< 45s` → 绿点「后台待命」/ 黄点「后台在跑」
  - `≥ 45s` → 红点「后台离线」+ 红色横幅（附恢复方法）

**自愈路径**：客户关机 → 重开 → 双击 `启动看板.bat` → `bootstrap` 体检 → `--background` 拉起 →
`loop()` 读 `queue.json` → `submitted/running` 的任务**带着 taskId 继续轮询**（不会重提交）→
`queued` 的按并发额度继续提交。

> `submitted` 状态的任务在重启后能接回，靠的是 `queue.json` 里持久化的 `taskId` ——
> 这也是为什么轮询必须落盘 taskId 而不是只存在内存里。

### 6.1 历史索引自愈（`sync_index`）

`index.json` 是**缓存**，`episodes/` 目录才是事实。`sync_index()` 负责让两者对齐：

- `boot()`（打开看板）**全量对齐**；`tick()` 与 `/api/state` **每轮对一次**（集合一致时几乎零成本）
- 覆盖三类真实故障：`index.json` 丢了 / 被手工改坏 / 客户直接拷了一个期目录进来 → 历史里看不到
- 反向也清：索引里指向**已不存在**（或已移出历史）的期 → 从列表里剔掉
- ⚠️ **曾经的 bug**：`/api/state` 只登记「被访问的那一期」，客户没点过 `GET /` 时历史是残缺的
- ⚠️ `episodes()` 只认**有 `episode.json` 的目录**（空目录 / 残留目录不算一期）

### 6.2 「移出历史」vs「彻底删除」

| | 落盘动作 | 视频文件 | 能否找回 |
|---|---|---|---|
| `purge=false`（默认）**移出历史** | 写 `<期>/.hidden` 标记 + 清 `state/queue/board` | **保留** | ✅ 删掉 `.hidden` 或调 `/api/unhide` |
| `purge=true` **彻底删除** | `rmtree` 整个期目录 | 一起删 | ❌ 拿不回 |

- **为什么必须有 `.hidden` 标记**：只删索引条目的话，下次索引被清空时目录会被扫回历史（**删了又活**）
- `episodes(visible=True)` 跳过带标记的；`hidden_episodes()` 只列带标记的 → 看板显示「另有 N 期可找回」
- **在途任务拦截**：该期还有 `queued/submitted/running` 任务时，`/api/delete` 返回 **409**
  （任务已提交出去=钱已经花了，删掉会变成下载不回来的孤儿）；确要强行删传 `force:true`

---

### 6.3 空态：`clients/` 下还没有任何客户

客户拿到的第一天就是这个状态。它必须能"优雅地空转"，因为客户只会双击 `启动看板.bat`。

| | 行为 | 为什么 |
|---|---|---|
| 进程 | **照常启动**（HTTP + 调度线程） | 直接退出 = 黑窗口一闪，客户完全不知道发生了什么 |
| `GET /` | 渲染 **`board_ui.setup_page()`** 引导页（三步教你建客户 + 命令示例 + 刷新按钮） | 把"下一步干什么"写进浏览器里 |
| `GET /api/state` | 返回完整骨架 + `setup.needed = true` | 前端不需要特判空对象 |
| `tick()` | 直接 `return` | 没客户就没任务。心跳由 `/api/health` 实时给，不依赖 tick |
| 所有 POST（除 `/api/stop`） | **400** + 友好提示 | 见下 |
| 落盘 | **一律不落** | 见下 |

**为什么必须拦住写操作**：空态下 `self.client == ""`，而 `ep_dir("")` 会退化成
`clients/episodes/`（空字符串段被折叠）—— 放行的话任何一次写操作都会**凭空建出
`clients/episodes/` 并往里写 `episode.json`**，污染技能包本身。同理
`account()` / `index()` / `log_path` 都会落到 `clients/` 根上。

所以 `Studio.empty`（= `not client`）是一个**全局只读开关**，在这几处生效：
`__init__`（不 mkdir）、`account()`/`save_account()`、`save_index()`、`sync_index()`、
`tick()`、`do_POST()`。新增任何写盘方法时**都要先想一下空态**。

> 回归：`tests/test_empty_state.py`（26 项）。它把 `tools/` 复制到一个 clients/ 为空的
> 临时技能目录里跑，专门断言"零污染 + 后台真的监听上了"。

**另一个已修的坑**：`--background` 重拉自己时曾用 `[c for c in cmd if c]` 去空值，
`client` 为空时会把空串吃掉 → 参数整体错位（`--client` 抢走 `--port` 的值）→
子进程 argparse 报错后**静默退出**（stderr 进了 DEVNULL）→ 表现是"提示已拉起但端口没监听"。
**现在按条件拼接命令行，不靠过滤空串。**

---

## 7. HTTP API 契约

| 方法 | 路径 | 参数 | 说明 |
|---|---|---|---|
| GET | `/` | `?ep=` | 看板 HTML（空态时是引导页） |
| GET | `/api/state` | `?ep=` | `{ok, state, account, history, hidden, currentEpisode, setup, config}` |
| GET | `/api/history` | — | `{ok, history:[{episode, shotCount, doneCount, createdAt, updatedAt}], hidden:[期名]}` |
| GET | `/api/health` | — | `{ok, heartbeat, pid, paused, degraded, counts}` |
| GET | `/media` | `?ep=&f=` | 视频文件（**做了路径穿越防护**，越界返回 404） |
| POST | `/api/submit` | `{ep, instanceType?}` | **阶段感知**：`tts`→提交语音克隆（**`voiceMode=direct` 时改为起"反听+切割"线程**，本地活儿、不花钱）；`cuts`→**409 拒绝**（必须先确认切割）；`first`→见下；`h3`/`done`→把尚未提交的镜头全部入队。同时清除 `paused` |
| POST | `/api/confirm_cuts` | `{ep, segments?, instanceType?}` | **闸①**：真切 + 生成 shots → 置 `first`。**故意不入队**（防首段抢跑），返回 `needPrompts:true` |
| POST | `/api/setline` | `{ep, segId, line}` | **成品语音模式的「✎ 改文字」（2026-09-23）**：改切割方案里某段的口播文字 + 重算音节 + **作废该段 `promptEn`**（`<d>` 必须与 line 逐字一致）+ 重拼 `script`；**不改时长/切点**。仅 `stage=cuts` 允许，确认后返回 400（要改走 `/api/replan`） |
| POST | `/api/replan` | `{ep, script?}` | 用（可改过的）文案重算切割方案，置回 `cuts` |
| POST | `/api/continue` | `{ep}` | **闸② 后半**：把剩余段全部入队，置 `h3` |
| POST | `/api/rerun` | `{ep, shotId, instanceType?}` | 单条重跑 → 追加新版本（旧版本永不覆盖） |
| POST | `/api/merge` | `{ep, order:[{shotId,vid}]}` | 按数组顺序合并（**勾选顺序 = 成片顺序**） |
| POST | `/api/mode` | `{ep, audioMode}` | 本版**只接受 `full_track`**；传 `voice_clone` 一律 **400**（本版音频恒为 1:1 复用） |
| POST | `/api/instance` | `{ep, instanceType}` | 切 `plus` / `ultra`（同时写入客户档案的 `memberLevel`） |
| POST | `/api/account` | `{...}` | 更新客户档案（会员 / 并发 / 到期日） |
| POST | `/api/delete` | `{ep, purge?, force?}` | 移出历史 / 彻底删除；有在途任务且未 `force` → **409** |
| POST | `/api/unhide` | `{ep}` | 把「移出历史」的期找回历史列表 |
| POST | `/api/stop` | — | 停后台（关 HTTP 服务 + 停调度线程） |

**`/api/submit` 在 `first` 阶段的两态行为**（由 `submit_first_round()` 决定）：

| 队列里有没有 shot1 的任务 | 行为 | 返回 |
|---|---|---|
| **没有** | 只入队 `s1` | `{stage:"first", round:"first"}` |
| **有**（任意状态） | 剩余段全部入队 | `{stage:"h3", round:"rest"}` |

所以看板上同一个按钮会随状态在「▶ 生成首段」与「▶ 继续生成剩余 N 段」之间切换。
前端 `firstState()` 与后端用**同一套判据**，弹窗里预估的花费也按这一轮的**真实条数**算
（不能虚报成全部段数 —— 用户最恨"说好的 1 段变成 10 段"）。

**参数校验**：`audioMode` / `instanceType` 只接受白名单值，非法值返回 400；
`order` 为空返回 400；`/media` 越界返回 404；删除有在途任务返回 409；
**空态下除 `/api/stop` 外全部 400**（见 §6.3）。

> ⚠️ `POST /api/state?ep=<不存在的期>` 这类**只读路径不能有副作用** ——
> `rebuild_state()` 开头检查 `episode.json` 是否存在，不存在直接返回空 state，
> **不建目录、不写历史索引**（曾踩过：访问不存在的期会凭空建出一个目录并进历史列表）。

---

## 8. 目录布局

```
clients/<客户>/
├── account.json        会员档位 / maxConcurrent / 到期日 / lastConcurrencyFail
├── index.json          历史期索引（按 updatedAt 倒序）
├── studio.log          后台日志（提交/完成/失败都有时间戳）
├── assets/             形象图 / 场景图 / 音色样本（**全客户共用**）
└── episodes/<期>/
    ├── episode.json    期主数据（镜头/文案/时长/素材/音频用途/档位）
    ├── .hidden         「移出历史」标记（有它就不出现在历史列表里；删掉即找回）
    ├── queue.json      任务队列（**唯一事实来源**，只增不减）
    ├── state.json      看板投影（看板只读它）
    ├── board.html      离线快照
    ├── prompts.json    每镜 prompt + 节点绑定（build_prompt 产物）
    ├── tasks/<key>.json  每条任务的 taskspec 快照（排错用，含完整 prompt）
    ├── videos/         <镜>_<版本>.mp4 + 成片_vN.mp4（**永不覆盖**）
    └── audio/          切好的音频片段
```

---

## 9. 已知限制

1. **需要客户机器保持开机**才能无人值守跑完；关机后重开需再双击一次 `启动看板.bat`。
   已用「心跳 + 落盘队列 + 离线快照」三重兜底，但**做不到 7×24 无人值守**。
2. **看板仅本机可访问**（绑 `127.0.0.1`）。手机预览需另走导出预览包。
3. **单进程单客户**：一个后台进程盯一个客户目录；多客户各自起一个端口。
4. 调度是**串行 tick**（10s 一轮），任务多时提交会分批推进，不是瞬间全部提交 —— 这是刻意的（防 814）。
5. **「移出历史」的期没有 UI 找回入口**：看板只显示「另有 N 期可找回」，要恢复得跟 agent 说一句
   （agent 调 `/api/unhide`，或直接删掉该期的 `.hidden` 文件）。刻意不放进 UI —— 抽屉里堆一份「回收站」
   对小白只会更晕。
