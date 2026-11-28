# LOG — TG网盘（TgShelf）

> 只追加、不重写历史。每条三行内：时间 / 动了什么 / 证据。

## 2026-11-23 12:05 — 登录验证码「收不到」：不是短信没发，是码走 App 内

- **现象**：用户填 +86 189…、api_id 32977514（api_hash 走 HKCU\Environment），点「发送验证码并登录」→ 界面提示已发，手机没收到任何短信。
- **占用排查（结论：没有第二个占用者）**：`state\tg.session` 28672 B / mtime 10:06:40，能被独占打开（`[System.IO.File]::Open(...,'ReadWrite','None')` 成功）、无 `tg.session-journal`；`Get-CimInstance Win32_Process` 中无任何 `TG网盘.exe`/TgShelf 进程。→ 诊断文案里「文件被另一个程序占着」这条在本机不成立。
- **真因**：`tgshelf.py` 的 `do_login()` 只调 `client.send_code_request(phone)`（改前 :710，改后 :741），既不传 `force_sms=True` 也不看返回的 `sent.type`。Telegram 对「该号码已在某设备登过」默认回 `SentCodeTypeApp` —— 验证码推到手机 Telegram 里官方「Telegram」服务号的聊天，**短信永远不会来**；GUI 却只说「正在给 … 发验证码…/已发」，把用户引到「等短信」上。
- **改动（只动显示层，登录流程一行未改）**：
  - 新增 `CODE_TYPE_TEXT` + `code_channel_text(sent)`（`tgshelf.py:899` 起）：`SentCodeTypeApp/Sms/SmsPhrase/Call/FlashCall/MissedCall/FragmentSms/FirebaseSms/EmailCode/SetUpEmailRequired` → 人话 + `timeout` 秒数；type 缺失时如实说「未知渠道」，不再假装已发。
  - 新增 `LoginIo.notice()`（默认转 `info()`）与 `LoginPanelIo.notice()` → 走主线程写「登录状态」框；`LoginPanel.set_code_channel()` 逐行替换，重复发送只留最新一条（hint 行会被「验证码（Telegram 里刚收到的）：」立刻覆盖，只靠 hint 等于没说）。
  - `do_login()` 里发码成功后立刻 `io.notice("验证码渠道：%s" % code_channel_text(sent))`。
- **生效验证**：`python -m PyInstaller --noconfirm --clean tgshelf.spec` → 12:04:06 原地覆盖 `C:\All\Software\TgShelf\TG网盘.exe`（源码 mtime 12:03:14，exe 晚于源码；旧版备份 `C:\All\Software\TgShelf\backup\TG网盘-20261121-1613.exe`，`_internal` robocopy /MIR 同步）；`TG网盘.exe --help` 正常；从新 exe 主脚本字节码里读回常量 `'验证码渠道：%s'` 与 App 文案 → 新代码确在发布包里。单测：4 种 type 映射符合预期、重复 notice 只保留一条。
- **发码次数**：全程 0 次（未触发 flood wait）。最近一次写入 session 是 10:06:40，距今 > 1 小时，远超 5 分钟窗口。
- **给用户的一句话**：打开手机 Telegram → 官方「Telegram」服务号 → 那条登录码（60 秒内），没有就在面板上再点一次发送并看「登录状态」框里的「验证码渠道」。

