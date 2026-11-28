# tgshelf —— 把 Telegram 当网盘用

最小可用版本：一个 Python 文件 + 一个 tkinter 窗口，把文件丢进 Telegram 的
**Saved Messages（`--chat me`）或你自己的私有频道**，再用一条命令取回来。

- 不走 Bot API，走 **MTProto 用户会话**（telethon）。所以没有 20 MB/50 MB 的 Bot 限制。
- 不加密、**大文件自动分卷**：超过单卷上限就自己切成几卷、合并与校验全自动，
  用户只需要上传一次、下载一次（见 `docs/分卷合并-20261121.md`）。
- 复用 `../cold-vault/scripts/tg_upload.py` 的凭据读取与代理探测思路（复制函数体，不改原文件）。

---

## 这是什么

把 Telegram 的 **Saved Messages（`--chat me`）或你自己的私有频道**当成一块网盘：文件传上去、列表能翻、随时取回。
Windows 上是一个**双击即用**的窗口程序（Python + tkinter 打包成 exe），登录一次，之后上传、下载、分卷合并全在界面里点。

- 走 **MTProto 用户会话**（telethon），不是 Bot API —— 所以没有 20 MB / 50 MB 的 Bot 限制，单文件上限看你的账号（普通 2 GB / Premium 4 GB），超过就自动分卷。
- 数据只在**你自己的 Telegram 账号**里，程序不经过任何第三方服务器。
- **不加密**（Telegram 云端本身加密）；要端到端保护，先自己压缩加密再上传。
- 主要用途：临时转运大文件、手机上顺带就能看、给自己当一块不要钱的冷备份。它**不是**同步盘，没有自动双向同步。

## 下载

