# QA — 为什么会这样（每条都带实测证据；推断都标了「推断」）

## Q1　「网盘的事情…我就是收不到」——验证码到底发了没有？

**发了，而且 Telegram 收下了。** 2026-11-24 19:16 用 `api_id=32977514` 对 `+8618950953951` 实测
`client.send_code_request()`（临时 session，不碰用户 session）：

```
type=SentCodeTypeApp   next_type=None   timeout=None   phone_code_hash=ab719b2876f3
```

`SentCodeTypeApp` = 码只投到**已登录该账号的客户端**里的「Telegram」官方服务号对话；
`next_type=None` = **连短信/电话兜底都不给**。所以：等短信永远不会来，这不是我们发失败。

**那为什么连官号对话里也没有？** 因为那一刻磁盘上的 `auth_key` 已被 Telegram 注销（见 Q2），
那个「接收端」本身已经不在登录态 —— 码投给了没有接收者的对话。

**代码这侧以前确实骗过人**：`on_send_code()` 的失败分支只改界面文字、**不写日志**，
`is_user_authorized()` 又把真实原因（key 被注销）吞成一句 `False`。所以用户问「你到底怎么发的」时
拿不出任何证据。现在：发送结果写 `logs\login.txt`，`--check` / 启动校验写 `logs\check.txt`，
并把 Telegram 原始错误码翻成人话一起显示（`AuthKeyUnregisteredError` → 「这个 auth_key 已被
Telegram 注销…只能重登一次」）。

## Q2　「登录态一天登录一次」——为什么存不住？

**不是存不住，是被服务端注销了。** 19:15 用真 session 跑 `login --check` → `is_user_authorized=False`；
直接 `GetUsersRequest(InputUserSelf)` → **`AuthKeyUnregisteredError: The key is not registered in the
system`**（19:16:29 第二次复现）。本地文件是完好的：28672 B、`dc_id=5`、`auth_key` 256 字节非空。

`AuthKeyUnregistered` 只有两种情况：别的设备点了「终止会话」，或**同一个 auth_key 在两处被使用**
（Telegram 会直接把它作废）。2026-11-23 已把三处副本各自改名（`.bak-*`，不删），但
`C:\All\Software` 下还留着 5 个 `TgShelf.bak-*` 安装目录，**每个目录里都躺着一份 tg.session**。
【推断】其中任意一个旧 exe 被双击过一次，就是同一 key 的第二处使用 → 作废 → 用户第二天又要登。

**根治做法（已上线）**：
1. `state` 从「exe 旁边」搬到 `%LOCALAPPDATA%\tgshelf\state`（唯一、可写、与安装位置解耦）；
   老位置的 session 首次启动自动迁移，老文件不删。
2. `%LOCALAPPDATA%\tgshelf\state\.instance.lock` 文件锁：**第二个进程直接退出**（退出码 3），
   杜绝同机并发用同一 key。
3. 启动先校验：有效就直接进主界面不弹登录；无效就在状态栏写清 Telegram 原文。

## Q3　session 到底放在哪？

`%LOCALAPPDATA%\tgshelf\state\tg.session`（Telethon 的 SQLite 文件）。
exe 目录下的 `state\` 只作为**老位置**参与一次性迁移，之后不再使用。
**不要**再从 cold-vault / 旧备份目录拷 `tg.session`：每处各自 `login` 一次。

## Q4　第二个窗口为什么打不开？

设计如此（新）。两个进程用同一个 auth_key，Telegram 会判重复并作废登录态 —— 那正是「一天登录一次」的
成因之一。现在第二个实例会弹一句「已经有一个 TG网盘 在跑（PID xxxx）…先关掉那个窗口再来」，
写 `logs\instance.txt`，退出码 3。

## Q5　扫码怎么走（不依赖验证码）

1. 打开「登录」面板 → 点「扫码登录」（面板上出现二维码，60 秒过期自动换新）。
2. 手机 Telegram →「设置 → 设备 → 扫描二维码」扫面板上的码；
   或点面板「复制登录链接」，把 `tg://login?token=…` 发到手机自己点开。
3. 手机点「确认」→ 面板自动收掉，列表自动刷新。

2026-11-24 19:17 实测令牌生成正常：`tg://login?token=AQJVcwVrT-P3JAbCHXDRMxvhd8hmUgFBCmycoDsQJkG28w`。

## Q6　为什么不用 `force_sms`？

Telethon 的 `send_code_request(phone, force_sms=True)` 只在 `next_type` 允许时才可能改投短信；
本次实测 `next_type=None`，Telegram 不接受指定渠道。+86 号段的风控也不在我们手里。
所以「等短信」这条路在服务端就被关掉了 —— 界面现在会直接说这句，而不是让用户干等 45 秒。

## Q7　同步文件夹（备份）：能做还是不能做？

**结论：单向备份能做；双向同步不做。**（2026-11-24，只评估不实现，全文 `docs/同步文件夹评估.md`）

硬事实（都带出处）：
- 单文件上限 **2 GB / Premium 4 GB**；单片 **512 KB**、`part_size` 必须整除 512KB（`core.telegram.org/api/files`；
  [faq_premium](https://telegram.org/faq_premium)「4 GB File Uploads」）；账号**没有**总量配额。
- 非 Premium 上传/下载会被限速并回 **`FLOOD_PREMIUM_WAIT_X`**，官方注明「上传了几十 GB 以上才会碰到」；
  通用限流是 **`FLOOD_WAIT_X`**。
- **改文件名 = 整体重传**：官方「Editing uploaded files」写明改任何 `DocumentAttribute`（含文件名）必须重新上传整个文件。
- 目录/版本/文件级变更/保真 mtime **在 TG 侧都不存在**；删除**不可恢复**、没有回收站。

所以：双向同步需要的四个语义（目录、版本、变更事件、mtime）全得靠 caption 模拟，而「改名」在服务端就是重传 ——
双向会放大成「改名→重传→另一侧当成新文件→再传回」。单向备份最坏只是多传一次，不会丢数据；
成本约 700–900 行 + 一张 sqlite 清单表（复用现有 `upload_file_auto` / 分卷 / 续传）。

本机实测（不是感觉）：列 141 个文件（全量 `fetch_entries`）≈ **5.0 s**；单文件下载 ≈ **483 KB/s**
（`logs/web-exe.txt` 21:57:03、`out/ui-20261124/gui-02-transfers.png`）。⇒ 备份可行，但别指望网盘级带宽。