## 2026-11-23 12:35 — 加「扫码登录」：验证码走 App 内、短信不兜底，扫码是唯一不看码的路
- **改了什么**：`tgshelf.py` 新增 `qr_matrix()`（qrcode → 黑白矩阵）与 `do_qr_login()`（`client.qr_login()` → 每 60 秒 `qr.recreate()` 换码 → `qr.wait()` 不抛 TimeoutError 即成功 → `client.session.save()`，2FA 走 `SessionPasswordNeededError` + 复用面板密码框）；`LoginPanel` 加「扫码登录」按钮 + 默认隐藏的二维码区（`tk.Canvas` 按矩阵画方块，显示/隐藏都调 `fit_window` 重算窗口）。
- **为什么**：`send_code_request` 实测回 `SentCodeTypeApp`、`next_type=None`，手机 App 内也不给新码 ⇒ 验证码 / 短信两条都断，扫码不经过码。
- **判据**：`python tools\qr_smoke.py` → 二维码 29×29 模块、Canvas 433 个方块、显示时 geometry 580x774（底边 794 ≤ 工作区底边 834）；`python -m PyInstaller --noconfirm --clean tgshelf.spec` 后 12:25:51 原地覆盖 `C:\All\Software\TgShelf\TG网盘.exe`（旧版备份 `backup\TG网盘-20261123-1204.exe`），`_internal` 同步；`python tools\verify_exe_const.py` 从新 exe 的 tgshelf 字节码读回 11 处含「扫码登录」的常量、`qr_matrix`/`do_qr_login`/`LoginPanel.qr_paint` 都在、`qrcode` 在 PYZ 内；`--help` 退出 0；无 `TG网盘.exe` 残留进程（覆盖前那个 PID 28752 旧进程已先停）。
- **未验证**：真实扫码（要用户手机，不代扫）；2FA 分支只走了代码路径，没实测。
- **给用户的一句话**：开始菜单「TG网盘」→ 点「扫码登录」→ 手机 Telegram 设置→设备→扫码登录→扫窗口里的码。

## 2026-11-23 19:0x — 三个真问题（列表看不到文件 / 登录后要手动关 / 验证码要好用）

- **问题 1｜会话 id 被当 PeerUser 查**：`resolve_entity()` 改成固定三步 —— ① `get_entity(裸 id)`（缓存命中就打中）→ ② `warm_dialogs()` 把 access_hash 灌进 session 再查 → ③ `PeerChannel(裸 id)` 显式重试；都不成才抛人话错误。新增 `chat_id_canon()`（内部统一**裸 channel id**，`-1004451716465` 自动归一）与 `entity_error_text()`（把 Telethon 原文翻成能照做的中文）。**任何路径都不拿 PeerUser 兜底**。
- **判据（真机）**：`C:\All\Software\TgShelf\TG网盘.exe ls --json` 连跑两次 → `count=141`、`total_size` 一致；首跑日志有一条「解析会话 4451716465（cache 步）失败…」，随后 dialogs 步成功；二跑**无任何失败行**（access_hash 已进 session）。
- **问题 2｜登录成功自动收面板**：新增 `LoginPanel.hide_after_login()`（`frm_qr.grid_remove()` → `win.withdraw()` → 150 ms 后 destroy → 主窗 `deiconify/lift`）；`done()` 顺序改为「状态栏 `已登录 · 冰（尾号 3951）`（`me_badge()`）→ `on_refresh()` → 收面板」。
- **问题 3｜验证码路径常驻 + 一键切扫码**：面板新增「验证码渠道」常驻行（`var_channel`，随 `set_code_channel()` 更新）；扫码按钮改名为 **「改用二维码登录」**（`QR_BTN_TEXT`）；等码 `CODE_NUDGE_SECONDS = 45` 秒没提交由 `_nudge_qr()` 提示切扫码并高亮按钮。手动输入码 / 两步验证密码路径**原样保留**。
- **发布**：`python -m PyInstaller --noconfirm --clean tgshelf.spec` → `C:\All\Software\TgShelf\TG网盘.exe` **19:01:15 原地覆盖**（9,663,700 B；旧版备份 `backup\TG网盘-20261123-1855.exe`），`_internal` robocopy /MIR（1628 文件）；`--help` 退出码 **0**；`gui --selftest --autoclose 2` → `logs\selftest.txt` 19:02:10 `RESULT: OK`（底边 678 ≤ 工作区 834）；无残留进程。`python -m pytest tests -q` → **214 passed**。
- **事故与恢复（留档）**：18:29 我用 pwsh `Get-Content -Raw` + `Set-Content` 回写 `tgshelf.py`，PowerShell 按 cp936 读 UTF-8 ⇒ 中文全毁，二次抢救又丢字。恢复：以 `__pycache__\tgshelf.cpython-311.pyc`（12:24:39，与 12:25 那份 exe 同版本）为准 + 会话事件语料逐行回填 768 行，余 23 行手工重写，再用 pyc `co_consts` 逐函数比对字符串常量把差异修平。**代价**：少量注释/文档串是重写而非原文（语义一致）。损坏件留 `tgshelf.py.corrupt-20261123-1830`。**教训：含中文的源码一律用 read/edit/write，不许用 pwsh 回写。**
- **登录态为什么掉（结论：是复用/复制，不是服务端回收）**：同一账号 auth_key 在磁盘上有三份 —— `cold-vault\state\tg.session`（11-20 21:42，28672 B）、`tgshelf\state\tg.session`（11-21 16:18，28672 B）、`C:\All\Software\TgShelf\state\tg.session`（11-23 18:29，28672 B）；`cold-vault\scripts\tg_upload.py` 里 `SESSION = STATE / "tg"` 用的是自己那份。同尺寸 = 同一个 auth_key 被复制到多处。**修法：各自只用自己的 state\tg.session，禁止互相拷贝**；`C:\All\Software\TgShelf\state` 为唯一权威，cold-vault 要上传就调 TgShelf 的 exe。