[![最新版](https://img.shields.io/github/v/release/HokleinDelrin/hd-tgshelf?label=%E6%9C%80%E6%96%B0%E7%89%88&color=2ea44f)](https://github.com/HokleinDelrin/hd-tgshelf/releases/latest)
[![下载量](https://img.shields.io/github/downloads/HokleinDelrin/hd-tgshelf/total?label=%E4%B8%8B%E8%BD%BD&color=1f6feb)](https://github.com/HokleinDelrin/hd-tgshelf/releases)

**Windows 解压即用**（不用装 Python、不用装依赖）：

| 下载 | 大小 | 内容 |
|---|---|---|
| [tgshelf-windows-v1.0.0.zip](https://github.com/HokleinDelrin/hd-tgshelf/releases/download/v1.0.0/tgshelf-windows-v1.0.0.zip) | 34.0 MB | 解压得到一个 `TG网盘\` 文件夹，里面有 `TG网盘.exe`（10.6 MB）和 `_internal\` |

其他版本见 [Releases](https://github.com/HokleinDelrin/hd-tgshelf/releases)。

> **别只把 exe 拖出来用**：这是 onedir 打包，`_internal\` 是运行库，缺了打不开。要挪位置就整个文件夹一起挪。
> 杀软对 PyInstaller 单文件/onedir 程序偶尔误报，把整个文件夹加白名单即可（源码全在这，可自己打包复现）。

## 怎么用

1. 解压，双击 **`TG网盘.exe`**（不会有黑窗口弹在前面，日志写在 exe 旁边的 `logs\`）。
2. **第一次打开**：右上角点「登录」→ 填手机号（带国家码，如 `+8613800138000`）→ 收验证码 →（开了两步验证再输密码）。
   登录态存在 exe 旁边的 `state\tg.session`，**之后直接进，不用再登**。换电脑就照这个流程重登一次。
   还没有 Telegram 账号、不知道怎么建私有频道？看 [`docs/01-安装和注册Telegram.md`](docs/01-安装和注册Telegram.md)。
3. 登录后：左栏是目录（= Telegram 话题），右栏是文件列表。
   **「上传文件」/「上传文件夹」** 传；**双击某个文件**下载到 `%USERPROFILE%\Downloads\TG网盘`（下载目录可在界面里改）。
   超过单卷上限的大文件会自动切卷，下载时自动合并并校验，你只需要点一次。

命令行也行（需要 Python 3.10+ 和 `pip install telethon`）：

```bat
python tgshelf.py put  D:\big\photo.zip --dir 照片/2026   :: 上传
python tgshelf.py ls                                      :: 列表
python tgshelf.py get  photo.zip --dest .\out             :: 下载
python tgshelf.py gui                                     :: 图形界面
```

更多用法（话题当目录、分卷、断点续传、代理）见 [`docs/02-用这个网盘.md`](docs/02-用这个网盘.md) 和下面「1. 快速开始」。

## 截图与界面说明

![发布后的 exe 主界面](docs/gui-03-exe-main.png)

- **顶部左**：登录状态（已登录时第 2 步那个「登录」按钮会消失）。
- **左栏**：目录树 = Telegram 话题，点一格只看这一格。
- **右栏**：文件名 / 大小 / 日期 / msg_id；点表头排序，顶部搜索框实时过滤。
- **底部**：状态栏 + 进度条，传输中显示百分比和速度。

其他界面图：

| 图 | 说明 |
|---|---|
| [`docs/gui-01-main.png`](docs/gui-01-main.png) | 真运行，141 个文件的列表 |
| [`docs/gui-02-sort-search.png`](docs/gui-02-sort-search.png) | 按文件名倒序 + 搜索 `zip` 命中 3 / 共 6 |
| [`docs/gui-04-login-panel.png`](docs/gui-04-login-panel.png) | 登录面板（手机号 / 验证码 / 两步验证密码） |
| [`docs/gui-05-login-invalid.png`](docs/gui-05-login-invalid.png) | 手机号格式错误时的提示 |
| [`docs/gui-06-login-check.png`](docs/gui-06-login-check.png) | `login --check` 验证现有 session |

---

## 1. 快速开始

```bat
cd C:\All\Work\VibeCoding\Softwares&Tools\tgshelf

REM 看有什么（默认 --chat me）
tgshelf.cmd ls

REM 传一个文件，归到逻辑目录「测试」下
tgshelf.cmd put "D:\big\photo.zip" --chat me --dir 测试 --caption "随手记"

REM 取回来（文件名可以模糊匹配，也可以直接给 msg_id）
tgshelf.cmd get photo.zip --dest .\tmp_dl

REM 要链接
tgshelf.cmd share 154

REM 图形界面
tgshelf.cmd gui
```

`tgshelf.cmd` 里写死了 `%LOCALAPPDATA%\Programs\Python\Python311\python.exe`
（本机装了 telethon 1.45.0 的那个）。也可以直接：

```bat
"%LOCALAPPDATA%\Programs\Python\Python311\python.exe" tgshelf.py ls
```

### 命令一览

| 命令 | 作用 |
|---|---|
| `login [--check]` | 见下面「换一台电脑 / session 失效」 |
| `ls [--chat CHAT] [--json] [--limit N]` | 列出会话里的文件消息：文件名 / 大小 / msg_id / 日期 / 链接，按 `dir` 分组 |
| `login [--check] [--phone +86…] [--code 12345] [--password …]` | **交互式登录**：手机号 → 验证码 →（开了两步验证再输密码），成功后身份 + session 直接写进 `state/tg.session`。`--check` 只验证现有 session（`get_me()`），不给任何人发东西 |
| `put <路径...> [--chat CHAT] [--dir 照片/2026] [--caption 文本] [--sleep N] [--workers N] [--conns N] [--no-resume] [--clean]` | 上传（`force_document`，显示百分比 + 滚动窗口速度）。**分片并发上传**：`--workers` 是并发分片数（0=按 RTT 自动），`--conns` 是并行 TCP 连接数（默认 1）。**断点续传**：中断后重跑同一文件只补剩下的分片；`--no-resume` 强制从零；`--clean` 清 7 天前的续传残留。可一次给多个文件 |
| `get <文件名或msg_id> [--dest 目录] [--chat CHAT]` | 下载并校验大小，打印 sha256 |
| `share <msg_id> [--chat CHAT]` | 打印消息链接 |
| `gui [--chat CHAT] [--selftest] [--autoclose 秒]` | tkinter 单窗口：左目录树 / 右文件列表 / 上传文件 / 上传文件夹 / 刷新 / 底部状态栏（进度+速度） |

全局开关：`--proxy socks5://127.0.0.1:7897`、`--no-proxy`、`--chat`、`--topic <名字或id>`。

`--topic` 不给 `--chat` 时，默认用 `bucket.json` 里的 `chat_id`；话题名直接查表（大小写不敏感），数字当 topic id 用。

`gui` 里双击文件 → 下载到 `%USERPROFILE%\Downloads\tgshelf`；已存在同名文件会自动跳过（不覆盖）。

### 「目录」是怎么来的（两层，话题优先）

**第一层：Telegram 原生的「话题」就是目录。** 桶是一个开了 forum 的私有超级群，
每个 topic 等于一个文件夹，文件按 topic 分开存、分页、算空间。这是首选：

```bat
python tgshelf.py put 照片.jpg --topic 照片
python tgshelf.py ls --topic 照片          :: 只看这一格
python tgshelf.py ls                       :: 不带 --topic = 按话题分组列全桶
python tgshelf.py get 照片.jpg --topic 照片 --dest .\out
```

topic 名字与 id 的对应写在 `bucket.json`（当前：照片=2 / 文档=3 / 安装包=4 / 其他=5 / General=1）。
换桶就改这个文件，代码不用动。

**第二层（兼容旧消息）：消息 caption 第一行当目录标记。** 2026-11-20 之前传的文件没有 topic，
只能靠 caption：

```
[tgshelf] dir=照片/2026
你自己写的 caption 从第二行开始
```

`put --dir 照片/2026` 会写这一行；没有这一行的老消息归到 `(root)`。
新代码里 `--topic` 优先，`dir=` 只在读老消息时兜底。

---

## 2. session 与凭据在哪

| 东西 | 位置 | 说明 |
|---|---|---|
| MTProto session | `tgshelf\state\tg.session` | **每台机器自己 `login` 生成**（账号「冰」）。也可以从 `cold-vault\state\tg.session` 复制一份，但同一时间只能一处用 |
| api_id / api_hash | 注册表 `HKCU\Environment` 的 `TG_API_ID` / `TG_API_HASH` | 先读 `os.environ`，读不到就直接 `reg query` 那一支；不依赖 `cold-vault\tg.cmd` |
| 代理 | `TG_PROXY` 环境变量 > Windows 系统代理（`HKCU\...\Internet Settings`） | 本机现在是 `socks5://127.0.0.1:7897` |
| 下载目录 | `%USERPROFILE%\Downloads\tgshelf` | `get --dest` / GUI 双击都落这里 |

`state/` 已进 `.gitignore`，**session 等于登录凭据，绝不提交、绝不外发**。

> 两个程序不能同时用同一个 session 文件。tgshelf 用副本就是为了不和 cold-vault 抢。
> 如果 session 失效/被踢：**跑一次 `login`**（见下）；或者把 `cold-vault\state\tg.session` 重新复制一份覆盖。

### 换一台电脑 / session 失效：先 `login`

```bat
python tgshelf.py login --check      :: 只验：现在这份 session 还有效吗（不会给别人发东西）
python tgshelf.py login              :: 真登录：手机号 → 验证码 →（开了两步验证再输密码）
```

1. 先确认 `TG_API_ID` / `TG_API_HASH` 有值（`login` 缺了就打印一份 my.telegram.org 的申请步骤）。
   **用自己的 api_id**；公共 api_id 会被 Telegram 连坐封号。
2. `login` 会问 `请输入手机号（带国家码，如 +8613800000000）：`，然后 `send_code_request`；
   验证码在 Telegram App 的「Telegram」服务消息里。
3. 验证码对了就直接登进，打印 `已登录：冰 冰 (id=6977395914)`；开了两步验证的账号会再问一次密码。
4. 登录成功后身份信息写进 `state/tg.session`（下次不用再登）；没有 `bucket.json` 会自动新建一个
   （`chat_id` 留空，到 GUI 里选会话，或 `--chat <id>` 指定）。
5. GUI 用户不用碰控制台：窗口左上角「登录」打开**登录面板**（`LoginPanel`）——
   国家/地区是下拉（默认 `+86 中国大陆`），号码只填数字，下面实时预览
   `将发送到：+86 138…`；号码不是 6–15 位纯数字时「发送验证码并登录」是灰的，旁边红字说明原因。
   api_id / api_hash 就在面板里填，「保存凭据」写 `HKCU\Environment` 后**本程序立刻生效**
   （`load_creds()` 直接读注册表，不必重开）；缺凭据时点「我没有 api_id / api_hash」跳
   `my.telegram.org/apps`。面板右侧「检查登录状态」给三行事实：session 文件路径 + 修改时间 /
   `GetMe` 名字与手机尾号 / 当前代理是否可达；失效时直接指出是哪一种（session 过期、代理不通、
   api_id 换过 —— Telegram 把不同 api_id 当不同客户端，session 会直接作废）。
   截图见 `docs/gui-04-login-panel.png`、`gui-05-login-invalid.png`、`gui-06-login-check.png`，
   细节与验收记录见 `docs/登录面板-20261121.md`。

> `login` 只做 `send_code_request` / `sign_in` / `get_me` 三件事，不给任何人发消息。
> 自己的号码收到验证码是它的正常行为；**别拿别人的号码试**。

### 登录入口：验证码 / 使用 Telegram 登录（手机确认）（2026-11-23）

- **先说原理（写进 GUI 也是这么写的）**：Telegram **没有**能给第三方桌面客户端发放会话的
  OAuth / Login Widget —— 那个（网页版那个）只给 id + 名字，**拿不到能上传文件的 MTProto 会话**。
  所以「使用 Telegram 登录」在本程序里的正确形态就是**手机点确认**，两种投递方式：
  1. **扫码**：手机 Telegram → 设置 → 设备 → 扫码登录 → 扫面板里的码；二维码 60 秒过期，面板自动换新的。
  2. **深链**：「复制登录链接」拿到 `tg://login?token=<qr.token>`，**手机 Telegram 里打开它 = 扫同一张码**；
     「打开链接」先试 `os.startfile`（`tg://` 协议处理器），失败退 `webbrowser`，都不成就只复制。
- 面板上两组按钮并列：**「验证码登录」**与**「使用 Telegram 登录（手机确认）」**（扫码 / 复制登录链接 / 打开链接）。
- 本机装了 Telegram Desktop（`%APPDATA%\Telegram Desktop\tdata` 存在）时只多一行提示：
  **检测到本机 Telegram Desktop，但本程序不读取它的数据**（要额外第三方库，且风险高）。不实现导入。
- **验证码现状（实测结论，行为未改）**：手机 Telegram 已登录同一账号时，验证码会发到 Telegram
  官方服务号，**Telegram 可能不发短信（`next_type=None`）** —— 这句话常驻在面板上，别再对着手机等短信。
- **退出登录**：session **改名备份**（`tg.session.bak-<时间戳>`，不删），界面同时清成「未登录」：
  文件列表、左侧话题/分类计数、命中 X / 共 Y、N 个文件 / 大小、会话名、搜索框一起清空，
  左侧只留一行「（未登录 — 点「登录」或「使用 Telegram 登录（手机确认）」）」，
  状态栏只留「未登录 —— 已退出登录；session 已备份为 …」。逐项断言在那条自检里：
  `python tgshelf.py gui --selftest` → `退出登录清空: PASS`。

---

## 3. 限制（先知道，再决定信不信它）

1. **单条消息有附件上限，但文件本身没有。** 超过 `SPLIT_PIECE`（1900 MiB）的文件
   自动切成 `原名.partNN.tgshelf` 几卷，每卷一条独立消息；列表里只显示一行，
   下载时自动按序合并并校验整文件 sha256。用户不需要拼、不需要数卷、不需要记顺序。
   细节见 `docs/分卷合并-20261121.md`。
2. **Telegram 云端不是永久备份。** 官方条款里没有 SLA，账号被限制/注销、频道被清空，
   文件一起走。真重要的数据请保持「本地 + 异地 + 云端」三份，别把 tgshelf 当唯一副本。
3. **Saved Messages 只有你自己看得见**，换号/换 session 就看不到了；要共享就用私有频道 + 加人。
4. **用户对话（含 `--chat me`）没有可用的 `t.me/c/...` 链接。** `ls` 照样按规则拼出
   `https://t.me/c/<id>/<msg>`，但在浏览器里打不开；`share` 会额外打印
   `tg://openmessage?user_id=...&message_id=...` 深链，客户端里能跳。频道/超级群才有公开链接。
5. **不做**：断点续传、重命名、删除、编辑、去重、秒传（Telegram 自己有 file id 去重，
   但这里没用）、多账号、目录的真实层级（只有 caption 标记）。
6. **`ls` 只列文件消息（document）**，纯图片消息（photo）不在列表里。
7. **大文件的瓶颈在「到 Telegram DC 的这条路径」，不在并发数**（本机实测 ~0.3–0.4 MB/s，
   加并发、加连接、换节点都不动）。见下面「为什么慢」的实测表和结论。

### 为什么慢（实测，2026-11-20，`--chat me`，`socks5://127.0.0.1:7897`）

先量再改。`tools/bench.py` 量 RTT、单 part 耗时、part_size 扫描、并发扫描、多连接扫描：

| 量什么 | 结果 |
|---|---|
| RTT（`PingRequest` ×10 中位数） | **250–297 ms**（min 234 / max 312） |
| 单 part 512 KB 顺序发（×5 中位数） | **1265–1891 ms/块** ⇒ 0.26–0.40 MB/s |
| 单连接理论上限 = part_size / RTT | 512 KB / 0.25 s = **2.00 MB/s** |
| part_size 扫描（20 MB，`upload_file`） | 512 KB → 0.39 MB/s；**1024 / 2048 KB 直接被 telethon 拒绝**（`ValueError: must be less or equal to 512KB`） |
| telethon 默认 part 大小（不显式给 `part_size_kb` 时） | <100 MB → 128 KB；≤750 MB → 256 KB；更大 → 512 KB（`utils.get_appropriated_part_size`）。MVP 里显式写了 512 |
| 并发扫描（20 MB，自实现 raw 上传） | 4 路 **0.41** / 8 路 0.31 / 16 路 0.32 MB/s |
| 多连接扫描（5 MB，每连接 8 路） | 1 条 0.31 / 2 条 0.31 / 4 条 0.31 MB/s |
| 换节点（5 MB，8 路） | 🇯🇵Japan02 0.38、🇭🇰HK01 0.30、🇸🇬SG01 0.30、Taiwan01 0.29、🇺🇸US02 0.30 MB/s |
| 换传输层（下载 8 MB，8 路） | full 0.37 / abridged 0.30 / intermediate 0.33 / obfuscated 0.20 MB/s |
| 换成 HTTP 代理（20 MB） | 0.36 MB/s（与 socks5 无差别） |
| **同一条代理的原始带宽**（Cloudflare 测速） | 上传 **3.75 MB/s**、下载 **4.4 MB/s** |
| 直连 Telegram DC（91.108.56.130 = DC5、149.154.167.51 的 443/80/5222） | **全部 timeout**（本机国内直连不通） |
| Telegram **下载**方向（8 MB，1/8 路、1/4 连接） | **0.25 / 0.33 / 0.33 MB/s** |

结论（三条，按证据强弱）：

1. **不是 RTT 也不是并发**：RTT 250 ms 对应的单连接上限是 2 MB/s，而单块实测要 1.3 s——
   是带宽不够，不是等回包。真按 RTT 卡的话，16 路并发至少该到 3 MB/s，实测 0.32。
2. **不是代理的带宽、不是节点、不是传输层、不是 socks 层**：同一条代理跑 Cloudflare
   有 3.75 MB/s 上行 / 4.4 MB/s 下行；5 个节点、4 种传输层、HTTP 与 SOCKS5 全部落在 0.29–0.38。
3. **是「本机 → 代理出口 → Telegram DC5」这段路径的硬限速，且双向对称**：
   上传 0.30–0.41、下载 0.25–0.33；加连接（1/2/4 条）、加并发（1/4/8/16 路）总量不变。
   直连不通（443/80/5222 全 timeout），所以没有「绕开代理」这条路可走。

⇒ **500 MB 目标 2 MB/s 在这条路径上到不了**；并行上传仍然保留（它把 5 MB 小文件从
21.2 s 压到 15–16 s，且大文件能跑满这条路径的上限），但它治不了这个 0.3 MB/s 的天花板。
要真到 2 MB/s，得换一条到 Telegram DC 的线路（换机场/换落地/自建），不是改代码。


---

### 断点续传（2026-11-20 加，实测过）

这条慢链路上断一次就重传全部，所以 `put` 现在把分片进度落盘：

- 进度文件：`%LOCALAPPDATA%\tgshelf\resume\<文件 sha1 前16位>.json`，字段
  `{file_sha1, size, name, chat_id, topic_id, file_id, part_total, part_size, done_parts, updated_at}`。
- 每完成 N 个 part 落一次盘（N = 并发路数），退出前（含 Ctrl+C / 异常）再落一次；写盘是
  `*.tmp` → `replace` 的原子写，被 `taskkill /F` 也不会留半截 JSON。
- 重跑同一文件（同 sha1）时打印 `resume: 已传 248/400 parts（124.00 MB）沿用 file_id=…`，
  只补剩下的 part，全部到齐后照常建消息。
- 续传前核对：sha1、大小、chat、话题、`part_total`。任一条不符就丢掉进度、打印原因从零开始；
  文件被改过一字节（同名同大小、sha1 变了）也能识别——按 sha1 找不到时会兜底按同名同大小
  捞出旧进度来核对，打印 `resume: sha1 不符，从零开始`。
- 传成功即删进度文件；`put --clean` 清 7 天前的残留。GUI 上传走同一个 `upload_file_parallel`，
  没有第二份实现。

实测（200 MB，`--workers 8`，话题「其他」）：跑到 62.5%（248/400 parts）时 `taskkill /F` 杀掉进程，
进度文件里 248 条 done_parts 齐全；重跑同一命令 → 只补 152 parts，**144.0s** 传完并建消息，
`get` 回来 sha256 与原文件一致（`45b827f5…27707b`）。按同链路 0.31–0.5 MB/s 算，全量约 7–11 分钟。

## 4. 常见错误

| 症状 | 原因 | 怎么办 |
|---|---|---|
| `代理不通：socks5://127.0.0.1:7897（... 没有监听）` | Clash/V2Ray 没开，或换了端口 | 打开代理；或 `set TG_PROXY=socks5://127.0.0.1:1080`（设完重开终端）；能直连就加 `--no-proxy`。程序在连之前先探测端口，1 秒内就报错，不会干等 |
| `连不上 Telegram：TimeoutError` / `Attempt N at connecting failed` | 端口在监听但线路不通（节点挂了/被限速/被墙） | 换节点；代理软件里试 `https://api.telegram.org` 通不通；直连基本不通 |
| `session 不在登录状态` | session 文件空了、被别的程序占着、或账号被登出 | 关掉另一边；跑 `login` 重新登录（或 `login --check` 先确认是哪一种）；也可以从 cold-vault 复制 session |
| `缺 TG_API_ID / TG_API_HASH` | 注册表和环境变量都没有 | 跑 `login`，它会把 my.telegram.org 的申请步骤打出来；然后 `setx TG_API_ID ...` / `setx TG_API_HASH ...`（程序也直接读注册表，不必重开终端） |
| `合并后 sha256 不符` | 分卷少了一卷、或某一卷被改过 | 重跑一次 `get`；仍不符就在 Telegram 客户端里核对这一组的卷数（元数据在每卷 caption 第 2 行） |
| `没有文件名含「xxx」的消息` | 名字打错，或文件不在这个会话 | 先 `ls`，或用 msg_id：`get 154` |
| `大小不一致！` | 下载中断 | 重跑一次 `get`（会覆盖 `.part`） |
| `database is locked` | 两个程序同时用同一个 session | 只留一个；确认 `tgshelf\state\tg.session` 不是被 cold-vault 指过去的软链接 |

---

## 5. 给别人用时，他需要什么

**最省事的办法：把 `C:\All\Software\TgShelf\` 整个目录拷给他**（onedir：`TG网盘.exe` + `_internal\`，
一共 ~53 MB），双击 `TG网盘.exe` 就出窗口。他要做的只有三步：

1. **自己的 Telegram 账号**（手机号注册），手机上能收到验证码。
2. **自己的 api_id / api_hash**：`https://my.telegram.org` → API development tools 建一个 app，
   填进 `HKCU\Environment` 的 `TG_API_ID` / `TG_API_HASH`（不填也行——`login` 会把步骤打出来）。
   **不要**把这边 `state\tg.session` 发给他，也不要用公共 api_id（会连坐封号）。
3. **登录一次**：窗口左上角「登录」按钮（或命令行 `TG网盘.exe login`），手机号 → 验证码 →（有 2FA 再输密码）。
   成功后 session 落在他自己的 `state\tg.session`，之后打开就能用。

再往下他还需要：**一个能连 Telegram 的网络**（代理或境外网络，国内直连不通）；
`bucket.json` 里的 `chat_id` 是**这边**的私有频道，他要填自己的（GUI 里选，或改 json）。
如果他想跑源码而不是 exe：Python 3.11 + `pip install telethon`，三个文件（`tgshelf.py` / `tgshelf.cmd` / 空 `state\`）就够。

---

## 6. 自测记录（2026-11-20，真跑，`--chat me` = Saved Messages）

环境：Windows，Python 3.11.9，telethon 1.45.0，代理 `socks5://127.0.0.1:7897`。
测试文件自己生成（`tools/mktest.py`，5 MB 随机字节 + 1 MB 文本），文件名带 `_tgshelf_test`。
没有给任何真人发消息，没有删除/编辑任何已有消息。

### 1) 上传 5 MB（`put ... --dir 测试`）

```
> python tgshelf.py put .\tgshelf_test_5mb_tgshelf_test_20261120.bin --chat me --dir 测试
→ 冰 冰（Saved Messages / 用户 6977395914）  目录=测试
上传 tgshelf_test_5mb_tgshelf_test_20261120.bin  5.00 MB
  上传 [####################] 100.00%  5.00 MB / 5.00 MB  246.56 KB/s
  完成 5.00 MB  用时 21.2s  平均 242.01 KB/s  msg_id=154
  链接 https://t.me/c/6977395914/154
共上传 1 个文件。
exit=0   （整条命令 wall 23.48s，含连接/握手）
```

有进度、有速度、退出码 0。**5 MB / 21.2 s ≈ 242 KB/s**。

### 2) 列表与 dir 分组（`ls --chat me`）

```
> python tgshelf.py ls --chat me
冰 冰（Saved Messages / 用户 6977395914）  共 4 个文件，6.06 MB

[(root)]  2 个，60.39 KB
  #153     1.44 KB    2026-11-19 22:11 manifest.json
           https://t.me/c/6977395914/153
           caption: picshelf-smoke / manifest.json
  #152     58.95 KB   2026-11-19 22:11 payload.zip
           https://t.me/c/6977395914/152
           caption: picshelf-smoke / payload.zip

[测试]  1 个，5.00 MB
  #154     5.00 MB    2026-11-20 08:00 tgshelf_test_5mb_tgshelf_test_20261120.bin
           https://t.me/c/6977395914/154

[测试/子目录]  1 个，1.00 MB
  #155     1.00 MB    2026-11-20 08:02 tgshelf_test_1mb_tgshelf_test_20261120.txt
           https://t.me/c/6977395914/155
           caption: 第二个测试文件
exit=0
```

（`#152/#153` 是之前别的工具留下的，不是这次传的，只做了读操作。）
大小对得上（5.00 MB），分组就是 caption 里的 `dir=测试`。

### 3) 下载 + sha256 比对（`get ... --dest .\tmp_dl`）

```
> python tgshelf.py get tgshelf_test_5mb_tgshelf_test_20261120.bin --dest .\tmp_dl --chat me
下载 [154] tgshelf_test_5mb_tgshelf_test_20261120.bin  5.00 MB → ...\tmp_dl\...
  用时 25.9s  平均 198.00 KB/s
  大小 5.00 MB（远端 5.00 MB）一致
  sha256 9fa2c2354e9852ff0097fe2fe8bdc5ed529cc608af0e47cf295f381d1ca15bf7
exit=0

> Get-FileHash .\tgshelf_test_5mb_tgshelf_test_20261120.bin -Algorithm SHA256
9fa2c2354e9852ff0097fe2fe8bdc5ed529cc608af0e47cf295f381d1ca15bf7   ← 本地原文件
> Get-FileHash .\tmp_dl\tgshelf_test_5mb_tgshelf_test_20261120.bin -Algorithm SHA256
9fa2c2354e9852ff0097fe2fe8bdc5ed529cc608af0e47cf295f381d1ca15bf7   ← 下载回来的
```

**sha256 三者一致。** 1 MB 文本同样验过：`d9c210df48121ae23fdba4fb5ba7b4f9bc7d5969b3ed1ce1f4b14c3f4f56ec87`，
本地与下载一致；并且用 `get 155`（按 msg_id）也走了同一条路径。

### 4) GUI

selftest（只建界面、打印控件清单、不进 mainloop）：

```
> python tgshelf.py gui --selftest
控件清单（17 个）：
  Tk
    TFrame
      TButton 上传文件
      TButton 上传文件夹
      TButton 刷新
      TLabel chat: me
      TLabel
    TPanedwindow
      TFrame
        Treeview
        TScrollbar
      TFrame
        Treeview
        TScrollbar
    TFrame
      TLabel 就绪
      TProgressbar
chat=me  dest=%USERPROFILE%\Downloads\tgshelf
gui selftest ok
```

真起窗口（3 秒后自动关，证明 Tk 主循环与 telethon 后台 loop 不打架）：

```
> python tgshelf.py gui --autoclose 3
gui ok
exit=0  wall=3.3s
```

再来一次 5 秒（这次让刷新真的跑完，检查界面里真的有数据）：

```
> python tgshelf.py gui --autoclose 5
dirs=4 rows=4 count_label='4 个文件 / 6.06 MB' status='就绪'
gui ok
exit=0
```

`dirs=4` = 全部文件 + `(root)` + `测试` + `测试/子目录`；`rows=4` = 4 个文件行。

### 5) 代理断开时的报错

端口不通（模拟 Clash 没开）：

```
> python tgshelf.py --proxy socks5://127.0.0.1:9999 ls --chat me
代理不通：socks5://127.0.0.1:9999（127.0.0.1:9999 没有监听）。
  tgshelf 走的是 Windows 系统代理设置。逐条排查：
    1) Clash / V2Ray 打开了吗？托盘图标在不在？端口是不是 7897？
    2) 换个端口试：set TG_PROXY=socks5://127.0.0.1:1080  （设完重开终端）
    3) 本机能直连 Telegram 时：tgshelf ... --no-proxy
exit=1   （立刻返回，不等超时）
```

端口在监听但线路不通（直连 Telegram）：

```
> python tgshelf.py --no-proxy ls --chat me
连不上 Telegram：TimeoutError:
  代理是 （无，直连）。
  - 若是代理刚断：去把 Clash 打开，或 set TG_PROXY=... 换一个
  - 若代理正常但一直超时：线路被墙/被限速，换节点再试
  - 已是直连模式；Telegram 直连在国内多半不通，回去用代理（去掉 --no-proxy）
exit=1  wall=30.6s
```

两种失败都给得出「下一步干什么」，不会甩 traceback。

---

### 6) 500 MB 压测（2026-11-20 晚，并行分片上传；`--chat me`）

生成（分块写，不一次吃内存）：`python tools/mktest.py --size-mb 500 --name bench_500mb.bin --out tmp_bench_src`

```
python tgshelf.py put tmp_bench_src\bench_500mb.bin --chat me --dir _tgshelf_bench --workers 16
  完成 500.00 MB  用时 1554.1s  平均 329.44 KB/s  msg_id=170
  parts=1000 × 512 KB  并发 16 路 × 1 连接  传输 1553.8s（329.51 KB/s）  建消息 0.31s
```

```
python tgshelf.py get bench_500mb.bin --dest .\tmp_bench --chat me
  用时 2005.5s  平均 255.30 KB/s
  大小 500.00 MB（远端 500.00 MB）一致
  sha256 1cdd60d6c0531ff1e73119b9de3c87e508e449d1a276b9afbde4bff92d8724cb
```

| 项 | 结果 |
|---|---|
| 500 MB 上传总耗时 | **1554.1 s（25 分 54 秒）** |
| 上传平均速度 | **329.44 KB/s**（传输段 329.51，建消息 0.31 s） |
| 上传峰值速度 | 进度条末段滚动窗口最高 **3.97 MB/s**（起步 burst，不是全程）；稳定段 300–345 KB/s |
| 500 MB 下载 | 2005.5 s（33 分 25 秒），平均 **255.30 KB/s** |
| sha256 一致？ | **一致**（`1cdd60d6…724cb`，源文件与下载文件同值） |
| 判据 A（≥ 2 MB/s） | **没达标：329 KB/s，差约 6 倍**。原因见 §3「为什么慢」——到 DC5 的路径限速 |
| 1 GB | **没跑**：判据条件（500 MB 达标）不成立；按 329 KB/s 推算 1 GB ≈ 52 分钟 |
| 并发最优值 | 20 MB：4 路 0.41 / 8 路 0.31 / 16 路 0.32 MB/s；50 MB @ 4 路 307.94 KB/s；500 MB @ 16 路 329.51 KB/s ⇒ **4–16 路差别 <10%**，受路径上限支配 |
| 小文件回归 | 5 MB 上传 **14.8 s / 345 KB/s**（改前 21.2 s / 242 KB/s，快 30%）；下载 sha256 `9fa2c235…15bf7` 一致 |

清理：`python tools/rmbench.py --chat me --yes` 删掉 **msg_id 168、169、170、171**，
再按 id 删了 **172**（5 MB 回归用的那条）。删完 `ls --chat me` 复查仍是原来那 4 个文件 / 6.06 MB；
`tmp_bench`、`tmp_bench_src`、`tmp_dl2` 都已删除，仓库里没有残留。

未达标要换线路才能解决——不是改代码：本机直连 Telegram 的 443/80/5222 全 timeout，
同一条代理跑 Cloudflare 有 3.75 MB/s 上行，说明代理本身没问题，是「代理出口 → DC5」这段的质量差。
注意：它**不是硬限死**——2026-11-20 12:3x 复测同一条链路波动到 **1.39 MB/s**（区间 0.31–1.39）。所以并发、续传都有意义，只是别指望稳定跑满。

## 7. 已知缺口 / 下一步

- ~~没有交互式登录~~ → **已补**（2026-11-20 晚）：`login` 子命令 + GUI「登录」按钮，手机号/验证码/2FA 全流程，
  `login --check` 只验 session。新机器不再需要从 cold-vault 复制 session。
- ~~不能打包成 exe~~ → **已补**：`tgshelf.spec`（PyInstaller onedir）+ `tools/package.ps1`，
  产物 `C:\All\Software\TgShelf\TG网盘.exe`（8.96 MB，整目录 52.6 MB），开始菜单快捷方式三项已读回。
- **话题只能建在 `bucket.json` 里写的那些**：新建话题得手动在 Telegram 里建，再把 id 补进 json；
  没有 `mkdir` 命令（Telegram 的 topic 创建接口在主流程外，暂不接）。
- 没有重命名/删除/打标签，也没有按大小/日期筛选。
- **上传已经改成分片并发**（`SaveBigFilePartRequest` + `InputFileBig`，见 §3「为什么慢」），
  但本机实测吞吐被「到 DC5 的路径」卡在 0.3–0.4 MB/s，并发加不上去——这一段要换线路才解决。
- `get`（下载）仍是单连接顺序取块；实测同样被卡在 0.25–0.33 MB/s，
  多连接/多路下载（`GetFileRequest` 并发）实测没有收益，所以没做。
- GUI 没有拖拽（tkinter 拖拽要 `tkinterdnd2`，属于第三方依赖，按约定不装）。

自己重跑自测：

```bat
python tools\mktest.py --size-mb 500 --name bench_500mb.bin --out tmp_bench_src
python tools\bench.py                                   :: RTT / 单 part / part_size / 并发 / 多连接扫描
python tgshelf.py put tmp_bench_src\bench_500mb.bin --chat me --dir _tgshelf_bench --workers 4
python tgshelf.py get bench_500mb.bin --dest .\tmp_bench --chat me
python tgshelf.py ls --chat me
python tgshelf.py gui --selftest
```

---

## 8. 打包成 exe（onedir）与安装

```bat
REM 1) 打包（产物 dist\TG网盘\TG网盘.exe + _internal\）
python -m PyInstaller --noconfirm --clean tgshelf.spec

REM 2) 复制到正式位置 + 建开始菜单快捷方式 + 读回三项
powershell -ExecutionPolicy Bypass -File tools\package.ps1          :: 只部署
powershell -ExecutionPolicy Bypass -File tools\package.ps1 -Build   :: 重新打包再部署
```

- **onedir，不用 onefile**：onefile 每次启动要把 ~30 MB 解压到 `%TEMP%`，双击要等几秒，杀软也更敏感
  （「拾卷」踩过这个坑）。onedir 只是多一个 `_internal\` 目录，**整个目录一起搬**就行。
- **排除**：`pytest` / `_pytest` / `tests` / `tools` / `numpy` / `pandas` / `matplotlib` / `scipy` / `docx` / `openpyxl` …（见 `tgshelf.spec`）。
- **配置与 session 放在 exe 旁边**，不在 `_internal` 里：`tgshelf.py` 的 `app_root()` 在打包后按
  `sys.executable` 定位，所以 `bucket.json`、`state\tg.session` 就和 `TG网盘.exe` 同级。
- 正式位置：`C:\All\Software\TgShelf\`（**ASCII 目录**，不在 `C:\All\Work` 那棵带 Low Mandatory Level 的树里，
  否则双击白屏）。项目目录里只留源码 + `dist\`/`build\` 备份。
- 快捷方式：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\TG网盘.lnk`，
  `TargetPath`=`C:\All\Software\TgShelf\TG网盘.exe`、`WorkingDirectory`=`C:\All\Software\TgShelf`、
  `IconLocation`=`"C:\All\Software\TgShelf\TG网盘.exe,0"`（图标由 `tools\mkicon.py` 生成进 exe）。
- `TG网盘.exe` 是**控制台子程序**（这样 `TG网盘.exe login --check` 才有输出），**但黑框看不见**：
  runtime hook `hide_console.py` 在解释器启动前就把控制台窗口 `ShowWindow(hwnd, SW_HIDE)` 藏掉
  （必须是 hook——写在 `main()` 里会先闪一帧）。钩子里还查 `GetConsoleProcessList`：
  只有在控制台「只挂着自己」时才藏，从 cmd/PowerShell 里跑时不动人家的终端窗口。
  验收：双击后 `ConsoleWindowClass` 可见窗口数 = 0，而进程仍持有控制台（`GetConsoleWindow() != 0`）。
  `--check` 的结果会同时写进 `logs\check.txt`（带时间戳）。

### 单元测试

```bat
python -m pytest -q
```

118 条，离线可跑（不连网、不发消息、不碰真 session）：目录/caption、分片长度、并发档位、代理解析、
手机号规整、会话路径、`bucket.json` 默认生成、凭据缺失提示、登录流程「先问手机号再联网」的顺序、
参数解析（含「不带参数默认开 GUI」）、分组/取值、续传进度文件。
`dist\` 和 `build\` 已进 `.gitignore`，打包产物不进 git。