## 2026-11-23 19:1x — 按「三处共用 auth_key」动手收口（改名保留 + 防复制检查）

- **三处现状（只读，sha256 前 8 / mtime）**：`cold-vault\state\tg.session` = `7C03AE93` / 2026-11-20 21:42:55；`TgShelf\state\tg.session`（项目目录）= `2A4E646F` / 2026-11-21 16:18:19；`C:\All\Software\TgShelf\state\tg.session`（运行位置，用户 12:2x 扫码登的就是它）= `947EEF18` / 2026-11-23 19:02:34。三份各 28672 B、**sha256 互不相同**（历史同源，各自刷新后字节不同），但仍是同一账号的 auth_key 被三处独立使用。
- **处置（一个都没删）**：cold-vault 那份 → `tg.session.bak-coldvault-20261123`，同目录留 `README-别拷.md`（写明作废、要独立 `login` 一次、不许再拷）；项目目录那份 → `tg.session.bak-copied-20261123`；`C:\All\Software\TgShelf\state\tg.session` **原样保留**为唯一生效版。
- **代码收口**：`cold-vault\scripts\tg_upload.py` 新增 `session_file()` / `ensure_session()`（`:162` 起；`up/verify/down/found/spot` 五个入口各调一次，`login/probe` 不调）；session 不在就地喊停并指向 `python scripts/tg_upload.py login`，**不再有任何从别处复制的路径**。`tgshelf.py` 新增防复制检查 `check_session_copies()` / `report_session_copies()`（`:216` 起，`SESSION_WATCH_PATHS` 已知三处 + 从程序目录向上扫 `*/state/tg.session`），启动时 `main()`（`:4799`）与 GUI `bootstrap()` 各跑一次：命中同源**只写 `logs\session-copies.txt` + 状态栏追加一句**「检测到 session 与 <路径> 同源，建议各自独立登录」，不删文件、不拦启动；同时把三处「从别处复制 session」的旧提示改成「自己登录一次」。
- **验证**：`python -m py_compile` OK、乱码抽查（四组 GBK 误读字符，见 `~/.dsh/AGENTS.md` §12）全清；`pytest tests -q` → **214 passed**；`--help` 退出 0；`tgshelf.py gui --selftest --autoclose 2` 在**源码目录** FAIL（登录面板项：那里 tg.session 已改名，诊断变「从没登录过」）而在**打包目录**通过 → 证明 FAIL 是文件搬家所致、不是代码问题；防复制函数用 `%TEMP%` 临时副本实测能报出同源（验证后已清理，现场未留副本）。
- **发布**：`python -m PyInstaller --noconfirm --clean tgshelf.spec` → `C:\All\Software\TgShelf\TG网盘.exe` **19:08:51 原地覆盖**（9,666,087 B；旧版备份 `backup\TG网盘-20261123-1919.exe`，旧 `_internal` 整目录移到 `backup\_internal-20261123-1919`）；打包目录 `gui --selftest --autoclose 2` → `RESULT: OK`、`--help` 退出 0、覆盖前无 `TG网盘.exe` 残留进程。
- **仍未确定**：① 三份 sha256 不同是「各自刷新过」还是「其中一份已被顶掉」无法从文件本身区分 —— 要结论只能各连一次看 `is_user_authorized`；② cold-vault 现在没有可用 session，需要用户单独登录一次（不代登）。

## 2026-11-23 19:2x — 退出登录没清干净（bug）+ 登录入口加「使用 Telegram 登录（手机确认）」

- **现象（用户截图）**：点「退出登录」后左侧分类栏仍在、顶部还写着「141 个文件 / 86.68 GB」，状态栏「已退出登录（session 备份为 tg.session.bak-20261123-192025）」。
- **根因**：`_logout_work()` 的 `done()`（改前 `:4409`）只做 `self.entries = []` + `render_tree()` + `apply_login_state(None)`，**从不碰 `lbl_count`（N 个文件 / 大小）与 `lbl_chat`（会话名）**；左侧话题虽然按空 entries 重算，但用户看到的是整列仍挂着上一个会话的分类。之前用「文件列表」一项判断是否清干净，漏了另外三处。
- **修法（只动 GUI 收尾，登录/备份逻辑一行未改）**：
  - 新增 `GuiApp.reset_after_logout()`（`tgshelf.py:4569`）：`entries/groups/current_topic/matched/scope_total/entity` 归零 → 清 `tree_files` → 清 `tree_dirs` 并只留一行占位「（未登录 — 点「登录」或「使用 Telegram 登录（手机确认）」）」→ 清 `lbl_match` / `lbl_count` / `lbl_chat` / `lbl_me` → 清搜索框、队列、进度条、禁用「下载」→ `apply_login_state(None)` 让「登录」按钮回来 → 状态栏 `logged_out_status_text()`（`:2430`）=「未登录 —— 已退出登录；session 已备份为 …」。
  - `_logout_work.done()`（`:4643`）改为调它，并把读回的控件快照写 `logs\tgshelf.log`（备份名只进状态栏，不进任何计数）。
  - 断言函数 `logged_out_problems()`（`:2436`）：文件列表必须 0 行、左侧只能 1 行且不含数字且以「（未登录」开头、三个标签必须空、搜索框空、状态含「未登录」与「已备份为」、「登录」按钮必须回来。`gui --selftest` 新增第 8 项（`:4831` 起）：先造「上一次的数据」（rows=3 / dirs=9 / 命中 3 共 3 / 3 个文件 600 B / chat='tgshelf (group 1234567890)'），再调 `reset_after_logout()` 断言 → **PASS**。
- **登录入口（新）**：面板两组并列——「验证码登录」（发送验证码并登录 / 提交，行为未改）与**「使用 Telegram 登录（手机确认）」**（`btn_qr` 改名「扫码登录」`QR_BTN_TEXT` `:3135` + 「复制登录链接」`LoginPanel.on_copy_link` `:3691` + 「打开链接」`on_open_link` `:3704`）。深链 = `tg_login_deeplink()`（`:2422`）把 `qr.url` 规约成 `tg://login?token=<qr.token>`，手机在 Telegram 里打开即等于扫码；「打开链接」先 `os.startfile`（`tg://` 处理器）→ `webbrowser` → 都不成就只复制，不弹错。**原理常驻面板**（`TG_LOGIN_GROUP_WHY`）：Telegram 没有能给第三方桌面客户端发放会话的 OAuth / Login Widget，那个只能拿 id 与名字、拿不到能上传文件的 MTProto 会话，所以「用 Telegram 登录」的正确形态就是手机确认。本机装了 Telegram Desktop（`%APPDATA%\Telegram Desktop\tdata`）时只加一行提示「不读取它的数据」（`tg_desktop_detected()` `:2402`），**不实现导入**。验证码现状写进面板（`TG_CODE_NOTE_TEXT`）：手机 Telegram 已登录同一账号时码发到官方服务号、`next_type=None` 可能不发短信——行为未改。README §2 新增「登录入口：验证码 / 使用 Telegram 登录（手机确认）」一节。
- **验证**：`python -m py_compile` OK；乱码抽查（四组 GBK 误读字符，见 `~/.dsh/AGENTS.md` §12）全清；`pytest tests -q` → **239 passed**（新增 `tests/test_logout_reset.py` 25 条：深链解析 / 文案事实 / 桌面探测打桩 / 退出快照逐项断言）；源码目录与打包目录 `gui --selftest --autoclose 2` 均 `RESULT: OK`（第 7 项「登录入口: PASS」、第 8 项「退出登录清空: PASS」，见 `C:\All\Software\TgShelf\logs\selftest.txt` 19:30:10）。顺带把自检第 6 项的环境依赖修掉：诊断报告首行取决于 session 文件在不在盘上，现改用一次性空探针 session（`state\selftest-probe`，验完即删），源码目录不再因「session 已改名」误报 FAIL。
- **发布**：`python -m PyInstaller --noconfirm --clean tgshelf.spec` → `C:\All\Software\TgShelf\TG网盘.exe` **19:29:40 原地覆盖**（9,675,028 B；旧版备份 `backup\TG网盘-20261123-1929.exe`，旧 `_internal` 整目录移到 `backup\_internal-20261123-1929`，新 `_internal` robocopy /MIR 1628 文件）；`--help` 退出码 **0**；快捷方式三项读回 Target/WorkDir/Icon 均指 `C:\All\Software\TgShelf\TG网盘.exe`，目标文件 mtime 19:29:40（原地覆盖，图钉不用重拖）。
- **仍未确定**：① 真机上点一次「退出登录」看实际观感（自检只覆盖 `reset_after_logout()` 这一层，确认对话框与线程时序没实测）；② 深链在没装 Telegram Desktop 的机器上 `os.startfile` 会失败并走复制兜底，这条兜底路径没真机验；③ 本机 `%APPDATA%\Telegram Desktop\tdata` 不存在，桌面版检测分支（真机上是否显示那行提示）只做了打桩测试。

## 2026-11-24 19:0x–19:3x — 「验证码收不到」+「登录态一天一次」一起查（实测，不再靠推断）

**用户原话**：「还有网盘的事情，我不知道你那个发短信是怎么发的，我就是收不到。就是在 Telegram 这个官号这里，我不知道你怎么搞的，这个东西很难吗？」＋「还有这个登录态，一天登录一次也太蠢了吧？连一天都保存不了吗？这个登录态。」

- **发码这一侧：成功，没有失败。** 用 `api_id=32977514` 对 `+8618950953951` 实测一次 `client.send_code_request()`（2026-11-24 19:16，临时 session，不碰用户 session）：返回 `type=SentCodeTypeApp`、`next_type=None`、`timeout=None`、`phone_code_hash=ab719b2876f3`。⇒ Telegram 收下了请求，但**只把码投进「已登录该账号的客户端」里的官方「Telegram」服务号对话**，且 `next_type=None` = **连短信/电话兜底都不给**。用户等短信，永远等不到；这不是「我们没发出去」。
- **用户「在官号里也看不到」的原因（实测证据）**：磁盘上那份 `auth_key` 已被 Telegram 注销。19:15 用真 session 跑 `login --check` → `is_user_authorized=False`；直接 `GetUsersRequest(InputUserSelf)` → **`AuthKeyUnregisteredError: The key is not registered in the system`**（19:16:29 复现第二次）。key 被服务端删掉 ⇒ 那个「接收端」本身已不在登录态，码投到没有接收者的对话里，用户自然在自己的 Telegram 里也看不到。
- **「一天登录一次」的真因**：不是「读不到 session」，是**服务端把 auth_key 注销了**（原文 `AuthKeyUnregisteredError`），本地文件完好（28672 B、`dc_id=5`、`auth_key` 256 字节非空）。旧定位（2026-11-23）是「同一个 auth_key 三处复制」；今天全盘只剩**一份活的**（`C:\All\Software\TgShelf\state\tg.session`）+ 7 份改名副本（`C:\All\Software` 下 5 个 `TgShelf.bak-*` 各带一份、项目 `state\tg.session.bak-copied-20261123`、cold-vault `tg.session.bak-coldvault-20261123`）。**推断**：那些 exe 备份目录里的旧 exe 只要被双击过一次，就是同一 key 的第二处使用，Telegram 会直接作废 —— 这类「同名多入口」不根治，登一次掉一次。
- **改了什么（`tgshelf.py`）**：
  - `:56 state_dir()` — state 固定落 `%LOCALAPPDATA%\tgshelf\state`（可写、唯一、与 exe 路径解耦）；`:110 migrate_state()` — 老 exe 目录的 `tg.session` / `ui_settings.json` / `login_state.json` 一次性搬走，**老文件不删**；`main()` 启动即调。
  - `:138 acquire_single_instance()` / `release_single_instance()` — `%LOCALAPPDATA%\tgshelf\state\.instance.lock` 文件锁，第二个实例直接退出（`cmd_gui` 返回 3，写 `logs\instance.txt`）。
  - `:1103 do_check()` — `is_user_authorized()` 返回 False 时补一次 `GetUsersRequest(InputUserSelf)`，把**原始错误码**带进返回值（`err` / `why`）并写 `logs\check.txt`；`:194 AUTH_ERR_TEXT` / `:208 explain_auth_error()` 把 `AuthKeyUnregistered` / `AuthKeyDuplicated` / `UserDeactivated` 等翻成人话。
  - `:1249 code_channel_text()` — 渠道行补 `next_type` 事实（`next_type=None` → 「别等短信」）。
  - `:955 do_login()` — notice 前缀由「扫码登录：」改为「验证码渠道：」（与面板去重逻辑一致）；`:3279 LoginPanelIo.notice()` — 渠道行**同时写 `logs\login.txt`**，并在「App 内消息」时**立刻**把「码不会发短信 / 去点扫码」写进 hint 并高亮扫码按钮（不再干等 45 秒；45 秒的 `_arm_qr_nudge` 仍在 `wait_input` 里覆盖所有验证码渠道）；`:3720/:3724/:3734 on_send_code()` — 取消 / 凭据缺失 / 失败三个分支全部写 `logs\login.txt`，失败还把错误码翻成人话一起显示（以前只改界面文字、不进日志，这就是用户「不知道你怎么搞的」的直接原因）。
- **扫码路径实测可用**：19:17 新建临时 session 调 `client.qr_login()` → `tg://login?token=AQJVcwVrT-P3JAbCHXDRMxvhd8hmUgFBCmycoDsQJkG28w`，60 秒后到期（`expires=11:21:57 UTC`）；`tg_login_deeplink()` 原样通过。三步走：面板点「扫码登录」→ 手机 Telegram「设置→设备→扫描二维码」扫面板上的码（或点「复制登录链接」把 `tg://login?token=` 发到手机打开）→ 手机点「确认」，面板自动收掉。
- **验证**：`pytest tests -q` → **254 passed**（新增 `tests/test_login_diag.py` 15 条：渠道文案 / 错误码人话 / 诊断行 / state_dir / 迁移两例 / 单实例锁跨进程与重入）；打包目录 `TG网盘.exe gui --selftest --autoclose 2` → `RESULT: OK`；冒烟：实例1 PID **26852** 起来后，实例2 **退出码 3** 且 `logs\instance.txt` 写明「已经有一个 TG网盘 在跑」；`Stop-Process` 后 **残留 0**；两次启动后 `%LOCALAPPDATA%\tgshelf\state\tg.session` 仍只有**一份**。
- **仍未确定**：① 谁把 auth_key 注销的（`terminate all sessions` / 旧 exe 目录里那份同源 key 被启动过 / 账号风控）—— 服务端无审计，本地只到 `AuthKeyUnregisteredError` 这一层，无法再细分；② 「关掉重开两次仍是已登录」只能在用户重登一次之后验（当前 key 已死，验不了）。

## 2026-11-24 22:05 — 界面改成「网盘式」：pywebview + WebView2 原生窗口（tkinter 保留为 `--tk`）

- **用户原话**：「能不能模仿真正网盘的那种界面去设计一下？如果可以的话，最好再加一个备份功能，也就是同步文件夹。但如果依托 TG 的话，是不是不太现实？」→ 本轮**只做界面**，同步文件夹只出评估（`docs/同步文件夹评估.md`）。
- **改了什么**：
  - 新增 `assets/index.html`（骨架：顶栏面包屑/搜索/上传/新建文件夹/视图切换/账号位 + 左导航 + 列表区 + 右侧传输面板 + 状态栏）、`assets/app.css`（网盘配色，grid 卡死三段不靠 flex 高度）、`assets/app.js`（原生 JS，无框架；500ms 轮询快照）。
  - 新增 `tgshelf_web.py`（js_api 层，~1100 行）：`list_view` / `snapshot` / `enqueue_download` / `enqueue_upload` / `cancel_job` / `retry_job` / `star` / `delete_msg` / `set_dir` / `detail` / `copy_link` / `new_folder` / `pick_upload_files` / `pick_upload_dir` / `pick_dest` / `set_view` / `login_start_qr` / `login_start_code` / `login_supply` / `logout` / `probe`；两段式刷新（先 300 条首屏，再全量）。
  - `tgshelf.py`：`cmd_gui` 默认走网盘界面（失败回退 tkinter）；新增 `--tk` / `--web-selftest` / `--demo-job` / `--debug`；`tgshelf.spec` 的 `datas` 加 4 份 assets、`hiddenimports` 加 `tgshelf_web` + `webview.platforms.*` + `clr_loader/pythonnet`。
  - 复用而非重写：列表 `fetch_entries`、下载 `download_entry`、上传 `upload_file_auto`、扫码 `do_qr_login`、校验 `do_check`、偏好 `ui_settings_*`。
  - 「回收站」= 本地删除清单（TG 侧删除不可恢复，界面文案如实说明）；「收藏」= 本地书签（`state/favorites.json`）；「新建文件夹」= forum 群建话题，非论坛群如实拒绝。
  - `tools/shot_web.ps1`：按 PID 找窗口 + `SetProcessDPIAware` + 只截自己 bbox 的验收截图脚本（**必须存成带 BOM 的 UTF-8**，PowerShell 5.1 无 BOM 会按 ANSI 读，中文注释直接把 param 块解析炸掉）。
- **证据**：`pytest tests -q` → **287 passed**（新增 `tests/test_web_api.py` 33 条）；`TG网盘.exe --help` → **退出 0**；`gui --tk --selftest` → **退出 0**（登录态/排序三项 PASS）；`gui --web-selftest web-exe.txt` → `RESULT: OK`，API 行 `entries=141 / version=2 / login=true / dnd_listeners=1`；截图 `out/ui-20261124/gui-01-list.png`（列表，141 个文件 / 86.68 GB）、`gui-02-transfers.png`（传输面板：774.93 MB 下载中 483.53 KB/s 剩 1613s + 取消）；exe 原地覆盖 `C:\All\Software\TgShelf\TG网盘.exe`（10.55 MB，**时间戳 2026/11/24 22:04:21**，旧版目录备份 `C:\All\Software\TgShelf.bak-20261124-220426`）；lnk 三项读回 Target=`C:\All\Software\TgShelf\TG网盘.exe`、WorkingDir=`C:\All\Software\TgShelf`、Icon=`…\TG网盘.exe,0`；冒烟 PID 2708 起来 + 第二个实例**退出码 3**（`logs\instance.txt` 写明已有实例），`Stop-Process` 后**残留 0**。
- **窗口尺寸踩到的坑（已修）**：`win.maximize()` 在窗口 show 之前调会被忽略，连开三次窗口位置逐次 +64（Windows 级联），最后一张图窗口底边 1127 > 屏幕高 1080，压在任务栏上。改成 `_maximize()`：拿 WinForms 原生句柄调 `ShowWindow(SW_MAXIMIZE)`，并且 `loaded` 事件里再来一次。判据：`GetWindowRect` 读回 1600×967 @ (32,32)，底边 **999 ≤ 工作区底边（1080-任务栏）**。
- **仍未确定**：① 拖拽上传只验到「挂上了」（`_dnd_state.num_listeners=1`），没做真人从资源管理器拖一次；② 「暂停」= 中断并按重试重下（下载侧没有断点续传），文案已这么写，但用户可能期待真暂停；③ 图标视图没单独截图（DOM 里 141 张卡片已渲染）。

