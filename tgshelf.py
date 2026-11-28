#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tgshelf —— 把 Telegram 的 Saved Messages 当成网盘用的最小可用版本。

子命令：
    login   [--check] [--phone +86…] [--code 12345] [--password …]
    ls      [--chat CHAT] [--json]
    put     <本地路径> [--chat CHAT] [--dir 照片/2026] [--caption 文本]
    get     <文件名或 msg_id> [--dest 目录] [--chat CHAT]
    share   <msg_id> [--chat CHAT]
    gui     [--chat CHAT] [--selftest] [--autoclose 秒]

依赖：telethon（已装 1.45.0），其余全是标准库。
session：state/tg.session —— 每台机器自己跑一次 `login` 拿到；**不要从别处复制**
         （同一个 auth_key 在两处独立使用会互相顶掉登录态 —— 2026-11-23 掉线的真因）。
凭据：TG_API_ID / TG_API_HASH（环境变量，或注册表 HKCU 的 Environment），去 my.telegram.org 自己申请。
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import math
import os
import random
import re
import shutil
import socket
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

APP_NAME = "tgshelf"


def app_root() -> Path:
    """配置/state 放在「程序旁边」：源码跑 = tgshelf.py 所在目录，打包后 = exe 所在目录。

    PyInstaller 6 的 onedir 里 __file__ 落在 _internal\\ 下，直接用会让 bucket.json 和
    state\\tg.session 藏进 _internal，用户找不到也不好备份，所以这里按 exe 定位。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = app_root()


def state_dir() -> Path:
    """state 固定落在 %LOCALAPPDATA%\\TgShelf\\state：可写、唯一、与 exe 位置无关。

    2026-11-24 改：以前 state 跟着 exe 走（ROOT/state），换一次安装位置 / 每留一个
    备份目录就多一份 tg.session —— C:\\All\\Software 下 5 个 TgShelf.bak-* 里各躺一份，
    任一份被启动就是同一个 auth_key 两处使用，Telegram 会直接把 key 删掉（掉线真因）。
    现在与 exe 解耦；LOCALAPPDATA 是用户数据常规位置，权限正常（不是 Low 完整性目录）。
    """
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME / "state"


STATE = state_dir()
SESSION = STATE / "tg"          # telethon 会自己补上 .session
LEGACY_STATE = ROOT / "state"   # 老位置（迁移用，读一下就搬走）
DEFAULT_DEST = Path.home() / "Downloads" / "TG网盘"   # 下载默认落点（GUI 可在设置区改）
UI_SETTINGS_FILE = STATE / "ui_settings.json"     # GUI 的偏好（下载目录 / 排序 / 是否再确认）
UI_SETTINGS_DEFAULT = {
    "dest": str(DEFAULT_DEST),
    "confirm_download": True,      # 双击 / 下载前弹确认（可勾「本次不再询问」）
    "sort_col": "date",
    "sort_desc": True,
    "last_me": None,               # 上次验证通过的账号，启动时先把 UI 摆对，再异步校正
}
CAPTION_TAG = "[tgshelf]"
DIR_RE = re.compile(r"^\[tgshelf\]\s*dir=(?P<dir>[^\r\n]*)")
GENERAL_TOPIC = 1                # forum 的 General 话题固定是 1
RESUME_DIR = (Path(os.environ.get("LOCALAPPDATA")
                   or (Path.home() / "AppData" / "Local")) / APP_NAME / "resume")
RESUME_KEEP_DAYS = 7             # put --clean 清掉 N 天前的残留
BUCKET_FILE = ROOT / "bucket.json"
BUCKET_LOCAL = ROOT / "bucket.local.json"
GB = 1024 ** 3
LIMIT_FREE = 2 * GB             # 普通账号单文件上限
LIMIT_PREMIUM = 4 * GB          # Premium 单文件上限
# ---- 分卷：大文件自动切片 ----
# 单条消息的硬上限只影响「一次能发多大」，不影响「能存多大」：超过 SPLIT_PIECE 的
# 文件在这里就被切成多卷、每卷一条独立消息，合并与校验全自动，用户只看到「一个文件」。
# SPLIT_PIECE 取 1900 MiB（1.855 GiB），比 2 GB 上限留出约 145 MiB 余量。
SPLIT_PIECE = 1900 * 1024 * 1024
SPLIT_SUFFIX = ".tgshelf"              # 卷名后缀：原名.part01.tgshelf
SPLIT_META_KEY = "split="              # caption 第二行起的机器可读元数据前缀
SPLIT_MIN_PIECE = 32 * 1024 * 1024     # 卷最小粒度（切出比这更小的尾卷就并进上一卷）
SPLIT_STATE_DIR = STATE / "splits"     # 本地组信息（caption 丢了也能兜底）
SPLIT_DL_TMPFMT = ".tgshelf-dl-%s"     # 下载合并用的临时目录名


# --------------------------------------------------------------------------
# state 迁移 + 单实例锁（2026-11-24：解决「一天登录一次」）
# --------------------------------------------------------------------------
STATE_MOVE_FILES = ("tg.session", "tg.session-journal", "ui_settings.json",
                    "login_state.json")


def migrate_state() -> list[str]:
    """老位置（exe 目录 state）里的 session/设置搬到新的固定目录，一次性。

    只搬「新位置还没有」的那几个文件；老目录不删（留作排错证据）。返回提示行。
    """
    notes: list[str] = []
    try:
        if not LEGACY_STATE.is_dir() or LEGACY_STATE.resolve() == STATE.resolve():
            return notes
        STATE.mkdir(parents=True, exist_ok=True)
        for name in STATE_MOVE_FILES:
            src, dst = LEGACY_STATE / name, STATE / name
            if not src.is_file() or dst.exists():
                continue
            try:
                shutil.move(str(src), str(dst))
                notes.append("已把 %s 搬到 %s" % (src, dst))
            except OSError as e:
                notes.append("搬 %s 失败：%s" % (src, e))
    except OSError:
        pass
    return notes


LOCK_FILE = STATE / ".instance.lock"
_LOCK_HANDLE = None          # 进程活着就一直占着，不能是 None 之前被 GC


def acquire_single_instance() -> tuple[bool, str]:
    """保证「同一份 session 只有一个进程在用」。

    两个进程同时用同一个 auth_key，Telegram 会判重复并把 key 删掉（AuthKeyUnregistered），
    用户看到的就是「昨天刚登，今天又要登」。这里用文件锁把第二个实例挡在门外。
    返回 (True, "") 或 (False, 已有实例的说明)。
    """
    global _LOCK_HANDLE
    if _LOCK_HANDLE is not None:
        return True, ""
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        fh = open(LOCK_FILE, "a+", encoding="utf-8")
    except OSError as e:
        return True, "单实例锁不可用（%s），继续启动" % e
    try:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except ImportError:                     # 非 Windows：不锁，不挡
        _LOCK_HANDLE = fh
        return True, ""
    except OSError:
        other = ""
        try:
            other = LOCK_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            pass
        with contextlib.suppress(Exception):
            fh.close()
        return False, ("已经有一个 TG网盘 在跑（PID %s），它正用着 %s。\n"
                       "两个进程抢同一份 session 会被 Telegram 判重复并作废登录态 —— "
                       "先关掉那个窗口再来。" % (other or "未知", SESSION.with_suffix(".session")))
    _LOCK_HANDLE = fh
    with contextlib.suppress(Exception):
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
    return True, ""


def release_single_instance() -> None:
    global _LOCK_HANDLE
    fh, _LOCK_HANDLE = _LOCK_HANDLE, None
    if fh is None:
        return
    with contextlib.suppress(Exception):
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    with contextlib.suppress(Exception):
        fh.close()


# Telegram 的原始错误码翻人话（用户问「为什么又要登录」时，界面直接给这句）
AUTH_ERR_TEXT = {
    "AuthKeyUnregisteredError": "这个 auth_key 已被 Telegram 注销：多半是在别的设备上点了"
                                "「终止会话」，或同一份 session 被两处同时用过 —— 只能重登一次",
    "AuthKeyDuplicatedError": "同一份 session 被两处同时使用，Telegram 已把它作废 —— "
                              "每台机器各自登录一次，别拷 tg.session",
    "AuthKeyPermEmptyError": "auth_key 是空的（文件坏了或被截断）—— 重登一次",
    "UserDeactivatedError": "这个账号已被注销 / 被封禁",
    "UserDeactivatedBanError": "这个账号已被封禁",
    "SessionRevokedError": "会话已被 Telegram 撤销（换了 api_id 或设备）",
    "SessionExpiredError": "会话已过期",
    "PhoneNumberInvalidError": "Telegram 不认这个号码",
}


def explain_auth_error(err: str) -> str:
    """'AuthKeyUnregisteredError: The key is not registered…' → 一句中文人话。"""
    text = str(err or "")
    for name, human in AUTH_ERR_TEXT.items():
        if name in text:
            return "%s（%s）" % (human, text)
    return text or "Telegram 没给出错误码"


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def work_area() -> tuple[int, int, int, int] | None:
    """Windows 工作区（屏幕去掉任务栏）：(left, top, width, height)；拿不到返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        # SPI_GETWORKAREA = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w > 200 and h > 200:
                return rect.left, rect.top, w, h
    except Exception:
        pass
    return None


def fit_window(root, want=(1000, 600), minimum=(760, 420)) -> str:
    """默认窗口适配工作区：装不下就缩，绝不被任务栏盖住。返回一行可打印的度量。"""
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    left, top, wa_w, wa_h = work_area() or (0, 0, sw, sh)
    w = max(320, min(want[0], wa_w - 40))
    h = max(240, min(want[1], wa_h - 60))
    x = left + max(0, (wa_w - w) // 2)
    y = top + max(0, (wa_h - h) // 3)
    geo = "%dx%d+%d+%d" % (w, h, x, y)
    root.geometry(geo)
    root.minsize(min(minimum[0], wa_w - 20), min(minimum[1], wa_h - 40))
    return ("屏幕 %dx%d / 工作区 %dx%d @ %d,%d / geometry %s / 底边 %d ≤ 工作区底边 %d"
            % (sw, sh, wa_w, wa_h, left, top, geo, y + h, top + wa_h))


def has_console() -> bool:
    """当前进程有没有接到控制台窗口。

    windowed 的 exe（PyInstaller console=False）双击和从 cmd 起都**没有**控制台，
    stdout 是 None，所以要靠 logs\\ + 弹框告诉人结果。
    """
    if os.name != "nt":
        return sys.stdout is not None and sys.stdout.isatty()
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except Exception:
        return False


def write_log(name: str, text: str) -> Path | None:
    """把一行结果追加进 exe 旁边的 logs\\<name>，带时间戳。没有 stdout 时这是唯一证据。"""
    try:
        d = ROOT / "logs"
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with p.open("a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (stamp, str(text).rstrip()))
        return p
    except Exception:
        return None


def say(text: str, *, log_name: str = "", title: str = "TG网盘") -> None:
    """先记日志，再按有没有控制台决定 print 还是弹框（两边都不做哑巴）。"""
    text = str(text)
    p = write_log(log_name, text) if log_name else None
    if has_console():
        log(text)
        return
    if p:
        text = "%s\n\n（也记在 %s）" % (text, p)
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(title, text, parent=root)
        root.destroy()
    except Exception:
        pass


def console_probe() -> None:
    """验收用：记下「本进程有没有控制台、那个窗口此刻可见吗」。

    打包后（runtime hook 已把它藏起来）双击启动，`logs\\console.txt` 里应该是
    `hwnd=0x... visible=0` —— 说明是「藏起来」而不是「没有控制台」。
    平时不写（要 `set TGSHELF_CONSOLE_PROBE=1`）。
    """
    if os.environ.get("TGSHELF_CONSOLE_PROBE", "") != "1":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        vis = int(bool(ctypes.windll.user32.IsWindowVisible(hwnd))) if hwnd else -1
        buf = (ctypes.c_uint * 8)()
        attached = ctypes.windll.kernel32.GetConsoleProcessList(buf, 8)
        write_log("console.txt", "hwnd=0x%X visible=%d attached=%d"
                  % (hwnd or 0, vis, attached))
    except Exception as e:
        write_log("console.txt", "probe failed: %s: %s" % (type(e).__name__, e))


def log(msg: str = "") -> None:
    print(msg, flush=True)


def human_size(n: float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} TB"


def human_speed(bps: float) -> str:
    return human_size(bps) + "/s"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# --------------------------------------------------------------------------
# 防复制检查（2026-11-23）
# 同一个 Telegram auth_key 在两处独立使用，任一方登录/刷新都会把另一方顶掉 ——
# 用户看到的就是「登录态莫名其妙掉」。这里只**提示**：不删文件、不拦启动。
# --------------------------------------------------------------------------
SESSION_WATCH_PATHS = (
    Path(r"C:\All\Work\VibeCoding\Softwares&Tools\cold-vault\state\tg.session"),
    Path(r"C:\All\Work\VibeCoding\Softwares&Tools\TgShelf\state\tg.session"),
    Path(r"C:\All\Software\TgShelf\state\tg.session"),
)
_SESSION_COPY_NOTES: list[str] = []


def _session_candidates() -> list[Path]:
    """本机可能存着 tg.session 的地方：已知三处 + 从程序目录向上扫到的同层项目。"""
    out: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        k = os.path.normcase(str(p))
        if k not in seen:
            seen.add(k)
            out.append(p)

    add(STATE / "tg.session")
    for p in SESSION_WATCH_PATHS:
        add(p)
    for up in (ROOT, ROOT.parent, ROOT.parent.parent):
        try:
            for p in sorted(up.glob("*/state/tg.session")):
                add(p)
        except OSError:
            pass
    return out


def check_session_copies(session: Path | None = None) -> list[str]:
    """本程序用的 session 是否与别处的副本同源（sha256 相同）。

    返回提示行；空列表 = 没发现同源副本。**不删任何文件、不阻止运行** ——
    删别人的 session 比掉线更糟，让用户自己决定各自独立登录。
    """
    base = Path(str(session or SESSION))
    mine_path = base if base.suffix.lower() == ".session" else base.with_suffix(".session")
    if not mine_path.is_file():
        return []
    try:
        mine_sha = sha256_file(mine_path)
        mine_size = mine_path.stat().st_size
        mine_key = os.path.normcase(str(mine_path.resolve()))
    except OSError:
        return []
    notes: list[str] = []
    for other in _session_candidates():
        try:
            if os.path.normcase(str(other.resolve())) == mine_key or not other.is_file():
                continue
            if other.stat().st_size != mine_size:
                continue
            if sha256_file(other) == mine_sha:
                notes.append("检测到 session 与 %s 同源，建议各自独立登录" % other)
        except OSError:
            continue
    return notes


def session_copy_notes(*, refresh: bool = False) -> list[str]:
    """启动时算一次并缓存（GUI 与 CLI 共用，不重复算 sha256）。"""
    if refresh or not _SESSION_COPY_NOTES:
        _SESSION_COPY_NOTES[:] = check_session_copies()
    return _SESSION_COPY_NOTES


def report_session_copies(*, log_name: str = "session-copies.txt") -> list[str]:
    """把防复制检查结论落到 logs\\ 里（打包后没有 stdout，日志是唯一证据）。"""
    notes = session_copy_notes()
    for line in notes:
        log("提示：" + line)
        write_log(log_name, line)
    return notes


def _fmt_dt(dt) -> str:
    if not dt:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------
# 凭据（环境变量 → 注册表 HKCU\Environment）
# --------------------------------------------------------------------------
def _reg_env(name: str) -> str:
    """os.environ 拿不到时直接读注册表里的用户环境变量。"""
    try:
        import winreg
    except Exception:
        return ""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in (r"Environment",
                    r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"):
            try:
                with winreg.OpenKey(root, sub) as key:
                    val, _ = winreg.QueryValueEx(key, name)
            except OSError:
                continue
            val = str(val).strip()
            if val:
                return val
    return ""


_CREDS: tuple[int, str] | None = None


def load_creds() -> tuple[int, str]:
    global _CREDS
    if _CREDS:
        return _CREDS
    api_id = os.environ.get("TG_API_ID", "").strip() or _reg_env("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH", "").strip() or _reg_env("TG_API_HASH")
    if not api_id or not api_hash:
        raise SystemExit(
            "缺 TG_API_ID / TG_API_HASH。\n"
            "  去 https://my.telegram.org 建一个 app，然后：\n"
            "    setx TG_API_ID 123456\n"
            '    setx TG_API_HASH "0123456789abcdef0123456789abcdef"\n'
            "  设完要重开一个终端（或注销重登）才生效。"
        )
    _CREDS = (int(api_id), api_hash)
    return _CREDS


# ---- 凭据写回 HKCU\Environment（GUI 里填完立刻能用，不用重开程序）----------
CRED_ID_RE = re.compile(r"^\d{4,12}$")
CRED_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def forget_creds_cache() -> None:
    """清掉进程内缓存：注册表改过、想按新值走时用。"""
    global _CREDS
    _CREDS = None


def creds_problem(api_id, api_hash) -> str:
    """凭据格式问题；'' = 没毛病。api_id 是数字，api_hash 是 32 位十六进制。"""
    a = str(api_id or "").strip()
    h = str(api_hash or "").strip()
    if not a and not h:
        return "api_id / api_hash 都还没填"
    if not a:
        return "缺 api_id（my.telegram.org 上那个 App api_id，纯数字）"
    if not CRED_ID_RE.match(a):
        return "api_id 只能是数字（4–12 位），现在是 %r" % (a,)
    if not h:
        return "缺 api_hash（32 位十六进制）"
    if not CRED_HASH_RE.match(h):
        return "api_hash 应是 32 位十六进制，现在 %d 位" % len(h)
    return ""


def creds_status() -> dict:
    """当前能用的 api_id 从哪来：env / registry / missing。**绝不返回 api_hash。**"""
    api_id = os.environ.get("TG_API_ID", "").strip()
    source = "env" if api_id else ""
    if not api_id:
        api_id = _reg_env("TG_API_ID")
        source = "registry" if api_id else "missing"
    return {"api_id": int(api_id) if api_id.isdigit() else 0,
            "source": source or "missing"}


def _env_set(name: str, value: str) -> None:
    """写用户环境变量（HKCU\\Environment，等于 setx，但没有 1024 字符/立即生效的坑）。"""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(value))


def _broadcast_env_change() -> None:
    """告诉已经开着的程序「环境变量变了」—— 不然别的程序要重开才看得见。"""
    try:
        import ctypes
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 2000, None)
    except Exception:
        pass


def save_creds(api_id, api_hash, *, writer=None, broadcast: bool = True) -> tuple[int, str]:
    """把 api_id / api_hash 写进 HKCU\\Environment，并让**本进程立刻**用上新值。

    writer 可注入（测试用，不碰真注册表）。返回值里带 api_hash —— 调用方不许打进日志。
    """
    bad = creds_problem(api_id, api_hash)
    if bad:
        raise ValueError(bad)
    a = int(str(api_id).strip())
    h = str(api_hash).strip().lower()
    put = writer or _env_set
    put("TG_API_ID", str(a))
    put("TG_API_HASH", h)
    if broadcast:
        _broadcast_env_change()
    os.environ["TG_API_ID"] = str(a)
    os.environ["TG_API_HASH"] = h
    global _CREDS
    _CREDS = (a, h)                 # load_creds() 直接命中，不用重开程序
    return _CREDS


# --------------------------------------------------------------------------
# 代理（复用 cold-vault/scripts/tg_upload.py 的探测思路）
# --------------------------------------------------------------------------
def _windows_system_proxy() -> str | None:
    """Clash / V2Ray 的混合端口既吃 HTTP 也吃 SOCKS5；MTProto 走 socks5 更稳。"""
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enable:
                return None
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except Exception:
        return None
    if not server:
        return None
    server = str(server).strip()
    if "=" in server:
        parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
        server = (parts.get("https") or parts.get("http") or "").strip()
    if not server:
        return None
    return "socks5://" + server


def parse_proxy(raw: str) -> dict:
    if "://" not in raw:
        raw = "socks5://" + raw
    scheme, _, hostport = raw.partition("://")
    scheme = scheme.lower()
    host, _, port = hostport.partition(":")
    ptype = {"socks5": "socks5", "socks5h": "socks5", "socks4": "socks4",
             "http": "http", "https": "http"}.get(scheme, "socks5")
    return {"proxy_type": ptype, "addr": host or "127.0.0.1",
            "port": int(port or 1080), "rdns": True}


def proxy_raw(args=None) -> str:
    if args is not None and getattr(args, "no_proxy", False):
        return ""
    raw = (getattr(args, "proxy", "") if args is not None else "") or ""
    raw = raw.strip() or os.environ.get("TG_PROXY", "").strip()
    if not raw:
        raw = _windows_system_proxy() or ""
    return raw


def resolve_proxy(args=None) -> dict | None:
    raw = proxy_raw(args)
    return parse_proxy(raw) if raw else None


def proxy_alive(p: dict, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((p["addr"], p["port"]), timeout=timeout):
            return True
    except OSError:
        return False


def proxy_error_text(raw: str, p: dict) -> str:
    return (
        f"代理不通：{raw}（{p['addr']}:{p['port']} 没有监听）。\n"
        "  tgshelf 走的是 Windows 系统代理设置。逐条排查：\n"
        "    1) Clash / V2Ray 打开了吗？托盘图标在不在？端口是不是 7897？\n"
        "    2) 换个端口试：set TG_PROXY=socks5://127.0.0.1:1080  （设完重开终端）\n"
        "    3) 本机能直连 Telegram 时：tgshelf ... --no-proxy"
    )


def get_client(args=None, session: Path | None = None):
    try:
        from telethon import TelegramClient
    except ImportError:
        raise SystemExit("没装 telethon（本机已装 1.45.0，别 pip install）")
    STATE.mkdir(parents=True, exist_ok=True)
    api_id, api_hash = load_creds()
    proxy = resolve_proxy(args)
    kwargs = {"proxy": proxy} if proxy else {}
    kwargs["connection_retries"] = 3
    kwargs["timeout"] = 20
    return TelegramClient(str(session or SESSION), api_id, api_hash, **kwargs)


@contextlib.asynccontextmanager
async def open_client(args=None):
    """连上、确认已登录、退出时 disconnect。"""
    raw = proxy_raw(args)
    proxy = parse_proxy(raw) if raw else None
    if proxy and not proxy_alive(proxy):
        raise SystemExit(proxy_error_text(raw, proxy))
    client = get_client(args)
    try:
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
        except Exception as e:
            hint = ("  - 想看直连：加 --no-proxy" if not getattr(args, "no_proxy", False)
                    else "  - 已是直连模式；Telegram 直连在国内多半不通，回去用代理（去掉 --no-proxy）")
            raise SystemExit(
                "连不上 Telegram：%s: %s\n"
                "  代理是 %s。\n"
                "  - 若是代理刚断：去把 Clash 打开，或 set TG_PROXY=... 换一个\n"
                "  - 若代理正常但一直超时：线路被墙/被限速，换节点再试\n"
                "%s" % (type(e).__name__, e, raw or "（无，直连）", hint)
            )
        if not await client.is_user_authorized():
            raise SystemExit(
                "session 不在登录状态（state/tg.session 可能是空文件、被别的程序占着，或已被顶掉）。\n"
                "  做法：点「登录」重登一次（或跑 tgshelf.py login）。\n"
                "  不要从 cold-vault 或别处复制 tg.session：同一个 auth_key 两处独立使用，\n"
                "  任一方登录/刷新都会顶掉另一方（2026-11-23 掉线就是被这么顶的）。"
            )
        yield client
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()


# --------------------------------------------------------------------------
# 国家/地区 + 手机号：用户只填号码，+ 和国家码由程序拼
# （原话：「你应该给一个下拉列表让人家选啊」—— 别再让人自己敲 +86）
# --------------------------------------------------------------------------
# (国家码, 名字)；顺序就是下拉里的顺序，第一个是默认值（中国大陆）。
COUNTRIES: tuple[tuple[str, str], ...] = (
    ("+86", "中国大陆"), ("+852", "香港"), ("+853", "澳门"), ("+886", "台湾"),
    ("+81", "日本"), ("+82", "韩国"), ("+1", "美国/加拿大"), ("+44", "英国"),
    ("+65", "新加坡"), ("+60", "马来西亚"), ("+61", "澳大利亚"), ("+7", "俄罗斯"),
    ("+49", "德国"), ("+33", "法国"), ("+31", "荷兰"), ("+39", "意大利"),
    ("+34", "西班牙"), ("+66", "泰国"), ("+84", "越南"), ("+62", "印度尼西亚"),
    ("+63", "菲律宾"), ("+91", "印度"), ("+971", "阿联酋"), ("+27", "南非"),
    ("+55", "巴西"), ("+52", "墨西哥"),
)
DEFAULT_COUNTRY = "+86 中国大陆"


def country_label(prefix: str, name: str) -> str:
    return "%s %s" % (prefix, name)


def country_choices() -> list[str]:
    """下拉里的全部选项（默认值排第一）。"""
    return [country_label(p, n) for p, n in COUNTRIES]


def country_prefix(label: str) -> str:
    """'+852 香港' → '+852'；不认的写法直接 ValueError（别把错的国家码发出去）。"""
    m = re.match(r"\s*(\+\d{1,4})\b", str(label or ""))
    if not m:
        raise ValueError("国家/地区要用下拉里的写法（如 +86 中国大陆），收到 %r" % (label,))
    return m.group(1)


def phone_digits(local: str) -> str:
    """手机号只留数字；空格 / 横线 / 括号 / 点一并去掉（复制粘贴时常带）。"""
    return re.sub(r"[\s\-()（）—.．]", "", str(local or ""))


def phone_problem(local: str) -> str:
    """号码本身的问题；'' = 没毛病。只填号码，不带 + 和国家码。"""
    s = phone_digits(local)
    if not s:
        return "先填手机号（只填号码，不带 + 和国家码）"
    if not s.isdigit():
        return "手机号只能填数字（不要带 +、空格或字母）"
    if not 6 <= len(s) <= 15:
        return "手机号应是 6–15 位数字，现在 %d 位" % len(s)
    return ""


def join_phone(label: str, local: str) -> str:
    """(国家/地区, 号码) → '+8613800000000'。号码不对就 ValueError。"""
    bad = phone_problem(local)
    if bad:
        raise ValueError(bad)
    return country_prefix(label) + phone_digits(local)


def phone_preview(label: str, local: str) -> str:
    """实时预览那一行：给人核对用，只露前 3 位（截图和日志里少留一份完整号码）。"""
    bad = phone_problem(local)
    if bad:
        return "将发送到：—（%s）" % bad
    digits = phone_digits(local)
    head = digits[:3] if len(digits) > 3 else digits
    return "将发送到：%s %s…（%d 位数字）" % (country_prefix(label), head, len(digits))


# --------------------------------------------------------------------------
# 交互式登录（换电脑的第一件事：本机自己拿 session）
# 只做三件事：send_code_request / sign_in / get_me；不给任何人发消息。
# --------------------------------------------------------------------------
class LoginCancelled(Exception):
    """用户取消输入（关掉输入框、直接回车留空、Ctrl+C 之外的中断）。"""


def normalize_phone(raw: str) -> str:
    """把随手输的号码规整成 +8613800000000。只保留数字和开头的 +。"""
    s = re.sub(r"[\s\-()（）—.．]", "", str(raw or ""))
    if not s:
        raise LoginCancelled("没有输入手机号")
    if not s.startswith("+"):
        s = "+" + s
    if not re.fullmatch(r"\+\d{7,20}", s):
        raise ValueError(
            "手机号要带国家码、只用数字，例如 +8613800000000（你输的是 %r）" % (raw,))
    return s


def creds_hint() -> str:
    return (
        "缺 TG_API_ID / TG_API_HASH —— 这是你自己那个 Telegram 应用的凭据，不是账号密码。\n"
        "  1) 浏览器开 https://my.telegram.org ，用手机号登录\n"
        "  2) 进 API development tools，Application title 随便填（如 my-shelf），"
        "平台选 Desktop\n"
        "  3) 记下 App api_id（纯数字）和 App api_hash（32 位十六进制）\n"
        "  4) 本机设上（设完新开的窗口才生效，程序也会直接读注册表，所以 setx 后不必重开也行）：\n"
        "       setx TG_API_ID 123456\n"
        '       setx TG_API_HASH "0123456789abcdef0123456789abcdef"\n'
        "  用别人给的 api_id 会被 Telegram 一起封，自己申请三分钟搞定。"
    )


def require_creds() -> tuple[int, str]:
    try:
        return load_creds()
    except SystemExit:
        raise SystemExit(creds_hint())


def session_path(raw: str | None = None) -> Path:
    """--session 可以写 state/tg 也可以写 state/tg.session，统一去掉后缀。"""
    if not raw:
        return SESSION
    p = Path(str(raw)).expanduser()
    if p.suffix.lower() == ".session":
        p = p.with_suffix("")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def write_default_bucket() -> Path | None:
    """登录成功后：没有 bucket.json 就新建一个，chat_id 留空，让用户在 GUI 里选会话。"""
    if BUCKET_FILE.exists():
        return None
    data = {"bucket": APP_NAME, "chat_id": None, "topics": {},
            "created": datetime.now().strftime("%Y-%m-%d")}
    BUCKET_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    return BUCKET_FILE


def me_summary(me) -> dict:
    name = " ".join(x for x in (getattr(me, "first_name", "") or "",
                                getattr(me, "last_name", "") or "") if x).strip()
    return {"ok": True, "id": int(getattr(me, "id", 0) or 0),
            "name": name or (getattr(me, "username", "") or "（无名）"),
            "username": getattr(me, "username", "") or "",
            "phone": getattr(me, "phone", "") or ""}


def me_line(res: dict) -> str:
    extra = ", @" + res["username"] if res.get("username") else ""
    return "%s (id=%s%s)" % (res["name"], res["id"], extra)


def me_badge(res: dict | None) -> str:
    """「冰（尾号 3951）」这种一行身份：状态栏与身份区共用同一口径。"""
    if not res:
        return ""
    name = res.get("name") or "（无名）"
    uname = str(res.get("username") or "")
    phone = str(res.get("phone") or "")
    if uname:
        who = "@" + uname
    elif len(phone) >= 4:
        who = "尾号 " + phone[-4:]
    else:
        who = "id=%s" % res.get("id")
    return "%s（%s）" % (name, who)


class LoginIo:
    """控制台 / GUI 共用的输入口。ask() 抛 LoginCancelled = 用户取消。"""

    def ask(self, text: str, secret: bool = False) -> str:
        raise NotImplementedError

    def info(self, text: str) -> None:
        log(text)

    def notice(self, text: str) -> None:
        """「必须让用户看见」的事实（如验证码到底走了哪个渠道）。

        默认等同 info()；LoginPanelIo 覆盖成写进「登录状态」框 —— hint 行会被
        「请输入验证码」立刻覆盖掉，光靠 hint 等于没说。
        """
        self.info(text)


class ConsoleIo(LoginIo):
    def ask(self, text: str, secret: bool = False) -> str:
        if secret:
            import getpass
            with contextlib.suppress(Exception):
                return getpass.getpass(text).strip()
        try:
            return input(text).strip()
        except EOFError:
            raise LoginCancelled("输入流关了（EOF）")


class DialogIo(LoginIo):
    """没有控制台时（windowed exe 里跑 `login`）改用弹框问，规矩和 GUI「登录」按钮一样。"""

    def __init__(self, title: str = "登录 Telegram"):
        import tkinter as tk
        self.title = title
        self.root = tk.Tk()
        self.root.withdraw()

    def ask(self, text: str, secret: bool = False) -> str:
        from tkinter import simpledialog
        v = simpledialog.askstring(self.title, text,
                                   show="*" if secret else None, parent=self.root)
        if v is None:
            raise LoginCancelled("输入框被关掉了")
        return str(v).strip()

    def info(self, text: str) -> None:
        write_log("login.txt", text)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.root.destroy()


async def _connect_or_fail(client, args):
    raw = proxy_raw(args)
    try:
        await asyncio.wait_for(client.connect(), timeout=30)
    except Exception as e:
        raise RuntimeError("连不上 Telegram：%s: %s（代理 %s）"
                          % (type(e).__name__, e, raw or "无，直连"))


async def do_login(io: LoginIo, args=None, *, session: Path | None = None,
                   phone: str = "", code: str = "", password: str = "") -> dict:
    """手机号 → 验证码 →（开了两步验证再输）密码 → 存 session。返回身份信息。"""
    from telethon.errors import (FloodWaitError, PasswordHashInvalidError,
                                PhoneCodeExpiredError, PhoneCodeInvalidError,
                                PhoneNumberInvalidError, SessionPasswordNeededError)

    require_creds()
    if not phone:
        phone = io.ask("请输入手机号（带国家码，如 +8613800000000）：")
    phone = normalize_phone(phone)          # 先在本地校验，别等连上才发现填错

    raw = proxy_raw(args)
    proxy = parse_proxy(raw) if raw else None
    if proxy and not proxy_alive(proxy):
        raise RuntimeError(proxy_error_text(raw, proxy))

    client = get_client(args, session=session)
    try:
        await _connect_or_fail(client, args)
        if await client.is_user_authorized():
            res = me_summary(await client.get_me())
            res["already"] = True
            io.info("这个 session 已经登录过了：%s" % me_line(res))
            return res

        io.info("正在给 %s 发验证码…" % phone)
        try:
            sent = await client.send_code_request(phone)
        except PhoneNumberInvalidError:
            raise RuntimeError("Telegram 不认这个号码：%s（要带国家码，如 +86…）" % phone)
        except FloodWaitError as e:
            raise RuntimeError("发太频繁了，等 %d 秒再试（别反复重试，会被临时限制）"
                               % int(getattr(e, "seconds", 0) or 0))

        # 如实显示渠道：SentCodeTypeApp 时码在手机 Telegram 里，短信永远不会来
        io.notice("验证码渠道：%s" % code_channel_text(sent))

        code_val = str(code or io.ask("请输入 Telegram 里收到的验证码：")).strip()
        code_val = re.sub(r"[\s\-]", "", code_val)
        if not code_val:
            raise LoginCancelled("没有输入验证码")
        try:
            await client.sign_in(phone, code_val,
                                 phone_code_hash=getattr(sent, "phone_code_hash", None))
        except SessionPasswordNeededError:
            pwd = password
            if not pwd:
                pwd = io.ask("这个账号开了两步验证，请输入两步验证密码：", secret=True)
            if not pwd:
                raise LoginCancelled("没有输入两步验证密码")
            try:
                await client.sign_in(password=pwd)
            except PasswordHashInvalidError:
                raise RuntimeError("两步验证密码不对")
        except PhoneCodeInvalidError:
            raise RuntimeError("验证码不对：要 Telegram 刚发来的那串数字（不含空格/连字符）")
        except PhoneCodeExpiredError:
            raise RuntimeError("验证码过期了，重新跑一次登录")

        res = me_summary(await client.get_me())
        if write_default_bucket():
            res["bucket_created"] = True
        io.info("已登录：%s" % me_line(res))
        if res.get("bucket_created"):
            io.info("已新建 bucket.json（chat_id 留空 —— 到 GUI 里选会话，或用 --chat 指定）")
        return res
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()


QR_WAIT_SECONDS = 60          # Telegram 的登录令牌（二维码）60 秒过期


def qr_matrix(url: str) -> list:
    """URL → 黑白矩阵（True=黑）。优先 qrcode，其次 segno；都没有抛 ImportError。

    上层拿到 ImportError 就退化成「只显示 URL 让用户复制」，不阻塞登录。
    """
    try:
        import qrcode as _qrcode
    except Exception:
        _qrcode = None
    if _qrcode is not None:
        qr = _qrcode.QRCode(border=2, box_size=6,
                            error_correction=_qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(url)
        qr.make(fit=True)
        rows = getattr(qr, "modules", None)
        if rows is None:
            rows = qr.get_matrix()
        return [[bool(v) for v in row] for row in rows]
    try:
        import segno
    except Exception as e:
        raise ImportError("没装 qrcode / segno（%s）" % (str(e) or type(e).__name__))
    return [[bool(v) for v in row] for row in segno.make(url, error="m").matrix]


async def do_qr_login(io: LoginIo, args=None, *, session: Path | None = None,
                      on_url=None, seconds: int = QR_WAIT_SECONDS) -> dict:
    """二维码登录：不经过 send_code_request / 短信 / 验证码。

    Telegram 只给已登录设备投码（SentCodeTypeApp），短信兜底又不给 —— 扫码是唯一
    不依赖码的路径。on_url(url) 在拿到（含 60 秒过期后重建的）新 URL 时回调一次，
    GUI 用它重画二维码。wait() 不抛 TimeoutError = 手机已确认，返回 get_me()。
    """
    from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

    require_creds()
    raw = proxy_raw(args)
    proxy = parse_proxy(raw) if raw else None
    if proxy and not proxy_alive(proxy):
        raise RuntimeError(proxy_error_text(raw, proxy))

    client = get_client(args, session=session)
    try:
        await _connect_or_fail(client, args)
        if await client.is_user_authorized():
            res = me_summary(await client.get_me())
            res["already"] = True
            io.info("这个 session 已经登录过了：%s" % me_line(res))
            return res

        qr = await client.qr_login()          # 内部已经 recreate 过一次，url 立刻可用
        rounds = 0
        me = None
        while True:
            rounds += 1
            if on_url:
                with contextlib.suppress(Exception):
                    on_url(qr.url)
            io.notice("二维码第 %d 版 → %s（%d 秒后过期，过期自动换新）"
                      % (rounds, qr.url, int(seconds)))
            try:
                me = await qr.wait(timeout=seconds)
                break
            except (asyncio.TimeoutError, TimeoutError):
                await qr.recreate()          # 过期了：重发令牌，循环重画，不打断用户
                continue
            except SessionPasswordNeededError:
                pwd = io.ask("这个账号开了两步验证，请输入两步验证密码：", secret=True)
                if not pwd:
                    raise LoginCancelled("没有输入两步验证密码")
                try:
                    await client.sign_in(password=pwd)
                except PasswordHashInvalidError:
                    raise RuntimeError("两步验证密码不对（扫码本身已完成，重输密码即可）")
                me = await client.get_me()
                break

        with contextlib.suppress(Exception):
            client.session.save()             # 立刻落盘，别等进程退出才写
        res = me_summary(me if me is not None else await client.get_me())
        res["how"] = "二维码扫码"
        if write_default_bucket():
            res["bucket_created"] = True
        io.info("已登录，账号：%s（id=%s）" % (res["name"], res["id"]))
        return res
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()


async def do_check(args=None, *, session: Path | None = None) -> dict:
    """只验证 session：连接 + is_user_authorized + get_me()。不请求任何他人。"""
    require_creds()
    raw = proxy_raw(args)
    proxy = parse_proxy(raw) if raw else None
    if proxy and not proxy_alive(proxy):
        raise RuntimeError(proxy_error_text(raw, proxy))
    client = get_client(args, session=session)
    try:
        await _connect_or_fail(client, args)
        if not await client.is_user_authorized():
            # is_user_authorized() 只是 get_me 返回 None —— 会把真正的原因（key 被注销 /
            # 被重复使用 / 账号停用）吞掉。这里补一次带错误码的请求，把 Telegram 原文留下来。
            err = ""
            try:
                from telethon.tl.functions.users import GetUsersRequest
                from telethon.tl.types import InputUserSelf
                await client(GetUsersRequest([InputUserSelf()]))
            except Exception as e:
                err = "%s: %s" % (type(e).__name__, str(e) or "")
            if not err:
                err = "未登录（is_user_authorized=False，Telegram 未返回错误码）"
            write_log("check.txt", "session 无效：%s｜%s" % (session or SESSION, err))
            return {"ok": False, "path": str(session or SESSION), "err": err,
                    "why": explain_auth_error(err)}
        return me_summary(await client.get_me())
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()


# --------------------------------------------------------------------------
# 登录状态诊断（「为啥我的登录状态会失效」要能自己回答）
# --------------------------------------------------------------------------
LOGIN_STATE_FILE = STATE / "login_state.json"


def login_state_load() -> dict:
    """上次登录用的 api_id / 号码。只读三个字段，坏文件当空。"""
    data: dict = {}
    try:
        raw = json.loads(LOGIN_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except Exception:
        data = {}
    api_id = str(data.get("api_id") or "").strip()
    return {"api_id": int(api_id) if api_id.isdigit() else 0,
            "phone": str(data.get("phone") or ""),
            "at": str(data.get("at") or "")}


def login_state_save(**kv) -> dict:
    """合并写回。**不存 api_hash、不存 session 内容**。"""
    data = login_state_load()
    data.update({k: v for k, v in kv.items() if v is not None})
    try:
        LOGIN_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOGIN_STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    except Exception as e:
        log("保存 %s 失败：%s" % (LOGIN_STATE_FILE, e))
    return data


def session_file_for(session: Path) -> tuple[Path, Path | None]:
    """(候选路径, 实际存在的那个)。telethon 会自己补 .session 后缀。"""
    sess = Path(str(session))
    cand = sess if sess.suffix.lower() == ".session" else sess.with_suffix(".session")
    fallback = Path(str(session))
    for p in (cand, fallback):
        if p.exists():
            return cand, p
    return cand, None


def _fmt_mtime(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    return "%s（%s）" % (datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        human_size(st.st_size))


def diagnose_login(*, session: Path, proxy: str = "", proxy_ok: bool | None = None,
                   api_id: int | None = None, last_api_id: int | None = None,
                   me: dict | None = None, err: str = "") -> dict:
    """三行事实 + 一句「该动哪里」。不联网、不读 api_hash：结果都由调用方先拿到。

    三行 = session 文件（路径 + 修改时间）/ GetMe（名字 + 尾号）/ 代理是否可达。
    """
    cand, exists = session_file_for(session)
    if exists:
        line1 = "session：%s —— 存在，修改于 %s" % (exists, _fmt_mtime(exists))
    else:
        line1 = "session：%s —— 不存在" % cand

    if me and me.get("ok"):
        phone = str(me.get("phone") or "")
        if me.get("username"):
            who = "@" + str(me["username"])
        elif len(phone) >= 4:
            who = "尾号 " + phone[-4:]
        else:
            who = "id=%s" % me.get("id")
        line2 = "GetMe：%s（%s，id=%s）" % (me.get("name") or "（无名）", who, me.get("id"))
    elif err:
        line2 = "GetMe：失败 —— %s" % err
    else:
        line2 = "GetMe：未登录（is_user_authorized=False）"

    if proxy and proxy_ok is False:
        line3 = "代理：%s —— 不通" % proxy
    elif proxy and proxy_ok:
        line3 = "代理：%s —— 可达" % proxy
    elif proxy:
        line3 = "代理：%s —— 没测" % proxy
    else:
        line3 = "代理：未设置（直连；国内多半连不上 Telegram）"

    ok = bool(me and me.get("ok"))
    api_changed = bool(api_id and last_api_id and int(api_id) != int(last_api_id))
    advice: list[str] = []
    if not exists:
        advice.append("从没登录过，或 session 被删/被「退出登录」改名了：重新登一次"
                      "（验证码 60 秒内有效，别反复点发送）。")
    if exists and not ok:
        advice.append("session 在但 Telegram 不认：被注销 / 在别的设备上点了「终止所有会话」/"
                      "文件被另一个程序占着（同一个 .session 不能两处同时用）。重登一次最省事。")
    if proxy and proxy_ok is False:
        advice.append("代理不通：先开 Clash/V2Ray（默认 127.0.0.1:7897），"
                      "或 set TG_PROXY=socks5://127.0.0.1:7897 后重开。")
    if api_changed:
        advice.append("api_id 从 %s 变成了 %s：Telegram 把不同的 api_id 当成不同客户端，"
                      "session 直接失效 —— 换回上一次那个，或重新登录一次。"
                      % (last_api_id, api_id))
    if ok and not advice:
        level = "ok"
    elif not ok:
        level = "error"
    else:
        level = "warn"
    if ok and not advice:
        advice.append("一切正常：session 有效、代理通，可以直接上传/下载。")
    return {"ok": ok, "level": level, "lines": [line1, line2, line3],
            "advice": " ".join(advice), "session_file": str(exists or cand),
            "api_changed": api_changed, "proxy_ok": proxy_ok}


CODE_TYPE_TEXT = {
    "SentCodeTypeApp": "App 内消息 —— 码在手机 Telegram 里（官方「Telegram」服务号那个聊天），"
                       "短信不会来",
    "SentCodeTypeSms": "短信 —— 码会以 SMS 发到这个号码",
    "SentCodeTypeSmsPhrase": "短信（含口令短语）—— 以 SMS 发到这个号码",
    "SentCodeTypeCall": "来电语音 —— Telegram 会打电话念出验证码（接听记数字）",
    "SentCodeTypeFlashCall": "闪信来电 —— 不用接，来电号码里就是验证码",
    "SentCodeTypeMissedCall": "未接来电 —— 响一下就挂，来电号码后几位就是验证码",
    "SentCodeTypeFragmentSms": "Fragment 短信 —— 走 Fragment 号段的 SMS",
    "SentCodeTypeFirebaseSms": "Firebase 推送 —— 码从手机 Telegram（Android）弹出，短信兜底",
    "SentCodeTypeEmailCode": "邮箱验证码 —— 查这个账号绑的邮箱",
    "SentCodeTypeSetUpEmailRequired": "要先绑邮箱（Telegram 要求给这个账号设邮箱才发码）",
}


def code_channel_text(sent) -> str:
    """把 send_code_request() 返回值的 type 翻成人话：App / SMS / Call / FlashCall。

    渠道是 Telegram 自己选的（telethon 不传 force_sms，默认优先给已登录过该号码的
    设备发 App 内消息）。返回「App 内消息 —— …（60 秒内有效）」这种；type 缺失时
    如实说未知，不假装「已发」。
    """
    kind = getattr(sent, "type", None)
    name = type(kind).__name__ if kind is not None else ""
    text = CODE_TYPE_TEXT.get(name) or ("未知渠道（%s）" % (name or "没有 type 字段"))
    try:
        secs = int(getattr(sent, "timeout", 0) or 0)
    except (TypeError, ValueError):
        secs = 0
    if secs > 0:
        text += "；%d 秒内有效" % secs
    # 2026-11-24 实测（+86 189…）：type=SentCodeTypeApp、next_type=None —— Telegram 连
    # 短信兜底都不给。这一行必须写在界面上，否则用户会一直等短信，以为「程序没发出去」。
    nxt = getattr(sent, "next_type", None)
    if nxt is None:
        text += "；Telegram 没给短信/电话兜底（next_type=None）—— 别等短信"
    else:
        text += "；可要短信/电话兜底（next_type=%s）" % type(nxt).__name__
    return text


def cmd_login(args) -> int:
    sess = session_path(getattr(args, "session", None))
    title = "TG网盘 — session 检查"
    ok, why = acquire_single_instance()
    if not ok and not getattr(args, "check", False):
        say(why, log_name="instance.txt")
        return 3
    if getattr(args, "check", False):
        # 结果不靠 stdout：windowed exe 里没有控制台，写 logs\check.txt + 弹框
        try:
            res = asyncio.run(do_check(args, session=sess))
        except SystemExit as e:                      # 缺 TG_API_ID / TG_API_HASH
            say(str(e.code or e), log_name="check.txt", title=title)
            return 1
        except Exception as e:
            say("session 检查失败：%s: %s" % (type(e).__name__, str(e) or ""),
                log_name="check.txt", title=title)
            return 1
        if not res.get("ok"):
            say("session 无效：%s.session 不在登录状态（文件不存在、已注销或被顶掉）。\n"
                "Telegram 原文：%s\n"
                "本机登录一次：%s login\n"
                "不要从别处复制 state\\tg.session：同一个 auth_key 两处独立使用会互相顶掉登录态。"
                % (sess, res.get("why") or res.get("err") or "（没拿到错误码）", exe_hint()),
                log_name="check.txt", title=title)
            return 1
        say("session 有效：%s\n文件：%s.session" % (me_line(res), sess),
            log_name="check.txt", title=title)
        return 0

    io: LoginIo = ConsoleIo() if has_console() else DialogIo()
    res: dict | None = None
    try:
        res = asyncio.run(do_login(io, args, session=sess,
                                   phone=getattr(args, "phone", "") or "",
                                   code=getattr(args, "code", "") or "",
                                   password=getattr(args, "password", "") or ""))
    except LoginCancelled as e:
        say("已取消登录：%s" % e, log_name="login.txt")
        return 130
    finally:
        closer = getattr(io, "close", None)
        if closer:
            closer()
    if res and not has_console():
        say("已登录：%s" % me_line(res), log_name="login.txt", title="TG网盘 — 登录")
    return 0


def exe_hint() -> str:
    """报错里给出的命令：源码跑就给 python tgshelf.py，打包后给 exe 名。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return "python tgshelf.py"


# --------------------------------------------------------------------------
# 目录（caption 前缀）与链接
# --------------------------------------------------------------------------
def norm_dir(raw: str | None) -> str:
    if not raw:
        return ""
    d = str(raw).replace("\\", "/").strip()
    d = re.sub(r"/+", "/", d).strip("/")
    return d


def build_caption(dir_: str, extra: str) -> str:
    d = norm_dir(dir_)
    first = f"{CAPTION_TAG} dir={d}" if d else CAPTION_TAG
    extra = (extra or "").strip()
    return first + ("\n" + extra if extra else "")


def parse_caption(text: str) -> tuple[str, str]:
    """返回 (dir, 用户自己写的 caption)。"""
    text = text or ""
    first, sep, rest = text.partition("\n")
    m = DIR_RE.match(first.strip())
    if m:
        return norm_dir(m.group("dir")), split_strip_meta(rest)
    if first.strip() == CAPTION_TAG:
        return "", split_strip_meta(rest)
    return "", split_strip_meta(text)


# --------------------------------------------------------------------------
# 桶配置：bucket.json（chat_id + topics 名字→id）+ bucket.local.json 覆盖
# --------------------------------------------------------------------------
def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        log("! 读 %s 失败（%s: %s），按空配置处理" % (path.name, type(e).__name__, e))
        return {}


def load_bucket() -> dict:
    """bucket.json 是主线建的，只读；要加字段写 bucket.local.json，这里做浅合并。"""
    base = _read_json(BUCKET_FILE)
    over = _read_json(BUCKET_LOCAL)
    out = dict(base)
    out.update({k: v for k, v in over.items() if k != "topics"})
    topics = {str(k): int(v) for k, v in (base.get("topics") or {}).items()}
    topics.update({str(k): int(v) for k, v in (over.get("topics") or {}).items()})
    out["topics"] = topics
    return out


def bucket_topics() -> dict[str, int]:
    return load_bucket().get("topics") or {}


def bucket_chat_id() -> int | None:
    cid = load_bucket().get("chat_id")
    try:
        return int(cid) if cid is not None else None
    except (TypeError, ValueError):
        return None


def chat_default() -> str:
    """--chat 不传时用 bucket.json 的 chat_id；没配置才退回 me。"""
    cid = bucket_chat_id()
    return str(cid) if cid is not None else "me"


def topic_names() -> str:
    return "、".join("%s=%d" % (k, v) for k, v in bucket_topics().items()) or "（空）"


def topic_arg(args) -> int | None:
    """--topic 解析：数字当 id，名字查 bucket.json 的 topics（大小写不敏感）。"""
    raw = getattr(args, "topic", None)
    s = str(raw).strip() if raw is not None else ""
    if not s:
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    topics = bucket_topics()
    if s in topics:
        return int(topics[s])
    low = {k.lower(): v for k, v in topics.items()}
    if s.lower() in low:
        return int(low[s.lower()])
    raise SystemExit("bucket.json 里没有叫「%s」的 topic；现有：%s" % (s, topic_names()))


def topic_name(tid: int | None) -> str:
    tid = int(tid or GENERAL_TOPIC)
    for name, val in bucket_topics().items():
        if int(val) == tid:
            return name
    return "话题%d" % tid


def topic_sort_key(tid: int) -> tuple:
    """配置里的顺序，General 垫底。"""
    ids = [int(v) for v in bucket_topics().values()]
    pos = ids.index(int(tid)) if int(tid) in ids else len(ids)
    return (int(tid) == GENERAL_TOPIC, pos, int(tid))


def msg_topic_id(msg) -> int:
    """消息属于哪个 topic：forum 消息的 reply_to 头里带 top id。"""
    rt = getattr(msg, "reply_to", None)
    if rt is None:
        return GENERAL_TOPIC
    tid = getattr(rt, "reply_to_top_id", None) or getattr(rt, "reply_to_msg_id", None)
    return int(tid) if tid else GENERAL_TOPIC


def send_media_to_topic(client, entity, input_file, *, caption: str = "",
                        topic_id: int | None = None):
    """发文件到指定话题；topic_id 为 None/General 时落 General。"""
    from telethon import types
    kw = {"caption": caption, "force_document": True}
    if topic_id and int(topic_id) != GENERAL_TOPIC:
        kw["reply_to"] = int(topic_id)
    return client.send_file(entity, input_file, **kw)


def tg_link(entity, msg_id: int) -> str:
    eid = abs(int(getattr(entity, "id", 0) or 0))
    return f"https://t.me/c/{eid}/{msg_id}"


def chat_kind(entity) -> str:
    try:
        from telethon.tl.types import Channel, Chat, User
    except Exception:
        return "unknown"
    if isinstance(entity, User):
        return "user"
    if isinstance(entity, Channel):
        return "channel" if getattr(entity, "broadcast", False) else "group"
    if isinstance(entity, Chat):
        return "group"
    return "unknown"


ENTITY_FAIL = "Could not find the input entity"
CHANNEL_PREFIX = 1_000_000_000_000      # -1004451716465 = -(10^12) - channel_id


def chat_id_canon(raw) -> int | None:
    """会话 id 统一成**裸 id**（正数、不带 -100 前缀）—— 这是本项目内部唯一形式。

    bucket.json 里存的就是裸 channel id（tgshelf 桶 = 4451716465）。这里只做形式归一：
      -1004451716465 → 4451716465
      -4451716465    → 4451716465（老 basic group 的写法，实际值一样）
    解析的时候永远从裸 id 出发，超级群按 PeerChannel 试，见 resolve_entity()。
    不是数字返回 None。
    """
    txt = str(raw if raw is not None else "").strip()
    if not re.fullmatch(r"-?\d+", txt):
        return None
    num = int(txt)
    if num < 0:
        num = -num
        if num >= CHANNEL_PREFIX:
            num -= CHANNEL_PREFIX
    return num


async def warm_dialogs(client) -> int:
    """把对话列表拉一遍，让 session 缓存里存下每个 peer 的 access_hash。

    返回拉到的对话数。folder=1 是「归档」目录 —— 存储桶被归档过也能捞到。
    失败不致命（网络抖动 / FloodWait），交给后面的 PeerChannel 显式重试兜着。
    """
    n = 0
    for folder in (0, 1):
        try:
            async for _dlg in client.iter_dialogs(limit=None, folder=folder):
                n += 1
        except Exception as e:
            log("拉对话列表失败（folder=%s）：%s: %s" % (folder, type(e).__name__, e))
    return n


async def resolve_entity(client, chat: str):
    """会话字符串 → Telethon entity。顺序是固定的，别缩：

      1) 非数字（me / @username / t.me 链接）→ get_entity 原样；
      2) 数字 → get_entity(int)：session 缓存里有 access_hash 时这一枪就打中；
      3) 没中 → warm_dialogs() 把 access_hash 灌进 session，再 get_entity(int)；
      4) 还没中 → 按 PeerChannel(裸 id) 显式再试；
      5) 都不行 → 说人话的 RuntimeError（不把 Telethon 原文甩给用户）。

    为什么必须有第 4 步：tgshelf 桶是**超级群（forum channel）**，id=4451716465。
    正数 id 默认被当成 PeerUser(user_id=…) 去查，必然报
    「Could not find the input entity for PeerUser(4451716465)」。
    所以**任何情况下都不拿 PeerUser 兜底**；超级群只认 PeerChannel。
    """
    chat = (chat or "me").strip()
    if chat.lower() in ("me", "self", "saved", "已保存", "收藏"):
        return await client.get_entity("me")
    if not re.fullmatch(r"-?\d+", chat):
        return await client.get_entity(chat)

    cid = chat_id_canon(chat)
    if cid is None:                                  # 正则过了不会发生，防御一下
        return await client.get_entity(chat)

    last: Exception | None = None
    for step in ("cache", "dialogs", "channel"):
        try:
            if step == "cache":
                return await client.get_entity(cid)
            if step == "dialogs":
                await warm_dialogs(client)
                return await client.get_entity(cid)
            from telethon.tl.types import PeerChannel
            return await client.get_entity(PeerChannel(cid))
        except Exception as e:
            last = e
            log("解析会话 %s（%s 步）失败：%s: %s" % (cid, step, type(e).__name__, e))
    raise RuntimeError(
        "会话 id %s 是超级群（channel），但本地 session 里还没有它的访问权限"
        "（%s: %s）。\n"
        "  做法：点「登录」→ 在登录面板点一次「检查登录状态」（会先拉一遍对话列表，"
        "把 access_hash 存进 state\\tg.session），再点「刷新」；\n"
        "  仍然不行就确认这个号还在该超级群里（或被踢/退群了）。"
        % (cid, type(last).__name__ if last else "未知", last or ""))


def entity_error_text(e) -> str:
    """把实体解析类错误翻成能照做的中文；其它异常照原样附在后面。"""
    raw = str(e) or type(e).__name__
    if ENTITY_FAIL in raw:
        return ("拿不到这个会话的访问权限（这段是 Telegram 原文，仅供排查）：%s\n"
                "  做法：点「登录」→「检查登录状态」刷一次 access_hash，再点「刷新」；"
                "确认这个号还在该超级群里。" % raw)
    return raw


# --------------------------------------------------------------------------
# 分卷：切分计划 / 卷名 / caption 元数据 / 本地组信息
#
# 「分卷」不是 MTProto 传输分块（那是 PART_SIZE=512KB，用户看不见），而是把
# 整个文件切成几条**独立消息**，每条都在服务端上限之内。用户在列表里看到的仍是
# 一个文件：组信息（总卷数 + 整文件 sha256）写在每一卷的 caption 第二行，
# 合并时据此校验；同一条信息也落在本地 state/splits/ 里兜底。
# --------------------------------------------------------------------------
SPLIT_NAME_RE = re.compile(r"^(?P<base>.+)\.part(?P<idx>\d{2,4})\.tgshelf$", re.I)
SPLIT_META_RE = re.compile(
    r"^split=(?P<idx>\d+)/(?P<total>\d+)\s+file=(?P<name>.+?)\s+size=(?P<size>\d+)"
    r"(?:\s+bytes=(?P<bytes>\d+))?\s+sha256=(?P<sha>[0-9a-fA-F]{64})\s*$")


def split_plan(size: int, piece: int | None = None) -> list[tuple[int, int, int]]:
    """返回 [(卷号从 1 起, 源文件偏移, 本卷字节数)]；装得下就是单卷一条。

    均匀切：每卷 = ceil(size/卷数)，保证每卷都 ≤ piece（不留一个超限的尾卷），
    也不会切出比 SPLIT_MIN_PIECE 还小的碎片卷。
    piece=None 时取当前 SPLIT_PIECE（读模块全局，方便测试里临时调小做小流量验收）。
    """
    size = max(0, int(size or 0))
    piece = max(1, int(piece if piece is not None else SPLIT_PIECE))
    if size <= piece:
        return [(1, 0, size)]
    n = -(-size // piece)                  # 卷数 = ceil(size / piece)
    each = -(-size // n)                   # 均分并向上取整
    out: list[tuple[int, int, int]] = []
    off = 0
    for i in range(1, n + 1):
        ln = each if i < n else size - off
        out.append((i, off, ln))
        off += ln
    return out


def split_part_name(base: str, idx: int, total: int = 0) -> str:
    return "%s.part%02d%s" % (base, int(idx), SPLIT_SUFFIX)


def split_parse_name(name: str) -> tuple[str, int] | None:
    """「大文件.zip.part02.tgshelf」→（「大文件.zip」, 2）；不是卷名返回 None。"""
    m = SPLIT_NAME_RE.match(str(name or ""))
    if not m:
        return None
    return m.group("base"), int(m.group("idx"))


def split_meta_line(idx: int, total: int, base: str, size: int, sha256: str,
                    nbytes: int | None = None) -> str:
    """写进每卷 caption 的机器可读行（排在用户文本之前）。

    `size=` 是**整文件**字节数；`bytes=` 是**这一卷**的真实字节数。
    必须记本卷真实字节数：InputFileBig 不带 size，服务端按「块数 × 512 KB」推算，
    非 512 KB 整数倍的卷会被算虚高，下载时必须按真实值收、按真实值校验。
    """
    tail = "" if nbytes is None else " bytes=%d" % int(nbytes)
    return "%s%d/%d file=%s size=%d%s sha256=%s" % (
        SPLIT_META_KEY, int(idx), int(total), base, int(size), tail,
        str(sha256).lower())


def split_parse_meta(text: str) -> dict | None:
    """从 caption 里读分卷元数据；没有就返回 None。"""
    for line in (text or "").splitlines():
        if line.strip().lower().startswith(SPLIT_META_KEY):
            m = SPLIT_META_RE.match(line.strip())
            if not m:
                return None
            try:
                return {"idx": int(m.group("idx")), "total": int(m.group("total")),
                        "name": m.group("name"), "size": int(m.group("size")),
                        "bytes": int(m.group("bytes") or 0),
                        "sha256": m.group("sha").lower()}
            except (TypeError, ValueError):
                return None
    return None


def split_strip_meta(text: str) -> str:
    """去掉 caption 里的分卷元数据行——详情窗口只给用户看人话。"""
    keep = [ln for ln in (text or "").splitlines()
            if not ln.strip().lower().startswith(SPLIT_META_KEY)]
    return "\n".join(keep).strip()


def split_notice(base: str, total: int, size: int = 0) -> str:
    """第一片旁边那条人类可读说明消息（不解释任何限制，只说用法）。"""
    tail = "（%s）" % human_size(size) if size else ""
    return ("《%s》%s太大，不能一次发完，已经自动分成 %d 卷存放。\n"
            "下载时选任意一卷都会自动按顺序合并、校验，最后得到本来的那一个文件，"
            "不用手动拼。" % (base, tail, int(total)))


def split_state_path(sha256: str) -> Path:
    return SPLIT_STATE_DIR / (str(sha256)[:16].lower() + ".json")


def split_state_write(sha256: str, rec: dict) -> None:
    with contextlib.suppress(Exception):
        p = split_state_path(sha256)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.parent / (p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, sort_keys=True,
                                  indent=None), encoding="utf-8")
        tmp.replace(p)


def split_state_load(sha256: str) -> dict | None:
    with contextlib.suppress(Exception):
        rec = json.loads(split_state_path(sha256).read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else None
    return None


def split_state_clear(sha256: str | None) -> None:
    if not sha256:
        return
    with contextlib.suppress(Exception):
        split_state_path(sha256).unlink()


# --------------------------------------------------------------------------
# 文件条目
# --------------------------------------------------------------------------
@dataclass
class Entry:
    msg_id: int
    name: str
    size: int
    date: datetime | None
    dir: str = ""
    caption: str = ""
    mime: str = ""
    topic_id: int = GENERAL_TOPIC
    topic: str = "General"
    # 分卷：单卷时 split_total=0；合并后的那条 split_total>0 且 parts 装满所有卷
    split_idx: int = 0
    split_total: int = 0
    split_base: str = ""
    split_sha256: str = ""
    split_size: int = 0          # 整文件真实字节数（caption 的 size=）
    split_bytes: int = 0         # 本卷真实字节数（caption 的 bytes=）
    parts: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "msg_id": self.msg_id,
            "name": self.name,
            "size": self.size,
            "size_human": human_size(self.size),
            "date": self.date.astimezone().isoformat(timespec="seconds") if self.date else None,
            "dir": self.dir,
            "caption": self.caption,
            "mime": self.mime,
            "topic_id": self.topic_id,
            "topic": self.topic,
            "split_total": self.split_total,
            "split_idx": self.split_idx,
            "split_bytes": self.split_bytes,
            "parts": [p.msg_id for p in self.parts],
        }


async def fetch_entries(client, entity, limit: int | None = None,
                        topic_id: int | None = None) -> list[Entry]:
    """读文件消息。topic_id 给了就只在该话题里找（General 走全量本地过滤）。

    forum 群里 `iter_messages(reply_to=top_id)` 走的是 messages.getReplies，
    服务端按话题过滤；但 getReplies 不吃 document filter，所以本地按 document 再筛一遍。
    """
    out: list[Entry] = []

    def take(msg) -> None:
        doc = getattr(msg, "document", None)
        if not doc:
            return
        f = getattr(msg, "file", None)
        name = getattr(f, "name", None) or f"msg{msg.id}.bin"
        size = int(getattr(f, "size", 0) or 0)
        raw = getattr(msg, "message", "") or ""
        d, cap = parse_caption(raw)
        meta = split_parse_meta(raw)
        tid = msg_topic_id(msg)
        out.append(Entry(msg_id=msg.id, name=name, size=size, date=msg.date,
                         dir=d, caption=cap,
                         mime=getattr(f, "mime_type", "") or "",
                         topic_id=tid, topic=topic_name(tid),
                         split_idx=int(meta["idx"]) if meta else 0,
                         split_total=int(meta["total"]) if meta else 0,
                         split_base=(meta["name"] if meta else ""),
                         split_sha256=(meta["sha256"] if meta else ""),
                         split_size=int(meta["size"]) if meta else 0,
                         split_bytes=int(meta.get("bytes") or 0) if meta else 0))

    if topic_id is not None and int(topic_id) != GENERAL_TOPIC:
        async for msg in client.iter_messages(entity, limit=limit, reply_to=int(topic_id)):
            take(msg)
    else:
        async for msg in client.iter_messages(entity, limit=limit):
            take(msg)

    if topic_id is not None:
        out = [e for e in out if e.topic_id == int(topic_id)]
    out.sort(key=lambda e: (e.date or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return group_splits(out)


def group_splits(entries: list[Entry]) -> list[Entry]:
    """把同组的卷合并成一条 Entry：列表里只出现「一个文件」。

    同组判定：(话题, 原文件名, 整文件 sha256) 三者一致。只有卷号 1..total 全都在、
    且条数正好等于 total 才合并——缺卷就不合并（照原样列出，单卷仍可单独下），
    免得给用户一个「看着像一个、实际拼不出来」的假文件。
    """
    buckets: dict[tuple, list[Entry]] = {}
    single: list[Entry] = []
    for e in entries:
        if e.split_total > 1 and e.split_base and e.split_sha256 and not e.parts:
            buckets.setdefault((int(e.topic_id), e.split_base.lower(),
                                e.split_sha256.lower()), []).append(e)
        else:
            single.append(e)
    merged: list[Entry] = []
    for _key, items in buckets.items():
        items.sort(key=lambda x: x.split_idx)
        total = int(items[0].split_total)
        idxs = [x.split_idx for x in items]
        if len(items) != total or idxs != list(range(1, total + 1)):
            single.extend(items)                 # 组不完整，原样列出
            continue
        head = items[0]
        # 大小以 caption 里记的「整文件真实字节数」为准：服务端 msg.file.size 是按
        # 512 KB 块数推算的，非整数倍的卷会虚高，用它当合计会让用户看到 200.67 MB
        # 这种东西（源文件其实是 200.00 MB）。
        total_bytes = int(head.split_size or 0) or sum(
            int(x.split_bytes or x.size or 0) for x in items)
        merged.append(Entry(
            msg_id=head.msg_id, name=head.split_base,
            size=total_bytes, date=head.date,
            dir=head.dir, caption=head.caption, mime=head.mime,
            topic_id=head.topic_id, topic=head.topic,
            split_total=total, split_base=head.split_base,
            split_sha256=head.split_sha256, split_size=total_bytes,
            parts=list(items)))
    out = merged + single
    out.sort(key=lambda e: (e.date or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return out


def group_by_topic(entries: list[Entry]) -> dict[int, list[Entry]]:
    groups: dict[int, list[Entry]] = {}
    for e in entries:
        groups.setdefault(e.topic_id, []).append(e)
    return dict(sorted(groups.items(), key=lambda kv: topic_sort_key(kv[0])))


def group_by_dir(entries: list[Entry]) -> dict[str, list[Entry]]:
    groups: dict[str, list[Entry]] = {}
    for e in entries:
        groups.setdefault(e.dir or "", []).append(e)
    return dict(sorted(groups.items(), key=lambda kv: (kv[0] != "", kv[0])))


def pick_entry(entries: list[Entry], target: str) -> Entry:
    target = str(target).strip()
    if re.fullmatch(r"\d+", target):
        for e in entries:
            if e.msg_id == int(target):
                return e
        raise SystemExit(f"没找到 msg_id={target} 的文件消息（先跑 ls 看看）")
    exact = [e for e in entries if e.name.lower() == target.lower()]
    if exact:
        return exact[0]
    part = [e for e in entries if target.lower() in e.name.lower()]
    if len(part) == 1:
        return part[0]
    if not part:
        raise SystemExit(f"没有文件名含「{target}」的消息（先跑 ls 看看）")
    log(f"「{target}」匹配到 {len(part)} 个，按最新一个处理：")
    for e in part[:10]:
        log(f"  [{e.msg_id}] {e.name}")
    return part[0]


# --------------------------------------------------------------------------
# 进度条
# --------------------------------------------------------------------------
class Progress:
    """CLI 进度：单行刷新，含已传/总量/百分比/速度。

    速度按滚动窗口（默认 3 s）算：`sent` 是累计字节，每次记一个采样点，
    只用窗口内的首尾两点求瞬时速度，避免并发上传时早期抖动作分母。
    """

    def __init__(self, label: str, total: int, stream=None, tick: float = 0.12,
                 window: float = 3.0):
        self.label = label
        self.total = int(total or 0)
        self.stream = stream or sys.stdout
        self.tick = tick
        self.window = window
        self.t0 = time.monotonic()
        self.last = 0.0
        self.started = False
        self.samples: deque[tuple[float, int]] = deque(maxlen=512)

    def speed(self, sent: int) -> float:
        now = time.monotonic()
        self.samples.append((now, int(sent)))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window:
            self.samples.popleft()
        t_first, s_first = self.samples[0]
        dt = now - t_first
        if dt <= 0.05 or sent <= s_first:
            return sent / max(now - self.t0, 1e-6)
        return (sent - s_first) / dt

    def __call__(self, sent: int, total: int | None = None) -> None:
        if total:
            self.total = int(total)
        now = time.monotonic()
        done = self.total and sent >= self.total
        if not done and (now - self.last) < self.tick:
            self.samples.append((now, int(sent)))
            return
        self.last = now
        spd = self.speed(sent)
        pct = (sent / self.total * 100.0) if self.total else 0.0
        bar_n = 20
        fill = int(pct / 100.0 * bar_n)
        bar = "#" * fill + "-" * (bar_n - fill)
        self.stream.write("\r  %s [%s] %6.2f%%  %s / %s  %s   " % (
            self.label, bar, pct, human_size(sent), human_size(self.total), human_speed(spd)))
        self.stream.flush()
        self.started = True

    @property
    def elapsed(self) -> float:
        return max(time.monotonic() - self.t0, 1e-6)

    def close(self) -> None:
        if self.started:
            self.stream.write("\n")
            self.stream.flush()


# --------------------------------------------------------------------------
# 并发分片上传（raw API）
#
# telethon 的 send_file 是一块接一块顺序发的，每块都要等一个 RTT 回来，
# 所以单连接吞吐被卡死在 part_size / RTT（512 KB / 0.5 s ≈ 1 MB/s，实测更差）。
# 这里改成自己切块：SaveBigFilePartRequest 用 asyncio.gather 并发 N 路，
# 全部到齐后拿 InputFileBig 发消息。
# tel/TG 侧一次请求能带的块最大 512 KB，所以这里只有「并发数」一个旋钮。
# --------------------------------------------------------------------------
PART_SIZE_KB = 512                      # MTProto 单块硬上限
PART_SIZE = PART_SIZE_KB * 1024
SMALL_FILE = 10 * 1024 * 1024           # 10 MB 以下走 SaveFilePartRequest + md5


# --------------------------------------------------------------------------
# 断点续传：分片进度落盘
#
# 0.3 MB/s 下 500 MB 要 26 分钟，断一次全废。这里把「哪些 part 已经在服务端了」
# 落到 %LOCALAPPDATA%\tgshelf\resume\<sha1[:16]>.json：
#   {file_sha1, size, name, chat_id, topic_id, file_id, part_total, done_parts, updated_at}
# 重跑同一个文件时按 file_id 只补剩下的 part，最后照常 SendMediaRequest。
# 服务端 upload.save*FilePart 的临时分片按 file_id 挂在 DC 上，进程被杀不清。
# --------------------------------------------------------------------------
def sha1_file(path: Path, chunk: int = 1 << 20, *, offset: int = 0,
              length: int | None = None) -> str:
    """算 sha1；给了 offset/length 就只算那一段（分卷上传按卷续传，各卷互不干扰）。"""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        if offset:
            f.seek(int(offset))
        left = None if length is None else int(length)
        while left is None or left > 0:
            want = chunk if left is None else min(chunk, left)
            b = f.read(want)
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def sha256_file_range(path: Path, offset: int = 0, length: int | None = None,
                      chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if offset:
            f.seek(int(offset))
        left = None if length is None else int(length)
        while left is None or left > 0:
            want = chunk if left is None else min(chunk, left)
            b = f.read(want)
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def digest_pair(path: Path, chunk: int = 4 << 20) -> tuple[str, str]:
    """一遍读盘同时算 (sha1, sha256)：sha1 给续传，sha256 给分卷合并校验。"""
    h1, h256 = hashlib.sha1(), hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h1.update(b)
            h256.update(b)
    return h1.hexdigest(), h256.hexdigest()


def part_len(idx: int, size: int, part_size: int) -> int:
    """第 idx 块的实际字节数（最后一块可能不满）。"""
    return max(0, min(part_size, int(size) - idx * part_size))


def resume_file(sha1: str) -> Path:
    return RESUME_DIR / (str(sha1)[:16].lower() + ".json")


def resume_load(sha1: str) -> dict | None:
    p = resume_file(sha1)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as e:
        log("  resume: 进度文件读不动（%s: %s），丢弃" % (type(e).__name__, e))
        with contextlib.suppress(Exception):
            p.unlink()
        return None
    return rec if isinstance(rec, dict) else None


def resume_write(sha1: str, rec: dict) -> None:
    """原子写：先 .tmp 再 replace，被 taskkill 也不会留半截 JSON。"""
    p = resume_file(sha1)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.parent / (p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        log("  resume: 写进度失败（%s: %s）" % (type(e).__name__, e))


def resume_clear(sha1: str | None) -> None:
    if not sha1:
        return
    with contextlib.suppress(Exception):
        resume_file(sha1).unlink()


def resume_purge(days: int = RESUME_KEEP_DAYS) -> int:
    """删掉 N 天前的残留进度文件（.json 与半截 .tmp）。"""
    if not RESUME_DIR.is_dir():
        return 0
    cut = time.time() - days * 86400
    n = 0
    for pat in ("*.json", "*.json.tmp"):
        for p in sorted(RESUME_DIR.glob(pat)):
            with contextlib.suppress(Exception):
                if p.stat().st_mtime < cut:
                    p.unlink()
                    if pat == "*.json":
                        n += 1
    return n


def resume_find(digest: str, name: str, size: int) -> tuple[dict | None, Path | None]:
    """按 sha1 找进度文件；找不到再兜底按「同名同大小」找。

    兜底是为了「文件被改了一个字节」这种最常见的情况：sha1 变了，文件名就对不上，
    但同名同大小的旧进度还在，必须拎出来核对并明确告诉用户 sha1 不符。
    """
    rec = resume_load(digest)
    if rec is not None:
        return rec, resume_file(digest)
    if not RESUME_DIR.is_dir():
        return None, None
    for cand in sorted(RESUME_DIR.glob("*.json")):
        try:
            r = json.loads(cand.read_text(encoding="utf-8"))
            if not isinstance(r, dict):
                continue
            if str(r.get("name") or "") != str(name):
                continue
            if int(r.get("size")) != int(size):
                continue
        except Exception:
            continue
        return r, cand
    return None, None


def resume_validate(rec: dict | None, *, sha1: str, size: int, chat_id,
                    topic_id, part_total: int) -> tuple[dict | None, str]:
    """核对进度能不能用；返回 (可用记录或 None, 给人看的原因)。"""
    if not rec:
        return None, ""
    got = str(rec.get("file_sha1") or "").lower()
    if got != str(sha1).lower():
        return None, "sha1 不符，从零开始（进度=%.16s 现在=%.16s）" % (got, sha1)
    try:
        rsize = int(rec.get("size"))
    except (TypeError, ValueError):
        return None, "进度文件缺 size，从零开始"
    if rsize != int(size):
        return None, "大小不符，从零开始（进度=%s 现在=%s）" % (
            human_size(rsize), human_size(size))
    rchat = rec.get("chat_id")
    if chat_id is not None and rchat is not None and int(rchat) != int(chat_id):
        return None, "目标 chat 不符，从零开始（进度=%s 现在=%s）" % (rchat, chat_id)
    want_topic = int(topic_id or GENERAL_TOPIC)
    try:
        rtopic = int(rec.get("topic_id") or GENERAL_TOPIC)
    except (TypeError, ValueError):
        return None, "进度文件 topic_id 坏了，从零开始"
    if rtopic != want_topic:
        return None, "目标话题不符，从零开始（进度=%s 现在=%s）" % (rtopic, want_topic)
    try:
        rtotal = int(rec.get("part_total"))
    except (TypeError, ValueError):
        return None, "进度文件缺 part_total，从零开始"
    if rtotal != int(part_total):
        return None, "分片总数不符，从零开始（进度=%d 现在=%d，part 大小可能变了）" % (
            rtotal, part_total)
    if not rec.get("file_id"):
        return None, "进度文件缺 file_id，从零开始"
    raw = rec.get("done_parts")
    if not isinstance(raw, list):
        return None, "进度文件缺 done_parts，从零开始"
    done: set[int] = set()
    for v in raw:
        with contextlib.suppress(TypeError, ValueError):
            i = int(v)
            if 0 <= i < int(part_total):
                done.add(i)
    if len(done) > int(part_total):
        return None, "进度里分片越界，从零开始"
    if not done:
        return None, ""
    rec = dict(rec)
    rec["done_parts"] = sorted(done)
    return rec, ""


def auto_workers(rtt_ms: float) -> int:
    """按 RTT 自动定并发：RTT 越大，单块往返越慢，越需要多路填满管道。"""
    if rtt_ms > 200:
        return 16
    if rtt_ms >= 100:
        return 8
    return 4


async def measure_rtt(client, n: int = 10) -> float:
    """到 DC 的往返延迟（毫秒，取 n 次中位数）。"""
    from telethon.tl import functions
    samples: list[float] = []
    for i in range(n):
        t0 = time.monotonic()
        await client(functions.PingRequest(ping_id=i + 1))
        samples.append((time.monotonic() - t0) * 1000.0)
    samples.sort()
    return samples[len(samples) // 2]


def peer_id(entity) -> int | None:
    """稳定的会话 id（-100… 形式），用来核对续传目标是否同一个。"""
    try:
        from telethon import utils
        return utils.get_peer_id(entity)
    except Exception:
        return getattr(entity, "id", None)


async def upload_file_parallel(client, entity, path, *, caption: str = "",
                               workers: int = 4, part_size: int = PART_SIZE,
                               progress=None, name: str | None = None,
                               topic_id: int | None = None,
                               resume: bool = True, sha1: str | None = None,
                               info: dict | None = None,
                               offset: int = 0, length: int | None = None):
    """并发分片上传并把文件发到 entity。返回 (message, 上传耗时, 建消息耗时)。

    `client` 可以是一个 client，也可以是 client 列表：
    多连接时每个 part 轮流交给不同的连接发（同一个 file_id，服务端按账号存临时文件）。
    生产者按 part 顺序读盘（不在内存里放整个文件），
    队列 maxsize=workers*2 做背压；消费者是 workers 个协程，各发各的块。

    `resume=True` 时按 sha1 找续传进度：命中就沿用旧 file_id、只补没传的 part，
    每 N 个 part 落一次盘（N=并发路数），退出（含 Ctrl+C / 异常）前再落一次。
    CLI 与 GUI 都调这个函数，续传逻辑只有这一份。

    `offset` / `length`：只上传文件的这一段（分卷上传用）。给 length 时 `size` 与
    part_count 都按这一段算，Md5/InputFile 也只覆盖这一段，等于把「一个区间」
    当成完整文件发出去——不必先把卷拷到临时文件。
    """
    from telethon import types
    from telethon.errors import FloodWaitError
    from telethon.tl import functions

    clients = list(client) if isinstance(client, (list, tuple)) else [client]
    path = Path(path)
    total_bytes = path.stat().st_size
    offset = max(0, int(offset or 0))
    if length is None:
        size = max(0, total_bytes - offset)
    else:
        size = max(0, min(int(length), max(0, total_bytes - offset)))
    name = name or path.name
    part_count = max(1, math.ceil(size / part_size))
    is_big = size > SMALL_FILE
    md5 = hashlib.md5()
    total_workers = max(1, workers) * len(clients)

    # ---- 续传：核对进度，决定 file_id 与起始 done_parts ----
    chat_id = peer_id(entity)
    digest = sha1 if resume else None
    done_set: set[int] = set()
    file_id = random.getrandbits(63)
    if resume:
        if not digest:
            t_sha = time.monotonic()
            log("  计算 sha1 以便续传（%s）…" % human_size(size))
            digest = sha1_file(path, offset=offset, length=size)
            log("  sha1=%.16s…  用时 %.1fs" % (digest, time.monotonic() - t_sha))
        rec, rpath = resume_find(digest, name, size)
        rec, why = resume_validate(rec, sha1=digest, size=size,
                                   chat_id=chat_id, topic_id=topic_id,
                                   part_total=part_count)
        if why:
            log("  resume: %s" % why)
            if rpath is not None:
                with contextlib.suppress(Exception):
                    rpath.unlink()          # 对不上就把旧进度丢掉，别留着误导下一次
            resume_clear(digest)
        if rec:
            file_id = int(rec["file_id"])
            done_set = set(rec["done_parts"])
            have = sum(part_len(i, size, part_size) for i in done_set)
            log("  resume: 已传 %d/%d parts（%s）沿用 file_id=%d，只补剩下的"
                % (len(done_set), part_count, human_size(have), file_id))
    resumed_n = len(done_set)

    queue: asyncio.Queue = asyncio.Queue(maxsize=max(2, total_workers * 2))
    state = {"parts": resumed_n,
             "bytes": sum(part_len(i, size, part_size) for i in done_set)}
    errors: list[BaseException] = []
    lock = asyncio.Lock()
    flush_every = max(1, total_workers)      # 每 N 个 part 落一次盘
    last_flush = [time.monotonic()]

    def snapshot() -> dict:
        return {
            "file_sha1": digest,
            "size": size,
            "name": name,
            "chat_id": chat_id,
            "topic_id": int(topic_id or GENERAL_TOPIC),
            "file_id": file_id,
            "part_total": part_count,
            "part_size": part_size,
            "done_parts": sorted(done_set),
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def flush(force: bool = False) -> None:
        if not (resume and digest) or not done_set:
            return
        if not force and (time.monotonic() - last_flush[0]) < 1.5:
            return
        last_flush[0] = time.monotonic()
        resume_write(digest, snapshot())

    async def producer() -> None:
        with open(path, "rb") as f:
            for idx in range(part_count):
                f.seek(offset + idx * part_size)
                data = f.read(part_size)
                if not data:
                    break
                if not is_big:
                    md5.update(data)        # 小文件整体 md5，已传的块也得读一遍
                if idx in done_set:
                    continue
                await queue.put((idx, data))
        for _ in range(total_workers):
            await queue.put(None)

    async def consumer(cli) -> None:
        while True:
            item = await queue.get()
            if item is None:
                return
            idx, data = item
            for attempt in range(6):
                try:
                    if is_big:
                        ok = await cli(functions.upload.SaveBigFilePartRequest(
                            file_id, idx, part_count, data))
                    else:
                        ok = await cli(functions.upload.SaveFilePartRequest(
                            file_id, idx, data))
                    if not ok:
                        raise RuntimeError("part %d 被服务端拒绝" % idx)
                    break
                except FloodWaitError as e:
                    wait = int(getattr(e, "seconds", 1)) + 2
                    log("\n  限速：等 %ds（part %d）" % (wait, idx))
                    await asyncio.sleep(wait)
                except Exception as e:                      # 网络抖动重试
                    if attempt >= 5:
                        errors.append(e)
                        return
                    await asyncio.sleep(0.4 * (attempt + 1))
            async with lock:
                state["parts"] += 1
                state["bytes"] += len(data)
                done_set.add(idx)
                done_b = state["bytes"]
                nparts = state["parts"]
            if progress:
                progress(done_b, size)
            if resume and digest and (nparts % flush_every == 0):
                flush()

    t_up0 = time.monotonic()
    prod = asyncio.create_task(producer())
    cons = [asyncio.create_task(consumer(cli))
            for cli in clients for _ in range(max(1, workers))]
    try:
        await asyncio.gather(prod, *cons)
    finally:
        for c in cons + [prod]:
            c.cancel()
        flush(force=True)                  # Ctrl+C / 异常也把进度落一次
    if errors:
        raise RuntimeError("上传失败：%s: %s" % (type(errors[0]).__name__, errors[0]))
    up_secs = time.monotonic() - t_up0

    if is_big:
        input_file = types.InputFileBig(file_id, part_count, name)
    else:
        input_file = types.InputFile(file_id, part_count, name, md5.hexdigest())

    t_msg0 = time.monotonic()
    try:
        msg = await send_media_to_topic(clients[0], entity, input_file, caption=caption,
                                        topic_id=topic_id)
    except Exception as e:
        if resume and digest:
            log("  resume: 建消息失败（%s: %s）—— 进度保留，重跑同一条命令再试一次"
                % (type(e).__name__, e))
        raise
    if resume and digest:
        resume_clear(digest)               # 传完（含建消息成功）就清进度
    if info is not None:
        info.update(file_id=file_id, part_total=part_count, part_size=part_size,
                    resumed_parts=resumed_n, sha1=digest or "",
                    offset=offset, length=size)
    return msg, up_secs, time.monotonic() - t_msg0


async def send_split_notice(client, entity, base: str, total: int, size: int = 0,
                            topic_id: int | None = None):
    """第一片旁边那条人话说明（纯文本，没有 document，所以不进文件列表）。"""
    kw = {}
    if topic_id and int(topic_id) != GENERAL_TOPIC:
        kw["reply_to"] = int(topic_id)
    return await client.send_message(entity, split_notice(base, total, size), **kw)


async def upload_file_auto(client, entity, path, *, dir_: str = "", extra: str = "",
                           caption: str | None = None, workers: int = 4,
                           part_size: int = PART_SIZE, progress=None,
                           topic_id: int | None = None, resume: bool = True,
                           info: dict | None = None):
    """上传一个本地文件；超过 SPLIT_PIECE 就自动分卷，用户眼里只有一个文件。

    分卷路径的关键点：
    * 不落临时文件——每卷直接按 offset/length 从**原文件**流式读（零额外磁盘）；
    * 整文件 sha256 只读一遍盘就算出来（和续传要的 sha1 同一次遍历），写进每卷 caption；
    * 第一片发出去后补一条人话说明消息，告诉用户「选任意一卷都会自动合并」；
    * 进度回调按**整文件**字节累计，所以 UI 上自始至终是一个任务、一条进度条。

    返回 (第一片 message, 传输秒, 建消息秒, 卷数)。
    """
    path = Path(path)
    size = path.stat().st_size
    base = path.name
    cap = caption if caption is not None else build_caption(dir_, extra)
    if size <= SPLIT_PIECE:
        msg, up, send = await upload_file_parallel(
            client, entity, path, caption=cap, workers=workers, part_size=part_size,
            progress=progress, topic_id=topic_id, resume=resume, info=info)
        return msg, up, send, 1

    plan = split_plan(size)
    total = len(plan)
    if progress:
        progress(0, size)                 # 先让 UI 挂上整文件总量，别显示成 0
    log("  大文件 %s %s：自动分 %d 卷（每卷 ≤%s，合并全自动）"
        % (base, human_size(size), total, human_size(plan[0][2])))
    sha1_all, sha256_all = digest_pair(path)
    log("  整文件 sha256=%s…（合并后按它校验）" % sha256_all[:16])

    acc = {"done": 0}
    first_msg = None
    up_total = 0.0
    send_total = 0.0
    made: list[dict] = []
    extra_txt = (extra or "").strip()
    for idx, off, ln in plan:
        part = split_part_name(base, idx, total)
        meta = split_meta_line(idx, total, base, size, sha256_all, ln)
        pcap = build_caption(dir_, meta + ("\n" + extra_txt if extra_txt else ""))
        log("  卷 %d/%d  %s  %s → %s" % (idx, total, part, human_size(off),
                                        human_size(off + ln)))

        def cb(got, tot, _base=acc["done"], _whole=size):
            if progress:
                progress(min(_whole, _base + int(got or 0)), _whole)

        msg, up, send = await upload_file_parallel(
            client, entity, path, caption=pcap, workers=workers, part_size=part_size,
            progress=cb, name=part, topic_id=topic_id, resume=resume,
            sha1=sha1_file(path, offset=off, length=ln), info=info,
            offset=off, length=ln)
        acc["done"] += ln
        up_total += up
        send_total += send
        first_msg = first_msg or msg
        made.append({"idx": idx, "msg_id": msg.id, "name": part, "size": ln})
        split_state_write(sha256_all, {
            "name": base, "size": size, "sha256": sha256_all, "total": total,
            "topic_id": int(topic_id or GENERAL_TOPIC), "parts": made,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        if idx == 1:
            with contextlib.suppress(Exception):
                await send_split_notice(client, entity, base, total, size, topic_id)
    if progress:
        progress(size, size)
    if info is not None:
        info.update(split_total=total, split_sha256=sha256_all)
    return first_msg, up_total, send_total, total


def session_string(session: Path = SESSION) -> str:
    """把现有 SQLite session 导出成 StringSession 字符串（只含 auth key 与 DC）。

    用途：多连接上传。多个 TelegramClient 共用一个 session 文件会抢 SQLite，
    所以额外连接一律用内存里的 StringSession，不去碰磁盘上的会话。
    """
    from telethon.sessions import SQLiteSession, StringSession
    sq = SQLiteSession(str(session))
    try:
        return StringSession.save(sq)
    finally:
        sq.close()


async def open_extra_clients(args, count: int) -> list:
    """再连 count 个同账号的独立连接（每个走自己的 TCP 连接）。"""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    if count <= 0:
        return []
    api_id, api_hash = load_creds()
    proxy = resolve_proxy(args)
    ss = session_string()
    out = []
    for _ in range(count):
        cli = TelegramClient(StringSession(ss), api_id, api_hash,
                             **({"proxy": proxy} if proxy else {}))
        await cli.connect()
        out.append(cli)
    return out


async def close_clients(clients) -> None:
    for c in clients or []:
        with contextlib.suppress(Exception):
            await c.disconnect()


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------
def cmd_ls(args) -> int:
    tid = topic_arg(args)

    async def go():
        async with open_client(args) as client:
            entity = await resolve_entity(client, args.chat)
            entries = await fetch_entries(client, entity, limit=args.limit, topic_id=tid)
            present(client, entity, entries, args, tid)
            return 0
    return asyncio.run(go())


def present(client, entity, entries: list[Entry], args, topic_id: int | None = None) -> None:
    chat_label = chat_title(entity)
    if getattr(args, "json", False):
        payload = {
            "chat": chat_label,
            "chat_id": getattr(entity, "id", None),
            "topic": topic_name(topic_id) if topic_id is not None else None,
            "topic_id": topic_id,
            "count": len(entries),
            "total_size": sum(e.size for e in entries),
            "topics": {topic_name(k): [e.as_dict() for e in v]
                       for k, v in group_by_topic(entries).items()},
            "dirs": {k or "": [e.as_dict() for e in v] for k, v in group_by_dir(entries).items()},
            "files": [e.as_dict() for e in entries],
        }
        log(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    scope = f"话题 {topic_name(topic_id)}（{topic_id}）" if topic_id is not None else "全桶"
    if not entries:
        log(f"{chat_label}  {scope}：没有文件消息。")
        return
    log(f"{chat_label}  {scope}  共 {len(entries)} 个文件，"
        f"{human_size(sum(e.size for e in entries))}")
    for tid, items in group_by_topic(entries).items():
        log("")
        log(f"[{topic_name(tid)}] {len(items)} 个 / {human_size(sum(i.size for i in items))}")
        for e in items:
            log("  %-8s %-10s %-16s %s" % (f"#{e.msg_id}", human_size(e.size),
                                           _fmt_dt(e.date), e.name))
            log("  %-8s %s" % ("", tg_link(entity, e.msg_id)))
            if e.dir:
                log("  %-8s dir=%s" % ("", e.dir))
            if e.caption:
                log("  %-8s caption: %s" % ("", e.caption.replace("\n", " ")[:80]))


def chat_title_short(chat: str) -> str:
    """顶部身份行旁边那点位置只放短标题：窄窗口也不挤。"""
    chat = str(chat or "")
    if chat == "me":
        return "会话：Saved Messages"
    return "会话：%s" % (chat if len(chat) <= 32 else chat[:30] + "…")


# --------------------------------------------------------------------------
# 「使用 Telegram 登录（手机确认）」：扫码 / 深链
# --------------------------------------------------------------------------
# 事实（已实测）：Telegram 没有能给第三方桌面客户端发放「会话」的 OAuth / Login Widget。
# 那个 Widget 只给 id + 名字，拿不到能上传文件的 MTProto 会话；想拿到 session 只有一条路
# —— 已经登录的手机点确认（扫码 / 深链是同一个令牌的两种投递方式）。
TG_LOGIN_GROUP_TEXT = "使用 Telegram 登录（手机确认）"
TG_LOGIN_GROUP_WHY = (
    "Telegram 没有能给第三方桌面客户端发放会话的 OAuth / Login Widget —— 那个只能拿到"
    "id 和名字，拿不到能上传文件的 MTProto 会话。所以「使用 Telegram 登录」在本程序里的"
    "正确形态就是手机确认：扫二维码，或复制 tg://login?token=… 链接到手机 Telegram 里打开。")
TG_CODE_NOTE_TEXT = (
    "若手机 Telegram 已登录同一账号，验证码会发到 Telegram 官方服务号，"
    "且 Telegram 可能不发短信（next_type=None）。")
TG_DESKTOP_NOTE_TEXT = (
    "检测到本机 Telegram Desktop，但本程序不读取它的数据（需要额外的第三方库且风险高）。")


def tg_desktop_tdata_dir() -> Path | None:
    """本机 Telegram Desktop 的 tdata 目录（只判断「装了没」，绝不读里面的内容）。"""
    appdata = os.environ.get("APPDATA") or ""
    if not appdata:
        return None
    return Path(appdata) / "Telegram Desktop" / "tdata"


def tg_desktop_detected() -> bool:
    """%APPDATA%\\Telegram Desktop\\tdata 在不在 —— 只用来显示一行提示。"""
    p = tg_desktop_tdata_dir()
    if p is None:
        return False
    try:
        return p.is_dir()
    except OSError:
        return False


def deep_link_token(url: str) -> str:
    """tg://login?token=XXXX → 'XXXX'（telethon 的 qr.url 就是这个形态）。取不到给空串。"""
    s = str(url or "").strip()
    if not s:
        return ""
    m = re.search(r"[?&]token=([^&\s]+)", s)
    return m.group(1) if m else ""


def tg_login_deeplink(url: str) -> str:
    """二维码 URL 规约成手机能直接打开的深链：tg://login?token=<qr.token>。"""
    tok = deep_link_token(url)
    if tok:
        return "tg://login?token=" + tok
    return str(url or "").strip()


def logged_out_status_text(backup_name: str = "") -> str:
    """退出登录后状态栏唯一的说法：先说「未登录」，再说备份到哪（备份行为保留）。"""
    bak = str(backup_name or "").strip() or "无 —— 本来就没有 session"
    return "未登录 —— 已退出登录；session 已备份为 %s" % bak


def logged_out_problems(snap: dict) -> list[str]:
    """逐项断言「退出后界面是空的」；返回不通过的项（空 list = 全干净）。"""
    bad: list[str] = []
    if int(snap.get("tree_files_rows") or 0):
        bad.append("文件列表仍有 %s 行" % snap.get("tree_files_rows"))
    dirs = list(snap.get("tree_dirs_text") or [])
    n_dirs = max(int(snap.get("tree_dirs_rows") or 0), len(dirs))
    if n_dirs > 1:
        bad.append("左侧仍有 %d 个话题" % n_dirs)
    for t in dirs:
        text = str(t or "")
        if re.search(r"\d", text) or not text.startswith("（未登录"):
            bad.append("左侧残留上一个会话：%r" % text)
    for key, label in (("lbl_match", "命中 X / 共 Y"), ("lbl_count", "N 个文件 / 大小"),
                       ("lbl_chat", "会话名")):
        if str(snap.get(key) or "").strip():
            bad.append("%s 未清空：%r" % (label, snap.get(key)))
    if str(snap.get("search") or "").strip():
        bad.append("搜索框仍有 %r" % snap.get("search"))
    status = str(snap.get("status") or "")
    if "未登录" not in status:
        bad.append("状态栏没写「未登录」：%r" % status)
    if "已备份为" not in status:
        bad.append("状态栏没写备份文件名：%r" % status)
    if not str(snap.get("btn_login_manager") or ""):
        bad.append("「登录」按钮没回到界面")
    return bad


def chat_title(entity) -> str:
    name = getattr(entity, "title", None)
    if not name:
        first = getattr(entity, "first_name", "") or ""
        last = getattr(entity, "last_name", "") or ""
        name = (first + " " + last).strip() or getattr(entity, "username", "") or "me"
    kind = chat_kind(entity)
    eid = getattr(entity, "id", "?")
    if kind == "user":
        return f"{name}（Saved Messages / 用户 {eid}）"
    return f"{name}（{kind} {eid}）"


def cmd_put(args) -> int:
    if getattr(args, "clean", False):
        n = resume_purge()
        log("清理 %d 天前的续传残留：删了 %d 个（%s）" % (RESUME_KEEP_DAYS, n, RESUME_DIR))
        if not args.paths:
            return 0
    paths = [Path(p) for p in (args.paths or [])]
    if not paths:
        raise SystemExit("put 需要至少一个文件路径（或 --clean）")
    for p in paths:
        if not p.exists():
            raise SystemExit(f"本地文件不存在：{p}")
    tid = topic_arg(args)
    if getattr(args, "no_resume", False):
        log("--no-resume：忽略已有进度，从零开始")
    # caption 兼容老约定：dir= 还写，但归属以 topic 为准

    async def go():
        async with open_client(args) as client:
            entity = await resolve_entity(client, args.chat)
            log(f"→ {chat_title(entity)}  话题={topic_name(tid)}（{tid if tid else GENERAL_TOPIC}）  目录={norm_dir(args.dir) or '(root)'}")
            wk = int(getattr(args, "workers", 0) or 0)
            if wk <= 0:
                rtt = await measure_rtt(client, 10)
                wk = auto_workers(rtt)
                log("  RTT 中位数 %.0f ms → 自动并发 %d 路（想要别的值：--workers N）"
                    % (rtt, wk))
            else:
                log("  并发 %d 路（--workers）" % wk)
            nconn = max(1, int(getattr(args, "conns", 1) or 1))
            extras = []
            if nconn > 1:
                log("  多连接：额外开 %d 条 TCP 连接（单连接被限速时才有用）" % (nconn - 1))
                extras = await open_extra_clients(args, nconn - 1)
            pool = [client] + extras
            ok = 0
            try:
                ok = await _put_loop(args, pool, entity, paths, norm_dir(args.dir),
                                     (args.caption or ""), wk, tid)
            finally:
                await close_clients(extras)
            log(f"共上传 {ok} 个文件。")
            return 0
    return asyncio.run(go())


async def _put_loop(args, pool, entity, paths, dir_: str, extra: str, wk: int,
                    topic_id: int | None = None) -> int:
    ok = 0
    for p in paths:
        if p.is_dir():
            log(f"跳过目录 {p}（文件夹走 gui 的上传文件夹，或自己遍历）")
            continue
        size = p.stat().st_size
        # 超过单卷上限就自动分卷：不拦、不弹「需要 Premium」，用户不用做任何事
        if size > SPLIT_PIECE:
            log("  %s 有 %s，自动分成 %d 卷（卷名…partNN.tgshelf，下载时自动合并）"
                % (p.name, human_size(size), len(split_plan(size))))
        log(f"上传 {p.name}  {human_size(size)} → {topic_name(topic_id)}")
        prog = Progress("上传", size)
        t0 = time.monotonic()
        info: dict = {}
        try:
            msg, up_secs, send_secs, vols = await upload_file_auto(
                pool, entity, p, dir_=dir_, extra=extra, workers=wk,
                part_size=PART_SIZE, progress=prog, topic_id=topic_id,
                resume=not getattr(args, "no_resume", False), info=info,
            )
        finally:
            prog.close()
        dt = time.monotonic() - t0
        reached = size                     # 本地真实字节数：服务端 file.size 会按块虚高
        log("  完成 %s  用时 %.1fs  平均 %s  msg_id=%d  落在话题=%s(%d)%s%s" % (
            human_size(reached), dt, human_speed(size / max(dt, 1e-6)), msg.id,
            topic_name(msg_topic_id(msg)), msg_topic_id(msg),
            "  共 %d 卷" % vols if vols > 1 else "",
            "  续传跳过 %d parts" % info["resumed_parts"] if info.get("resumed_parts") else ""))
        log("  parts=%d × %d KB  并发 %d 路 × %d 连接  传输 %.1fs（%s）  建消息 %.2fs" % (
            max(1, math.ceil(size / PART_SIZE)), PART_SIZE_KB, wk, len(pool),
            up_secs, human_speed(size / max(up_secs, 1e-6)), send_secs))
        log("  链接 %s" % tg_link(entity, msg.id))
        ok += 1
        if args.sleep:
            await asyncio.sleep(args.sleep)
    return ok


def cmd_get(args) -> int:
    tid = topic_arg(args)

    async def go():
        async with open_client(args) as client:
            entity = await resolve_entity(client, args.chat)
            entries = await fetch_entries(client, entity, limit=None, topic_id=tid)
            e = pick_entry(entries, args.target)
            dest = Path(args.dest or DEFAULT_DEST).expanduser().resolve()
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / e.name
            log(f"下载 [{e.msg_id}] {e.name}  {human_size(e.size)}  "
                f"话题={e.topic}"
                + (f"  共 {e.split_total} 卷（自动合并）" if e.parts else "")
                + f" → {target}")
            prog = Progress("下载", e.size)
            t0 = time.monotonic()
            try:
                final, size, digest = await download_entry(
                    client, entity, e, dest, workers=4, progress=prog)
            finally:
                prog.close()
            dt = time.monotonic() - t0
            expect = int(e.size or size)
            digest = digest or sha256_file(final)
            log("  用时 %.1fs  平均 %s" % (dt, human_speed(size / max(dt, 1e-6))))
            log("  大小 %s（远端 %s）%s" % (human_size(size), human_size(expect),
                                          "一致" if size == expect else "不一致！"))
            log("  sha256 %s" % digest)
            if size != expect:
                log("  ! 大小不一致，文件可能不完整，重跑 get 再试")
                return 3
            return 0
    return asyncio.run(go())


def cmd_share(args) -> int:
    async def go():
        async with open_client(args) as client:
            entity = await resolve_entity(client, args.chat)
            kind = chat_kind(entity)
            link = tg_link(entity, int(args.msg_id))
            log(link)
            if kind == "user":
                eid = getattr(entity, "id", 0)
                log("tg://openmessage?user_id=%s&message_id=%s" % (eid, args.msg_id))
                log("注：用户对话（含 Saved Messages）没有公开的 t.me/c 链接；上面第一条只是"
                    "按规则拼出来的路径，在浏览器里打不开。在 Telegram 客户端里用转发即可。")
            return 0
    return asyncio.run(go())


# --------------------------------------------------------------------------
# UI 偏好 / 排序过滤 / 视觉变量（换一套自己的 UI 风格：只改 THEME 这一处）
# --------------------------------------------------------------------------
SORT_COLS = ("name", "size", "date")

THEME = {
    "accent": "#2f6feb", "accent_fg": "#ffffff",      # 主色 / 选中前景
    "fg": "#1f2328", "muted": "#6b7280",              # 正文 / 次要文字
    "bg": "#f6f7f9", "panel": "#ffffff", "border": "#d8dbe0",
    "danger": "#c0392b",
    "radius": 6, "pad": 8, "gap": 6, "rowheight": 24,  # 圆角 / 间距 / 行高
    "font": ("Microsoft YaHei UI", 9),
    "font_bold": ("Microsoft YaHei UI", 9, "bold"),
    "font_small": ("Microsoft YaHei UI", 8),
}


def apply_theme(root) -> str:
    """把 THEME 落到 ttk.Style：颜色 / 字号 / 行高 / 选中色都在 THEME 里改。"""
    from tkinter import ttk
    style = ttk.Style(root)
    for name in ("vista", "winnative", "clam"):
        try:
            style.theme_use(name)
            break
        except Exception:
            continue
    with contextlib.suppress(Exception):
        root.configure(bg=THEME["bg"])
        style.configure("Treeview", rowheight=THEME["rowheight"], font=THEME["font"],
                        fieldbackground=THEME["panel"], background=THEME["panel"],
                        foreground=THEME["fg"])
        style.configure("Treeview.Heading", font=THEME["font_bold"])
        style.map("Treeview", background=[("selected", THEME["accent"])],
                  foreground=[("selected", THEME["accent_fg"])])
        style.configure("Status.TLabel", font=THEME["font_small"], foreground=THEME["muted"])
        style.configure("Muted.TLabel", font=THEME["font_small"], foreground=THEME["muted"])
        style.configure("Accent.TButton", font=THEME["font_bold"])
    return ("theme=%s accent=%s radius=%d pad=%d gap=%d rowheight=%d font=%s"
            % (style.theme_use(), THEME["accent"], THEME["radius"], THEME["pad"],
               THEME["gap"], THEME["rowheight"], THEME["font"][0]))


def ui_settings_load() -> dict:
    """读 state/ui_settings.json；缺字段用默认值补齐，坏文件就当默认。"""
    data = dict(UI_SETTINGS_DEFAULT)
    try:
        raw = json.loads(UI_SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update(raw)
    except Exception:
        pass
    dest = str(data.get("dest") or "").strip()
    data["dest"] = (str(Path(os.path.expandvars(dest)).expanduser())
                    if dest else str(DEFAULT_DEST))
    data["sort_col"] = data["sort_col"] if data.get("sort_col") in SORT_COLS else "date"
    data["sort_desc"] = bool(data.get("sort_desc", True))
    data["confirm_download"] = bool(data.get("confirm_download", True))
    return data


def ui_settings_save(**kv) -> dict:
    """合并写回（只覆盖传进来的键）。返回写后的完整 dict —— 调用方可以读回验证。"""
    data = ui_settings_load()
    data.update({k: v for k, v in kv.items() if v is not None})
    try:
        UI_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        UI_SETTINGS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        log("保存 %s 失败：%s" % (UI_SETTINGS_FILE, e))
    return data


def _sort_value(e: Entry, col: str):
    if col == "size":
        return int(e.size or 0)
    if col == "date":
        return e.date.timestamp() if e.date else 0.0
    return (e.name or "").lower()


def sort_entries(entries, col: str = "date", desc: bool = True):
    """纯前端排序：数据早就在 entries 里，点表头只重排，不重新拉取。"""
    col = col if col in SORT_COLS else "date"
    return sorted(entries, key=lambda e: (_sort_value(e, col), e.msg_id),
                  reverse=bool(desc))


def filter_entries(entries, query: str):
    """本地过滤：文件名子串，忽略大小写。query 为空 = 原样返回。"""
    q = (query or "").strip().lower()
    if not q:
        return list(entries)
    return [e for e in entries if q in (e.name or "").lower()]


class DownloadCancelled(Exception):
    """用户点了「取消」：分片循环立刻停，.part 清掉。"""


async def download_file_parallel(client, msg, dest, *, name: str, size: int = 0,
                                 workers: int = 4, request_size: int = PART_SIZE,
                                 progress=None, cancel=None):
    """分片并行下载到 dest/name.part，收完改名成最终文件。

    和上传的 upload_file_parallel 对称：workers 个协程各领一段 offset 区间，
    用 client.iter_download(offset=, limit=) 顺序收块；asyncio 单线程里
    seek+write 之间没有 await，所以多个协程写同一个句柄不会交错。

    `cancel`（threading.Event）被 set 就抛 DownloadCancelled —— 这才是「真正中断
    当前分片循环」；退出路径统一走 finally：关句柄 + 删 .part（等价于上传侧
    resume_clear 的清理，不另造一套进度文件）。返回 (最终路径, 字节数)。
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / name
    part = dest / (name + ".part")
    total = int(size or getattr(getattr(msg, "file", None), "size", 0) or 0)
    chunk = max(64 * 1024, int(request_size or PART_SIZE))
    nseg = max(1, min(int(workers or 1), math.ceil(total / chunk))) if total > 0 else 1
    seg_len = math.ceil((total / nseg) / chunk) * chunk if total > 0 else 0
    segs = []
    for i in range(nseg):
        if total > 0:
            off = i * seg_len
            ln = max(0, min(seg_len, total - off))
        else:
            off, ln = 0, 0
        if ln or total <= 0:
            segs.append((off, ln))
    state = {"done": 0}
    t0 = time.monotonic()
    fh = open(part, "wb")
    try:
        async def one(off: int, ln: int) -> None:
            got = 0
            async for buf in client.iter_download(msg, offset=off, limit=(ln or None),
                                                  request_size=chunk):
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled("已取消")
                if ln and got + len(buf) > ln:
                    buf = buf[:ln - got]
                if not buf:
                    break
                fh.seek(off + got)
                fh.write(buf)
                got += len(buf)
                state["done"] += len(buf)
                if progress:
                    progress(state["done"], total, time.monotonic() - t0)
                if ln and got >= ln:
                    break
                await asyncio.sleep(0)

        await asyncio.gather(*(one(off, ln) for off, ln in segs))
        fh.flush()
    except BaseException:
        fh.close()
        with contextlib.suppress(Exception):
            part.unlink()
        raise
    fh.close()
    got_size = part.stat().st_size
    if total and got_size != total:
        # InputFileBig 不带 size，服务端按「块数 × 512 KB」推算 file.size：文件大小
        # 不是 512 KB 整数倍时那个值会虚高（差值 < 1 块）。实际数据到 got_size 就
        # 结束了，这种情况按真实字节数接受，否则所有非整块文件都会被判「不完整」。
        if 0 < got_size < total and total % chunk == 0 and (total - got_size) < chunk:
            total = got_size
        else:
            with contextlib.suppress(Exception):
                part.unlink()
            raise RuntimeError("下载不完整：%d / %d 字节" % (got_size, total))
    if final.exists():
        final.unlink()
    part.replace(final)
    return final, got_size


async def download_split(client, entity, entry, dest, *, workers: int = 4,
                         progress=None, cancel=None, retries: int = 3):
    """一组卷 → 临时目录 → 按序合并 → 校验整文件 sha256 → 输出单个文件。

    * 每卷下到 dest/.tgshelf-dl-<sha12>/ 里，失败重试 retries 次（FloodWait 由
      iter_download 内部处理，这里只管网络抖动）；
    * 合并边读边写边算 sha256，和 caption 里记的整文件 sha256 比对——这是「用户
      不用管」的底线：拼错了必须报错，不能给一个看着完整的坏文件；
    * 取消：下载的每块、合并的每块都查 cancel，抛 DownloadCancelled；
      finally 里临时目录与同名 .part 一起清掉，不留残渣。

    返回 (最终路径, 字节数, sha256)。
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    parts = sorted(entry.parts or [], key=lambda e: int(e.split_idx or 0))
    if not parts:
        raise RuntimeError("这不是一组完整的分卷：%s" % entry.name)
    plen = [int(p.split_bytes or 0) or int(p.size or 0) for p in parts]
    total = int(entry.split_size or 0) or sum(plen)
    want_sha = (entry.split_sha256 or "").lower()
    tmp = dest / (SPLIT_DL_TMPFMT % ((want_sha[:12] if want_sha else "") or "tmp"))
    final = dest / entry.name
    out_part = dest / (entry.name + ".part")

    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled("已取消")

    acc = {"done": 0}
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        for i, p in enumerate(parts):
            check()
            msg = await client.get_messages(entity, ids=p.msg_id)
            if msg is None:
                raise RuntimeError("取不到第 %d 卷（msg %d，可能已被删除）"
                                   % (p.split_idx, p.msg_id))
            for attempt in range(max(1, int(retries))):
                def cb(d, t, e, _b=acc["done"]):
                    if progress:
                        progress(min(total, _b + int(d or 0)), total)

                try:
                    await download_file_parallel(
                        client, msg, tmp, name=p.name, size=plen[i],
                        workers=workers, cancel=cancel, progress=cb)
                    break
                except DownloadCancelled:
                    raise
                except Exception as e:
                    if attempt >= retries - 1:
                        raise
                    check()
                    log("  第 %d 卷失败（%s: %s），%.1fs 后重试（%d/%d）"
                        % (p.split_idx, type(e).__name__, e, 0.8 * (attempt + 1),
                           attempt + 1, retries - 1))
                    await asyncio.sleep(0.8 * (attempt + 1))
            acc["done"] += plen[i]
            check()
        h = hashlib.sha256()
        written = 0
        with open(out_part, "wb") as out:
            for p in parts:
                src = tmp / p.name
                with open(src, "rb") as f:
                    while True:
                        check()
                        b = f.read(4 << 20)
                        if not b:
                            break
                        h.update(b)
                        out.write(b)
                        written += len(b)
        got_sha = h.hexdigest()
        if total and written != total:
            raise RuntimeError("合并后大小不符：%d / %d 字节" % (written, total))
        if want_sha and got_sha != want_sha:
            raise RuntimeError("合并后 sha256 不符（期望 %s… 实际 %s…）"
                               % (want_sha[:16], got_sha[:16]))
        check()
        if final.exists():
            final.unlink()
        out_part.replace(final)
        split_state_clear(want_sha)          # 这一组已经安全落地，本地兜底记录可以撤了
        return final, written, got_sha
    except BaseException:
        with contextlib.suppress(Exception):
            out_part.unlink()
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def download_entry(client, entity, entry, dest, *, workers: int = 4,
                         progress=None, cancel=None):
    """统一入口：分卷组自动「逐卷下 → 合并 → 校验」，单文件走原来的并行下载。

    返回 (最终路径, 字节数, sha256)；分卷组的 sha256 是合并后的整文件 sha256。
    """
    if entry.parts:
        return await download_split(client, entity, entry, dest, workers=workers,
                                    progress=progress, cancel=cancel)
    msg = await client.get_messages(entity, ids=entry.msg_id)
    if msg is None:
        raise RuntimeError("取不到消息 %d（可能已被删除）" % entry.msg_id)
    final, got = await download_file_parallel(
        client, msg, dest, name=entry.name, size=entry.size,
        workers=workers, progress=progress, cancel=cancel)
    return final, got, ""


@dataclass
class DownloadJob:
    """下载队列里的一项（排队 / 下载中 / 完成 / 已取消 / 失败）。"""
    entry: Entry
    dest: Path
    state: str = "排队"
    done: int = 0
    total: int = 0
    started: float = 0.0
    note: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def name(self) -> str:
        return self.entry.name

    def speed(self) -> float:
        dt = (time.monotonic() - self.started) if self.started else 0.0
        return (self.done / dt) if dt > 0.2 else 0.0

    def eta(self) -> str:
        spd = self.speed()
        if not spd or not self.total or self.done >= self.total:
            return "--"
        return "%ds" % max(0, int((self.total - self.done) / spd))

    def line(self) -> str:
        if self.state in ("下载中", "合并中"):
            pct = (self.done / self.total * 100.0) if self.total else 0.0
            tag = "  合并中" if self.state == "合并中" else ""
            return "%s%s  %.1f%%  %s / %s  %s  剩 %s" % (
                self.name, tag, pct, human_size(self.done),
                human_size(self.total or self.entry.size),
                human_speed(self.speed()), self.eta())
        return "%s（%s）" % (self.name, self.state)


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
def gui_build(app):
    import tkinter as tk
    from tkinter import ttk

    root = app.root
    root.title("TG网盘 — Telegram 网盘")
    app.geometry_note = fit_window(root, want=(1000, 600), minimum=(760, 460))
    app.theme_note = apply_theme(root)

    # ---- 第一行：动作（左） + 身份区（右；已登录就不出现登录按钮）----
    top = ttk.Frame(root, padding=(THEME["pad"], THEME["gap"]))
    top.pack(side="top", fill="x")

    app.btn_download = ttk.Button(top, text="下载", style="Accent.TButton",
                                  state="disabled", command=app.on_download_selected)
    app.btn_download.pack(side="left")
    app.btn_upload = ttk.Button(top, text="上传文件", command=app.on_upload_files)
    app.btn_upload.pack(side="left", padx=(THEME["gap"], 0))
    app.btn_upload_dir = ttk.Button(top, text="上传文件夹", command=app.on_upload_dir)
    app.btn_upload_dir.pack(side="left", padx=(THEME["gap"], 0))
    app.btn_refresh = ttk.Button(top, text="刷新", command=app.on_refresh)
    app.btn_refresh.pack(side="left", padx=(THEME["gap"], 0))
    app.btn_all = ttk.Button(top, text="全部", command=app.on_show_all)
    app.btn_all.pack(side="left", padx=(THEME["gap"], 0))
    app.lbl_chat = ttk.Label(top, text=chat_title_short(app.chat), style="Muted.TLabel")
    app.lbl_chat.pack(side="left", padx=(12, 0))

    app.identity = ttk.Frame(top)
    app.identity.pack(side="right")
    app.btn_logout = ttk.Button(app.identity, text="退出登录", width=9,
                                command=app.on_logout)
    app.lbl_me = ttk.Label(app.identity, text="", style="Muted.TLabel")
    app.btn_login = ttk.Button(app.identity, text="登录", width=8, command=app.on_open_login)
    app.btn_login.pack(side="right")        # 先按「未登录」摆，check 完由 apply_login_state 切

    # ---- 第二行：搜索（本地过滤，输入即生效）----
    srow = ttk.Frame(root, padding=(THEME["pad"], 0, THEME["pad"], THEME["gap"] // 2))
    srow.pack(side="top", fill="x")
    ttk.Label(srow, text="搜索").pack(side="left")
    app.var_search = tk.StringVar(value="")
    app.ent_search = ttk.Entry(srow, textvariable=app.var_search, width=36)
    app.ent_search.pack(side="left", padx=(THEME["gap"], 0))
    app.ent_search.bind("<Escape>", lambda _e: app.on_clear_search())
    app.btn_clear = ttk.Button(srow, text="×", width=2, command=app.on_clear_search)
    app.btn_clear.pack(side="left", padx=(4, 0))
    app.var_search.trace_add("write", app.on_search_change)
    app.lbl_count = ttk.Label(srow, text="", style="Muted.TLabel")
    app.lbl_count.pack(side="right", padx=(12, 0))
    app.lbl_match = ttk.Label(srow, text="", style="Muted.TLabel")
    app.lbl_match.pack(side="right")

    # ---- 第三行：保存到（下载目录，持久化到 state/ui_settings.json）----
    drow = ttk.Frame(root, padding=(THEME["pad"], 0, THEME["pad"], THEME["gap"]))
    drow.pack(side="top", fill="x")
    ttk.Label(drow, text="保存到").pack(side="left")
    app.var_dest = tk.StringVar(value=str(app.dest))
    app.ent_dest = ttk.Entry(drow, textvariable=app.var_dest, state="readonly")
    app.ent_dest.pack(side="left", padx=(THEME["gap"], 0), fill="x", expand=True)
    app.btn_browse = ttk.Button(drow, text="更改…", command=app.on_pick_dest)
    app.btn_browse.pack(side="left", padx=(THEME["gap"], 0))
    app.btn_open = ttk.Button(drow, text="打开", width=6, command=app.on_open_dest)
    app.btn_open.pack(side="left", padx=(4, 0))

    # ---- 主体：左话题 / 右文件 ----
    body = ttk.Panedwindow(root, orient="horizontal")
    body.pack(side="top", fill="both", expand=True, padx=THEME["pad"], pady=(0, 4))

    left = ttk.Frame(body)
    body.add(left, weight=1)
    app.tree_dirs = ttk.Treeview(left, show="tree", selectmode="browse")
    app.tree_dirs.heading("#0", text="话题 (bucket.json)")
    app.tree_dirs.pack(fill="both", expand=True, side="left")
    sb1 = ttk.Scrollbar(left, orient="vertical", command=app.tree_dirs.yview)
    sb1.pack(side="right", fill="y")
    app.tree_dirs.configure(yscrollcommand=sb1.set)
    app.tree_dirs.bind("<<TreeviewSelect>>", app.on_dir_select)

    right = ttk.Frame(body)
    body.add(right, weight=3)
    cols = ("name", "size", "date", "id")
    app.tree_files = ttk.Treeview(right, columns=cols, show="headings", selectmode="browse")
    for c, text, w, anchor in (("name", "文件名", 420, "w"), ("size", "大小", 110, "e"),
                               ("date", "时间", 150, "w"), ("id", "msg_id", 80, "e")):
        if c in SORT_COLS:      # 「文件名 / 大小 / 时间」三个表头可点：切换升/降序
            app.tree_files.heading(c, text=text, command=lambda c=c: app.on_sort(c))
        else:
            app.tree_files.heading(c, text=text)
        app.tree_files.column(c, width=w, anchor=anchor, stretch=(c == "name"))
    app.tree_files.pack(fill="both", expand=True, side="left")
    sb2 = ttk.Scrollbar(right, orient="vertical", command=app.tree_files.yview)
    sb2.pack(side="right", fill="y")
    app.tree_files.configure(yscrollcommand=sb2.set)
    app.tree_files.bind("<<TreeviewSelect>>", app.on_file_select)
    app.tree_files.bind("<Double-1>", app.on_double_click)
    app.tree_files.bind("<Button-3>", app.on_context_menu)      # 右键菜单
    app.tree_files.bind("<Return>", lambda _e: app.on_download_selected())

    # ---- 底部：队列行（队列 N · 进行中 · 速度 · 剩余 + 取消） / 状态行 ----
    bottom = ttk.Frame(root, padding=(THEME["pad"], 4))
    bottom.pack(side="bottom", fill="x")
    qrow = ttk.Frame(bottom)
    qrow.pack(side="top", fill="x")
    app.var_queue = tk.StringVar(value="队列 0")
    app.lbl_queue = ttk.Label(qrow, textvariable=app.var_queue, style="Status.TLabel")
    app.lbl_queue.pack(side="left")
    app.btn_cancel = ttk.Button(qrow, text="取消", width=6, command=app.on_cancel_download)
    srow2 = ttk.Frame(bottom)
    srow2.pack(side="top", fill="x", pady=(2, 0))
    app.var_status = tk.StringVar(value="就绪")
    app.lbl_status = ttk.Label(srow2, textvariable=app.var_status, anchor="w")
    app.lbl_status.pack(side="left", fill="x", expand=True)
    app.progress = ttk.Progressbar(srow2, orient="horizontal", length=240,
                                   mode="determinate", maximum=100.0)
    app.progress.pack(side="right")
    return root


class GuiLoginIo(LoginIo):
    """后台线程跑登录，输入框弹在 Tk 主线程：主线程填完 → set event → 后台接着走。

    这样 GUI 用户全程不碰控制台，也和 `tgshelf login` 共用同一套流程。
    """

    def __init__(self, app):
        self.app = app

    def ask(self, text: str, secret: bool = False) -> str:
        from tkinter import simpledialog
        box: dict = {"v": None}
        done = threading.Event()

        def show():
            try:
                box["v"] = simpledialog.askstring(
                    "登录 Telegram", text, show="*" if secret else None,
                    parent=self.app.root)
            except Exception:
                box["v"] = None
            finally:
                done.set()

        self.app.root.after(0, show)
        done.wait()
        if box["v"] is None:
            raise LoginCancelled("输入框被关掉了")
        return str(box["v"]).strip()

    def info(self, text: str) -> None:
        self.app.status(text)


class LoginPanelIo(LoginIo):
    """登录面板的输入口：号码已由下拉 + 输入框拼好，验证码/两步密码在面板上等。

    后台线程（do_login）调 ask() → 主线程点亮面板上对应的行 → 用户点「提交」→ 唤醒。
    和 GuiLoginIo 的区别：不再弹 simpledialog（用户嫌「戳得四不像」）。
    """

    def __init__(self, panel):
        self.panel = panel

    def ask(self, text: str, secret: bool = False) -> str:
        if "手机号" in text:
            return self.panel.phone_e164()          # 面板里已经校验过，这里不弹框
        if "两步验证" in text:
            return self.panel.wait_input("password", text, secret=True)
        if "验证码" in text:
            return self.panel.wait_input("code", text, secret=secret)
        return self.panel.wait_input("text", text, secret=secret)

    def info(self, text: str) -> None:
        self.panel.set_hint(text)

    def notice(self, text: str) -> None:
        # 走主线程写进「登录状态」框：hint 行紧接着会被「验证码（Telegram 里刚收到的）：」覆盖
        write_log("login.txt", text)          # 界面 + 日志双写：事后能查到底发了什么
        self.panel.ui(lambda: self.panel.set_code_channel(text))
        # 「App 内消息」= 短信这条路 Telegram 已经关了：立刻指路扫码，不用干等 45 秒。
        # （45 秒后的二次引导在 wait_input → _arm_qr_nudge 里，所有验证码渠道共用。）
        if "App 内消息" in text or "别等短信" in text:
            def yell():
                self.panel.set_hint(
                    "码不会发短信：它只会出现在你手机 Telegram 里「Telegram」官方服务号那个对话。"
                    "如果你连那个对话里也看不到，就点「%s」，手机扫一下（不用码）。"
                    % self.panel.QR_BTN_TEXT, danger=True)
                with contextlib.suppress(Exception):
                    self.panel.btn_qr.configure(style="Accent.TButton")
                    self.panel.btn_qr.focus_set()
            self.panel.ui(yell)


class LoginPanel:
    """登录 Telegram 的面板（Toplevel）：国家下拉 + 号码 + 实时预览 + 官方入口 +
    api 凭据 + 「检查登录状态」三行诊断。

    规矩：颜色/字号只用 THEME，行列全用 grid 对齐；窗口用 fit_window 适配工作区。
    """

    QR_BOX = 300          # 二维码画布边长（像素）；显示时窗口高度按它预留
    QR_BTN_TEXT = "扫码登录"            # 「使用 Telegram 登录（手机确认）」的主按钮
    CODE_NUDGE_SECONDS = 45             # 这么多秒没收到码就提示切扫码
    BASE_H = 620                        # 没展开二维码时的理想高度（fit_window 按工作区夹）

    def __init__(self, app):
        import tkinter as tk
        from tkinter import ttk
        self.app = app
        self.root = app.root
        self.closed = False
        self.busy = False
        self.saved_api_id = 0
        self._wait: dict | None = None
        self._wait_event = threading.Event()

        self.win = tk.Toplevel(self.root)
        self.win.title("TG网盘 — 登录 / 检查登录状态")
        self.win.configure(bg=THEME["bg"])
        with contextlib.suppress(Exception):
            self.win.transient(self.root)
        self.geometry_note = fit_window(self.win, want=(600, self.BASE_H), minimum=(500, 440))
        self.theme_note = apply_theme(self.win)
        self.var_country = tk.StringVar(value=DEFAULT_COUNTRY)
        self.var_local = tk.StringVar(value="")
        self.var_preview = tk.StringVar(value="")
        self.var_api_id = tk.StringVar(value="")
        self.var_api_hash = tk.StringVar(value="")
        self.var_skip = tk.BooleanVar(value=False)
        self.var_code = tk.StringVar(value="")
        self.var_hint = tk.StringVar(value="")
        # 验证码渠道：Telegram 自己选渠道（已登录过的设备只给 SentCodeTypeApp，
        # 短信永远不来 —— 所以这条必须常驻显示，不能只写一次日志）。
        self.var_channel = tk.StringVar(
            value="验证码渠道：还没发送（发送后这里写明码推到哪：App 内消息 / 短信）")
        self._nudge_id = None          # 「N 秒没收到码 → 改用二维码」的定时器
        self._build()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.var_local.trace_add("write", self.refresh_preview)
        self.var_country.trace_add("write", self.refresh_preview)
        self.refresh_preview()
        self.load_saved_creds()

    # ---- 布局 -------------------------------------------------------------
    def _build(self) -> None:
        import tkinter as tk
        from tkinter import ttk
        pad, gap = THEME["pad"], THEME["gap"]
        body = ttk.Frame(self.win, padding=(pad, gap))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(3, weight=1)

        ttk.Label(body, text="登录 Telegram", font=THEME["font_bold"]).grid(
            row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(body, wraplength=500, style="Muted.TLabel",
                  text="国家/地区从下拉里选，号码只填数字 —— + 和国家码这里替你拼，"
                       "不用自己敲。").grid(row=1, column=0, columnspan=4, sticky="w",
                                            pady=(2, gap))

        ttk.Label(body, text="国家/地区").grid(row=2, column=0, sticky="w")
        self.cmb_country = ttk.Combobox(body, textvariable=self.var_country,
                                        state="readonly", width=18,
                                        values=country_choices())
        self.cmb_country.grid(row=2, column=1, sticky="we", padx=(gap, gap))
        ttk.Label(body, text="手机号").grid(row=2, column=2, sticky="e")
        self.ent_local = ttk.Entry(body, textvariable=self.var_local, width=22)
        self.ent_local.grid(row=2, column=3, sticky="we", padx=(gap, 0))

        self.lbl_preview = ttk.Label(body, textvariable=self.var_preview, style="Muted.TLabel")
        self.lbl_preview.grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, gap))

        links = ttk.Frame(body)
        links.grid(row=4, column=0, columnspan=4, sticky="w")
        self.btn_official = ttk.Button(links, text="打开 Telegram 官方页面",
                                       command=self.open_web_telegram)
        self.btn_official.pack(side="left")
        self.lnk_apps = tk.Label(links, text="我没有 api_id / api_hash",
                                 fg=THEME["accent"], bg=THEME["bg"],
                                 cursor="hand2", font=THEME["font"])
        self.lnk_apps.pack(side="left", padx=(gap + 4, 0))
        self.lnk_apps.bind("<Button-1>", lambda _e: self.open_my_telegram())
        ttk.Label(body, wraplength=500, style="Muted.TLabel",
                  text="在那里建一个 app，把 api_id（数字）和 api_hash（32 位）填到下面。"
                  ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, gap))

        ttk.Label(body, text="api_id").grid(row=6, column=0, sticky="w")
        self.ent_api_id = ttk.Entry(body, textvariable=self.var_api_id, width=18)
        self.ent_api_id.grid(row=6, column=1, sticky="we", padx=(gap, gap))
        ttk.Label(body, text="api_hash").grid(row=6, column=2, sticky="e")
        self.ent_api_hash = ttk.Entry(body, textvariable=self.var_api_hash, width=22,
                                      show="•")
        self.ent_api_hash.grid(row=6, column=3, sticky="we", padx=(gap, 0))

        self.chk_skip = ttk.Checkbutton(
            body, text="已有凭据，跳过（HKCU\\Environment 里已经存着）",
            variable=self.var_skip, command=self.on_skip_toggle)
        self.chk_skip.grid(row=7, column=0, columnspan=3, sticky="w", pady=(gap // 2, 0))
        self.btn_save_creds = ttk.Button(body, text="保存凭据", width=10,
                                         command=self.on_save_creds)
        self.btn_save_creds.grid(row=7, column=3, sticky="e", pady=(gap // 2, 0))

        code_row = ttk.Frame(body)
        code_row.grid(row=8, column=0, columnspan=4, sticky="we", pady=(gap, 0))
        ttk.Label(code_row, text="验证码 / 两步密码").pack(side="left")
        self.ent_code = ttk.Entry(code_row, textvariable=self.var_code, width=16,
                                  state="disabled")
        self.ent_code.pack(side="left", padx=(gap, 0))
        self.ent_code.bind("<Return>", lambda _e: self.on_submit_input())
        # 渠道行 + 两条常驻静态说明：App 推送 / 短信 / 未知，一行说清「码去哪拿」；
        # 下面两条是已经实测过的结论，直接写在面板上，省得用户对着手机等短信。
        notes = ttk.Frame(body)
        notes.grid(row=12, column=0, columnspan=4, sticky="we", pady=(2, 0))
        self.lbl_channel = ttk.Label(notes, textvariable=self.var_channel,
                                     style="Muted.TLabel", wraplength=520,
                                     justify="left")
        self.lbl_channel.pack(anchor="w", fill="x")
        self.lbl_code_note = ttk.Label(notes, text=TG_CODE_NOTE_TEXT,
                                       style="Muted.TLabel", wraplength=520,
                                       justify="left")
        self.lbl_code_note.pack(anchor="w", fill="x", pady=(2, 0))
        # 本机装了 Telegram Desktop 只加一行提示，绝不导入它的 tdata
        self.lbl_desktop_note = ttk.Label(notes, text=TG_DESKTOP_NOTE_TEXT,
                                          style="Muted.TLabel", wraplength=520,
                                          justify="left")
        self.desktop_detected = tg_desktop_detected()
        if self.desktop_detected:
            self.lbl_desktop_note.pack(anchor="w", fill="x", pady=(2, 0))

        acts = ttk.Frame(body)
        acts.grid(row=9, column=0, columnspan=4, sticky="we", pady=(gap, 2))
        # ① 验证码登录（老通道，行为不变）+ 只验 session
        code_line = ttk.Frame(acts)
        code_line.pack(side="top", fill="x")
        ttk.Label(code_line, text="验证码登录", font=THEME["font_bold"]).pack(side="left")
        self.btn_send = ttk.Button(code_line, text="发送验证码并登录",
                                   style="Accent.TButton", command=self.on_send_code)
        self.btn_send.pack(side="left", padx=(gap, 0))
        self.btn_submit = ttk.Button(code_line, text="提交", width=10, state="disabled",
                                     command=self.on_submit_input)
        self.btn_submit.pack(side="left", padx=(gap, 0))
        self.btn_check = ttk.Button(code_line, text="检查登录状态", command=self.on_check_status)
        self.btn_check.pack(side="right")
        # ② 使用 Telegram 登录（手机确认）：扫码 / 深链 —— 唯一能拿到 MTProto 会话的通道
        tg_line = ttk.Frame(acts)
        tg_line.pack(side="top", fill="x", pady=(gap // 2, 0))
        ttk.Label(tg_line, text=TG_LOGIN_GROUP_TEXT,
                  font=THEME["font_bold"]).pack(side="left")
        self.btn_qr = ttk.Button(tg_line, text=self.QR_BTN_TEXT, command=self.on_qr_login)
        self.btn_qr.pack(side="left", padx=(gap, 0))
        self.btn_copy_link = ttk.Button(tg_line, text="复制登录链接", command=self.on_copy_link)
        self.btn_copy_link.pack(side="left", padx=(gap, 0))
        self.btn_open_link = ttk.Button(tg_line, text="打开链接", command=self.on_open_link)
        self.btn_open_link.pack(side="left", padx=(gap, 0))
        self.lbl_tg_why = ttk.Label(acts, text=TG_LOGIN_GROUP_WHY, style="Muted.TLabel",
                                    wraplength=520, justify="left")
        self.lbl_tg_why.pack(side="top", fill="x", pady=(2, 0))

        self.lbl_hint = ttk.Label(body, textvariable=self.var_hint, style="Muted.TLabel",
                                  wraplength=500, justify="left")
        self.lbl_hint.grid(row=10, column=0, columnspan=4, sticky="w", pady=(2, gap))

        # 二维码区域：默认隐藏（grid_remove），点「扫码登录」才出现
        self.frm_qr = ttk.Frame(body)
        self.frm_qr.grid(row=11, column=0, columnspan=4, sticky="we", pady=(2, gap))
        ttk.Label(self.frm_qr, text="扫码登录（不依赖短信 / 验证码）",
                  font=THEME["font_bold"]).pack(anchor="w")
        self.cv_qr = tk.Canvas(self.frm_qr, width=self.QR_BOX, height=self.QR_BOX,
                               bg="#ffffff", highlightthickness=1,
                               highlightbackground=THEME["border"])
        self.cv_qr.pack(anchor="w", pady=(2, 2))
        self.var_qr_url = tk.StringVar(value="")
        self.ent_qr_url = ttk.Entry(self.frm_qr, textvariable=self.var_qr_url, width=48)
        self.ent_qr_url.pack(anchor="w", fill="x")
        self.ent_qr_url.configure(state="readonly")   # 只读但可选中复制
        ttk.Label(self.frm_qr, wraplength=520, style="Muted.TLabel",
                  justify="left",
                  text="手机 Telegram → 设置 → 设备 → 扫码登录 → 扫上面的码。"
                       "不想扫就把链接复制走：手机 Telegram 里打开 tg://login?token=… 与扫码等效。"
                       "二维码 60 秒过期，面板会自动换新的；手机点确认后这里会写「已登录」。"
                  ).pack(anchor="w", pady=(2, 0))
        self.frm_qr.grid_remove()

        ttk.Label(body, text="登录状态", style="Muted.TLabel").grid(
            row=13, column=0, columnspan=4, sticky="w")
        self.txt_report = tk.Text(body, height=6, wrap="word",
                                  font=THEME["font_small"], bg=THEME["panel"],
                                  fg=THEME["fg"], relief="solid", bd=1,
                                  highlightthickness=0, padx=6, pady=4)
        self.txt_report.grid(row=14, column=0, columnspan=4, sticky="nsew", pady=(2, 0))
        self.show_status_lines(
            ["session：还没查（点右边的「检查登录状态」）",
             "GetMe：还没查",
             "代理：还没查"],
            "检查会连一次 Telegram，只做 get_me —— 不给任何人发消息。")

    # ---- 小工具 -----------------------------------------------------------
    def ui(self, fn) -> None:
        with contextlib.suppress(Exception):
            self.root.after(0, fn)

    def set_hint(self, text: str, danger: bool = False) -> None:
        self.var_hint.set(text)
        with contextlib.suppress(Exception):
            self.lbl_hint.configure(foreground=THEME["danger"] if danger else THEME["muted"])

    def show_status_lines(self, lines: list[str], advice: str = "") -> None:
        with contextlib.suppress(Exception):
            self.txt_report.configure(state="normal")
            self.txt_report.delete("1.0", "end")
            for line in lines:
                self.txt_report.insert("end", str(line) + "\n")
            if advice:
                self.txt_report.insert("end", "→ " + advice)
            self.txt_report.configure(state="disabled")

    def set_code_channel(self, text: str) -> None:
        """把发送结果的渠道写进「登录状态」框；重复发送只留最新一条。"""
        with contextlib.suppress(Exception):
            self.var_channel.set(str(text))          # 渠道行跟着变（问题 3 ①）
        with contextlib.suppress(Exception):
            self.txt_report.configure(state="normal")
            old = self.txt_report.get("1.0", "end").rstrip("\n").splitlines()
            keep = [ln for ln in old if not ln.startswith("验证码渠道：")]
            self.txt_report.delete("1.0", "end")
            for ln in keep:
                self.txt_report.insert("end", ln + "\n")
            self.txt_report.insert("end", str(text))
            self.txt_report.configure(state="disabled")
            self.txt_report.see("end")

    def phone_e164(self) -> str:
        bad = phone_problem(self.var_local.get())
        if bad:
            raise LoginCancelled("手机号：%s" % bad)
        return join_phone(self.var_country.get(), self.var_local.get())

    # ---- 号码预览 / 校验 --------------------------------------------------
    def refresh_preview(self, *_a) -> None:
        local = self.var_local.get()
        self.var_preview.set(phone_preview(self.var_country.get(), local))
        bad = phone_problem(local)
        if hasattr(self, "btn_send"):
            self.btn_send.configure(state="disabled" if (bad or self.busy) else "normal")
        if not phone_digits(local):
            self.set_hint("号码只填数字，例如 13800000000。")
        elif bad:
            self.set_hint("号码：%s" % bad, danger=True)
        else:
            try:
                self.set_hint("拼好的完整号码：%s（发送时就用它）"
                              % join_phone(self.var_country.get(), local))
            except ValueError as e:
                self.set_hint(str(e), danger=True)

    # ---- 布局 -------------------------------------------------------------
    def load_saved_creds(self) -> None:
        st = creds_status()
        self.saved_api_id = int(st.get("api_id") or 0)
        if self.saved_api_id:
            self.var_api_id.set(str(self.saved_api_id))
            self.var_skip.set(True)
            self.on_skip_toggle()
            self.set_hint("检测到已保存的 api_id %s（来源：%s）—— api_hash 不回显；"
                          "要换就取消勾选再填。"
                          % (self.saved_api_id,
                             "环境变量" if st.get("source") == "env" else "注册表 HKCU\\Environment"))
        else:
            self.var_skip.set(False)
            self.on_skip_toggle()
            self.set_hint("还没有 api_id / api_hash：点上面那个链接去 my.telegram.org 建一个"
                          "（免费，三分钟）。")

    def on_skip_toggle(self) -> None:
        skip = bool(self.var_skip.get())
        for w in (self.ent_api_id, self.ent_api_hash):
            with contextlib.suppress(Exception):
                w.configure(state="disabled" if skip else "normal")
        with contextlib.suppress(Exception):
            self.btn_save_creds.configure(state="disabled" if skip else "normal")
        if skip and not self.saved_api_id:
            self.set_hint("注册表里还没有凭据 —— 取消勾选，把 api_id / api_hash 填进来。",
                          danger=True)

    def on_save_creds(self) -> None:
        bad = creds_problem(self.var_api_id.get(), self.var_api_hash.get())
        if bad:
            self.set_hint("号码：%s" % bad, danger=True)
            return
        try:
            got = save_creds(self.var_api_id.get().strip(), self.var_api_hash.get().strip())
        except Exception as e:
            self.set_hint("写注册表失败：%s: %s" % (type(e).__name__, e), danger=True)
            return
        self.saved_api_id = got[0]
        self.var_api_hash.set("")            # 存完就不留在界面上
        self.var_skip.set(True)
        self.on_skip_toggle()
        self.set_hint("已写入 HKCU\\Environment：api_id %s（api_hash 已存，不回显）—— "
                      "本程序立刻生效，不用重开。" % got[0])

    # ---- 官方入口 ---------------------------------------------------------
    def open_web_telegram(self) -> None:
        import webbrowser
        with contextlib.suppress(Exception):
            webbrowser.open("https://web.telegram.org/")

    def open_my_telegram(self) -> None:
        import webbrowser
        with contextlib.suppress(Exception):
            webbrowser.open("https://my.telegram.org/apps")
        self.set_hint("已打开 my.telegram.org/apps —— 用手机号登录 → API development tools → "
                      "记下 api_id（数字）和 api_hash（32 位）。")

    # ---- 登录 -------------------------------------------------------------
    def wait_input(self, kind: str, prompt: str, secret: bool = False) -> str:
        """后台线程用：等用户在面板上填验证码 / 两步密码。关窗或超时 = 取消。"""
        if self.closed:
            raise LoginCancelled("登录面板已经关掉了")
        self._wait = {"kind": kind, "prompt": prompt, "secret": secret,
                      "value": None, "ok": False}
        self._wait_event.clear()
        self.ui(self._prompt_input)
        if kind == "code":
            self._arm_qr_nudge()                     # 问题 3 ②：N 秒没收到码就提示切扫码
        if not self._wait_event.wait(timeout=600):
            self._cancel_qr_nudge()
            raise LoginCancelled("等验证码超时（10 分钟）")
        self._cancel_qr_nudge()
        if not self._wait.get("ok"):
            raise LoginCancelled("面板被关掉，登录中止")
        return str(self._wait.get("value") or "").strip()

    def _arm_qr_nudge(self) -> None:
        """验证码等着的这段时间，45 秒没提交就提示「改用二维码登录」。"""
        self._cancel_qr_nudge()
        with contextlib.suppress(Exception):
            self._nudge_id = self.win.after(
                int(self.CODE_NUDGE_SECONDS * 1000), self._nudge_qr)

    def _cancel_qr_nudge(self) -> None:
        with contextlib.suppress(Exception):
            if self._nudge_id is not None:
                self.win.after_cancel(self._nudge_id)
        self._nudge_id = None

    def _nudge_qr(self) -> None:
        """还没提交码 → 明确指路：点「改用二维码登录」。不自动切，避免打断手输。"""
        self._nudge_id = None
        w = self._wait or {}
        if w.get("ok") or w.get("kind") != "code":
            return
        self.set_hint("还没收到验证码？Telegram 对已登录过的设备只推 App 内消息、短信不会来 ——"
                      "点「%s」，手机扫一下更快。" % self.QR_BTN_TEXT, danger=True)
        with contextlib.suppress(Exception):
            self.btn_qr.configure(style="Accent.TButton")
            self.btn_qr.focus_set()

    def _prompt_input(self) -> None:
        w = self._wait or {}
        kind = str(w.get("kind") or "")
        text = {"code": "验证码（Telegram 里刚收到的）：",
                "password": "两步验证密码：",
                "text": str(w.get("prompt") or "")}.get(kind, str(w.get("prompt") or ""))
        self.var_code.set("")
        with contextlib.suppress(Exception):
            self.ent_code.configure(show="•" if kind == "password" else "",
                                    state="normal")
            self.btn_submit.configure(state="normal", text="提交")
            self.ent_code.focus_set()
        self.set_hint(text)

    def on_submit_input(self) -> None:
        w = self._wait
        if not w:
            return
        val = self.var_code.get().strip()
        if not val:
            self.set_hint("还没填内容。", danger=True)
            return
        w["value"], w["ok"] = val, True
        self._cancel_qr_nudge()
        with contextlib.suppress(Exception):
            self.btn_qr.configure(style="TButton")
            self.ent_code.configure(state="disabled")
            self.btn_submit.configure(state="disabled", text="等待 Telegram…")
        self.set_hint("已提交，正在跟 Telegram 校验…")
        self._wait_event.set()

    def on_send_code(self) -> None:
        if self.busy:
            return
        bad = phone_problem(self.var_local.get())
        if bad:
            self.set_hint("号码：%s" % bad, danger=True)
            return
        phone = join_phone(self.var_country.get(), self.var_local.get())
        if not self.saved_api_id:
            cbad = creds_problem(self.var_api_id.get(), self.var_api_hash.get())
            if cbad:
                self.set_hint("凭据：%s" % cbad, danger=True)
                return
            self.on_save_creds()             # 填了就先落盘，登录时直接可用
        self.busy = True
        self.btn_send.configure(state="disabled")
        self.set_hint("正在连 Telegram 给 %s 发验证码…" % phone)

        def work():
            try:
                if self.app.client is not None:      # 同一个 session 不能两处同时用
                    async def drop():
                        with contextlib.suppress(Exception):
                            await self.app.client.disconnect()
                    with contextlib.suppress(Exception):
                        self.app.submit(drop()).result(timeout=5)
                    self.app.client = None
                res = asyncio.run(do_login(LoginPanelIo(self), self.app.args, phone=phone))
            except LoginCancelled as e:
                write_log("login.txt", "登录已取消：%s" % e)
                self.ui(lambda: self.finish("登录已取消：%s" % e))
                return
            except SystemExit as e:              # 缺 api_id / api_hash：提示已经写好了
                write_log("login.txt", "登录中止（凭据）：%s" % (e.code or ""))
                self.ui(lambda: self.finish(str(e.code or "缺 TG_API_ID / TG_API_HASH")))
                return
            except Exception as e:
                # 以前这里只改界面文字、不进日志 —— 用户问「你到底怎么发的」时拿不出证据。
                raw = str(e) or ""
                if isinstance(e, RuntimeError) and raw:     # 我们自己拼的中文原因，不挂类名
                    msg = "登录失败：%s" % raw
                else:
                    msg = "登录失败：%s: %s" % (type(e).__name__, raw)
                write_log("login.txt", msg)
                human = explain_auth_error(msg)
                hint = msg if human == msg else "%s\n%s" % (msg, human)
                self.ui(lambda m=hint: self.finish(m))
                return
            self.ui(lambda: self.done(res))

        threading.Thread(target=work, name="tg-login-panel", daemon=True).start()

    def finish(self, text: str) -> None:
        self.busy = False
        with contextlib.suppress(Exception):
            self.btn_send.configure(state="normal")
            self.ent_code.configure(state="disabled")
            self.btn_submit.configure(state="disabled", text="提交")
        self.set_hint(text, danger=True)

    def done(self, res: dict) -> None:
        self.busy = False
        self._cancel_qr_nudge()
        with contextlib.suppress(Exception):
            self.btn_send.configure(state="normal")
            self.ent_code.configure(state="disabled")
            self.btn_submit.configure(state="disabled", text="提交")
        api_id = 0
        try:
            api_id = int(load_creds()[0])
        except SystemExit:
            pass
        login_state_save(api_id=api_id or None, phone=str(res.get("phone") or ""),
                         at=datetime.now().strftime("%Y-%m-%d %H:%M"))
        self.set_hint("已登录：%s" % me_line(res))
        self.set_code_channel("登录成功（%s）；这个面板可以关掉了。" % (res.get("how") or "验证码"))
        self.show_status_lines(
            ["已登录，账号：%s（id=%s）" % (res.get("name") or "（无名）", res.get("id")),
             "session：已就绪（%s）" % session_file_for(SESSION)[0],
             "GetMe：%s" % me_line(res),
             "代理：%s" % (proxy_raw(self.app.args) or "未设置（直连）")],
            "登录成功（%s）；面板会自动收掉。" % (res.get("how") or "验证码"));
        with contextlib.suppress(Exception):
            self.app.chat = chat_default()
            self.app.lbl_chat.configure(text=chat_title_short(self.app.chat))
        self.app.apply_login_state(res)
        self.app.ui_cfg = ui_settings_save(last_me=res)
        self.app.status("已登录 · %s" % me_badge(res))     # 状态栏口径：已登录 · 冰（尾号 3951）
        self.app.on_refresh()                              # ② 自动刷新一次列表
        self.hide_after_login()                            # ① 自动收起登录面板（含二维码区）

    def hide_after_login(self) -> None:
        """登录成功 → 面板自己收掉，不用用户再手动关一次窗。

        面板是独立 Toplevel（登录区从来没嵌在主窗口布局里），所以这里的
        「grid_remove()」等价物是：先 withdraw 让窗口立刻消失，再 destroy 释放控件；
        最后把主窗口 deiconify + lift 顶到前面 —— 用户看到的就是「面板没了，列表在刷新」。
        """
        self.busy = False
        self.closed = True
        self._cancel_qr_nudge()
        with contextlib.suppress(Exception):
            self.frm_qr.grid_remove()        # 二维码区先收，再收窗口
        with contextlib.suppress(Exception):
            self.win.withdraw()              # 立刻不可见（销毁前不留一帧空窗）
        self._wait_event.set()               # 万一还有后台线程在等输入，放它走
        with contextlib.suppress(Exception):
            self.win.after(150, self._destroy_quiet)
        with contextlib.suppress(Exception):
            self.app.root.deiconify()
            self.app.root.lift()
        if getattr(self.app, "login_panel", None) is self:
            self.app.login_panel = None

    def _destroy_quiet(self) -> None:
        with contextlib.suppress(Exception):
            self.win.destroy()

    # ---- 登录 -------------------------------------------------------------
    # 为什么走扫码：Telegram 对「已登录过该号的设备」只回 SentCodeTypeApp，
    # next_type=None 不给短信兜底 —— 码永远到不了手机；扫码不经过码。
    def on_qr_login(self) -> None:
        if self.busy:
            return
        if not self.saved_api_id:
            cbad = creds_problem(self.var_api_id.get(), self.var_api_hash.get())
            if cbad:
                self.set_hint("凭据：%s" % cbad, danger=True)
                return
            self.on_save_creds()
        self.busy = True
        self.qr_area(True)
        self.qr_paint(None)
        self.set_hint("正在向 Telegram 申请登录令牌（二维码）…")
        with contextlib.suppress(Exception):
            self.btn_send.configure(state="disabled")
            self.btn_qr.configure(state="disabled", text="扫码登录（等待手机…）")
        threading.Thread(target=self._qr_work, name="tg-login-qr", daemon=True).start()

    def _qr_work(self) -> None:
        """后台线程：do_qr_login 会阻塞到手机点确认 / 关面板，不占 Tk 主线程。"""
        try:
            if self.app.client is not None:      # 同一个 session 不能两处同时用
                async def drop():
                    with contextlib.suppress(Exception):
                        await self.app.client.disconnect()
                with contextlib.suppress(Exception):
                    self.app.submit(drop()).result(timeout=5)
                self.app.client = None
            res = asyncio.run(do_qr_login(LoginPanelIo(self), self.app.args,
                                          on_url=self._qr_on_url))
        except LoginCancelled as e:
            self.ui(lambda m="扫码登录已取消：%s" % e: self.qr_fail(m))
            return
        except SystemExit as e:
            self.ui(lambda m=str(e.code or "缺 TG_API_ID / TG_API_HASH"): self.qr_fail(m))
            return
        except Exception as e:
            self.ui(lambda m=self._err_text(e): self.qr_fail("扫码登录失败：" + m))
            return
        self.ui(lambda r=res: self.qr_done(r))

    @staticmethod
    def _err_text(e) -> str:
        return "%s: %s" % (type(e).__name__, str(e) or "")

    def _qr_on_url(self, url: str) -> None:
        """后台线程回调 → 主线程重画（每 60 秒 refresh 一次，会再进来）。"""
        self.ui(lambda u=url: self.qr_paint(u))

    # ---- 深链：tg://login?token=… --------------------------------------
    def current_login_link(self) -> str:
        """当前令牌对应的深链；没申请到令牌就给空串。"""
        raw = getattr(self, "qr_url_raw", "") or self.var_qr_url.get()
        raw = str(raw or "")
        if not raw or raw.startswith("正在"):
            return ""
        return tg_login_deeplink(raw)

    def on_copy_link(self) -> None:
        """「复制登录链接」：手机 Telegram 里打开 tg://login?token=… 就等于扫码。"""
        link = self.current_login_link()
        if not link:
            self.set_hint("还没有登录链接：先点「%s」向 Telegram 申请令牌"
                          % self.QR_BTN_TEXT, danger=True)
            return
        with contextlib.suppress(Exception):
            self.win.clipboard_clear()
            self.win.clipboard_append(link)
        self.set_hint("已复制登录链接：%s（手机 Telegram 里打开它 = 扫同一张码）" % link)
        self.qr_note("已复制登录链接（手机 Telegram 打开即视为扫码）")

    def on_open_link(self) -> None:
        """「打开链接」：优先 os.startfile（tg:// 协议处理器），不行再 webbrowser，都不行只复制。"""
        link = self.current_login_link()
        if not link:
            self.set_hint("还没有登录链接：先点「%s」向 Telegram 申请令牌"
                          % self.QR_BTN_TEXT, danger=True)
            return
        ok = False
        with contextlib.suppress(Exception):
            os.startfile(link)              # noqa: S606 —— Windows 上交给 tg:// 处理器
            ok = True
        if not ok:
            try:
                import webbrowser
                ok = bool(webbrowser.open(link))
            except Exception:
                ok = False
        if ok:
            self.set_hint("已在本机打开 %s —— 没反应就点「复制登录链接」发到手机" % link)
            return
        with contextlib.suppress(Exception):
            self.win.clipboard_clear()
            self.win.clipboard_append(link)
        self.set_hint("系统没接管 tg:// 协议，已改为复制链接：%s" % link, danger=True)

    def qr_area(self, on: bool) -> None:
        """二维码区域显隐；窗口每次都按工作区重算，底边不许越过工作区底边。"""
        if on:
            self.frm_qr.grid()
            self.geometry_note = fit_window(self.win,
                                            want=(600, self.BASE_H + self.QR_BOX + 40),
                                            minimum=(500, 440))
        else:
            self.frm_qr.grid_remove()
            self.geometry_note = fit_window(self.win, want=(600, self.BASE_H),
                                            minimum=(500, 440))

    def qr_paint(self, url) -> None:
        """把 tg://login?token=… 画成黑白方块；画不出来就只显示 URL 让人复制。"""
        cv = getattr(self, "cv_qr", None)
        if cv is None or not self.alive():
            return
        with contextlib.suppress(Exception):
            cv.delete("all")
        self.qr_url_raw = str(url or "")          # 深链按钮读它（复制 / 打开）
        self.var_qr_url.set(url or "正在向 Telegram 申请令牌…")
        if not url:
            return
        try:
            rows = qr_matrix(str(url))
        except Exception as e:
            self.qr_note("二维码画不出来（%s）—— 复制下面的 URL 到手机 Telegram 打开" % e,
                         danger=True)
            self.set_hint("二维码库不可用，请复制 URL 到手机 Telegram 打开", danger=True)
            return
        n = len(rows)
        if not n:
            return
        cell = max(1, (self.QR_BOX - 8) // n)
        size = cell * n
        off = max(0, (self.QR_BOX - size) // 2)
        for y, row in enumerate(rows):
            for x, dark in enumerate(row):
                if dark:
                    x0, y0 = off + x * cell, off + y * cell
                    cv.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                        fill="#000000", outline="")
        self.qr_note("二维码已显示（%d×%d）—— 手机 Telegram 扫它，60 秒过期会自动换新" % (n, n))
        self.set_hint("手机 Telegram：设置 → 设备 → 扫码登录 → 扫窗口里的码")

    def qr_note(self, text: str, danger: bool = False) -> None:
        """扫码进度/错误写进「登录状态」框；同前缀只留最新一条（照 set_code_channel）。"""
        line = text if text.startswith("扫码登录：") else "扫码登录：" + text
        with contextlib.suppress(Exception):
            self.txt_report.configure(state="normal")
            old = self.txt_report.get("1.0", "end").rstrip("\n").splitlines()
            keep = [ln for ln in old if not ln.startswith("验证码渠道：")]
            self.txt_report.delete("1.0", "end")
            for ln in keep:
                self.txt_report.insert("end", ln + "\n")
            self.txt_report.insert("end", line)
            self.txt_report.configure(state="disabled")
            self.txt_report.see("end")

    def qr_done(self, res: dict) -> None:
        self.busy = False
        with contextlib.suppress(Exception):
            self.btn_qr.configure(state="normal", text="扫码登录")
            self.btn_send.configure(state="normal")
        self.qr_area(False)                  # 登录完成就收起二维码，让状态框露出来
        self.done(res)                       # 复用现有收尾：写 login_state / 刷新列表

    def qr_fail(self, text: str) -> None:
        self.busy = False
        with contextlib.suppress(Exception):
            self.btn_qr.configure(state="normal", text="扫码登录")
            self.btn_send.configure(state="normal")
        self.qr_note(text, danger=True)
        self.set_hint(text, danger=True)

    # ---- 检查登录状态 -----------------------------------------------------
    def on_check_status(self) -> None:
        if self.busy:
            return
        self.busy = True
        with contextlib.suppress(Exception):
            self.btn_check.configure(state="disabled")
        self.show_status_lines(["正在检查：连接 Telegram 只做 get_me …", "", ""])
        threading.Thread(target=self._check_work, name="tg-login-check", daemon=True).start()

    def _check_work(self) -> None:
        raw = proxy_raw(self.app.args)
        proxy_ok: bool | None = None
        me = None
        err = ""
        if raw:
            with contextlib.suppress(Exception):
                proxy_ok = proxy_alive(parse_proxy(raw))
        if proxy_ok is not False:
            try:
                res = asyncio.run(do_check(self.app.args))
                if res.get("ok"):
                    me = res
            except SystemExit as e:
                err = str(e.code or "缺 TG_API_ID / TG_API_HASH").splitlines()[0]
            except Exception as e:
                err = "%s: %s" % (type(e).__name__, str(e) or "")
        api_id = 0
        try:
            api_id = int(load_creds()[0])
        except SystemExit:
            pass
        last = login_state_load()
        report = diagnose_login(session=SESSION, proxy=raw, proxy_ok=proxy_ok,
                                api_id=api_id or None,
                                last_api_id=last.get("api_id") or None,
                                me=me, err=err)
        self.ui(lambda: self.show_report(report))

    def show_report(self, report: dict) -> None:
        self.busy = False
        with contextlib.suppress(Exception):
            self.btn_check.configure(state="normal")
        self.show_status_lines(report["lines"], report["advice"])
        if report.get("ok"):
            self.set_hint("session 有效 —— %s" % report["lines"][1])
        else:
            self.set_hint(report["advice"], danger=True)

    # ---- 生命周期 ---------------------------------------------------------
    def alive(self) -> bool:
        if self.closed:
            return False
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def lift(self) -> None:
        with contextlib.suppress(Exception):
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()

    def close(self) -> None:
        self.closed = True
        if self._wait and not self._wait_event.is_set():
            self._wait["ok"] = False
            self._wait_event.set()
        with contextlib.suppress(Exception):
            self.win.destroy()
        if getattr(self.app, "login_panel", None) is self:
            self.app.login_panel = None


class GuiApp:
    """tkinter 单窗口：左目录 / 右文件 / 顶部按钮 / 底部状态栏。

    telethon 是 asyncio 的，Tk 是单线程的：所有网络动作丢到后台线程自己的 loop 里，
    结果用 root.after(0, ...) 回主线程改控件。
    """

    def __init__(self, root, chat: str = "me", args=None):
        self.root = root
        self.chat = chat
        self.args = args
        self.entries: list[Entry] = []
        self.groups: dict[int, list[Entry]] = {}
        self.current_topic: int | None = None
        self.busy = False
        self.client = None
        self.entity = None
        # ---- 界面偏好（state/ui_settings.json）----
        self.ui_cfg = ui_settings_load()
        self.dest = Path(str(self.ui_cfg["dest"]))
        self.sort_col = str(self.ui_cfg["sort_col"])
        self.sort_desc = bool(self.ui_cfg["sort_desc"])
        self.me: dict | None = self.ui_cfg.get("last_me") or None   # 上次验证过的账号
        self.login_panel = None      # 登录面板（Toplevel），惰性创建
        self.copy_notes: list[str] = []   # 防复制检查的提示行（启动时填，状态栏用）
        # ---- 下载队列 ----
        self.queue: deque[DownloadJob] = deque()
        self.job: DownloadJob | None = None
        self._tick_id = None
        self.matched = 0
        self.scope_total = 0
        self.loop = asyncio.new_event_loop()
        self._worker = threading.Thread(target=self._loop_main, name="tg-loop", daemon=True)
        self._worker.start()

    # ---- 线程 / loop ------------------------------------------------------
    def _loop_main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def ui(self, fn, *a, **kw) -> None:
        self.root.after(0, lambda: fn(*a, **kw))

    def status(self, text: str) -> None:
        self.ui(self.var_status.set, text)

    def set_progress(self, pct: float) -> None:
        self.ui(lambda: self.progress.configure(value=max(0.0, min(100.0, pct))))

    # ---- 网络动作 ---------------------------------------------------------
    async def _ensure(self):
        if self.client is None:
            raw = proxy_raw(self.args)
            proxy = parse_proxy(raw) if raw else None
            if proxy and not proxy_alive(proxy):
                raise RuntimeError("代理不通：" + raw)
            client = get_client(self.args)
            await asyncio.wait_for(client.connect(), timeout=30)
            if not await client.is_user_authorized():
                raise RuntimeError("session 未授权（state/tg.session）—— 点左上角「登录」按钮登录一次")
            self.client = client
            self.entity = await resolve_entity(client, self.chat)
        return self.client, self.entity

    async def _do_refresh(self):
        client, entity = await self._ensure()
        entries = await fetch_entries(client, entity, limit=None)
        return entity, entries

    async def _do_put(self, items: list[tuple[Path, str, int | None]]):
        client, entity = await self._ensure()
        wk = int(getattr(self.args, "workers", 0) or 0)
        if wk <= 0:
            wk = auto_workers(await measure_rtt(client, 5))
        sent = 0
        last_ui = 0.0
        for path, dir_, topic_id in items:
            size = path.stat().st_size
            t0 = time.monotonic()

            def cb(s, total, _size=size, _t0=t0, _name=path.name):
                nonlocal last_ui
                now = time.monotonic()
                if now - last_ui > 0.15 or s >= total:
                    last_ui = now
                    pct = (s / total * 100.0) if total else 0.0
                    spd = s / max(now - _t0, 1e-6)
                    self.status("上传 %s  %.1f%%  %s / %s  %s" % (
                        _name, pct, human_size(s), human_size(total), human_speed(spd)))
                    self.set_progress(pct)

            self.status("上传 %s  %s（查续传进度…）" % (path.name, human_size(size)))
            _msg, _up, _snd, vols = await upload_file_auto(
                client, entity, path, dir_=dir_, extra="", workers=wk,
                part_size=PART_SIZE, progress=cb, topic_id=topic_id,
                resume=not getattr(self.args, "no_resume", False))
            sent += 1
            self.status("已上传 %s → %s（%s%s）" % (
                path.name, topic_name(topic_id), human_size(size),
                "，共 %d 卷" % vols if vols > 1 else ""))
        return sent

    async def _do_download(self, job: DownloadJob):
        """一个下载任务：分片并行 → 完成改名。取消走 job.cancel，失败退回串行老路径。"""
        client, entity = await self._ensure()
        dest = Path(job.dest)
        dest.mkdir(parents=True, exist_ok=True)      # 目录不在就自动建
        wk = int(getattr(self.args, "workers", 0) or 0) or 4
        job.total = int(job.entry.size or 0)
        job.started = time.monotonic()
        msg = None
        if not job.entry.parts:                 # 分卷组不需要单条消息，逐卷自己取
            msg = await client.get_messages(entity, ids=job.entry.msg_id)
            if msg is None:
                raise RuntimeError("取不到消息 %d（可能已被删除）" % job.entry.msg_id)

        def cb(done, total, elapsed):
            job.done = int(done or 0)
            if total:
                job.total = int(total)
            pct = (job.done / job.total * 100.0) if job.total else 0.0
            spd = (job.done / elapsed) if elapsed and elapsed > 0.2 else 0.0
            self.status("下载 %s  %.1f%%  %s / %s  %s" % (
                job.name, pct, human_size(job.done),
                human_size(job.total or job.entry.size), human_speed(spd)))
            self.set_progress(pct)

        if job.entry.parts:
            # 分卷组：逐卷下 → 合并 → 校验整文件 sha256，全程一个任务、一条进度条
            final, got, _sha = await download_entry(
                client, entity, job.entry, dest, workers=wk,
                progress=cb, cancel=job.cancel)
            job.state = "合并中"
            return Path(final), int(got)
        try:
            final, got, _sha = await download_entry(
                client, entity, job.entry, dest, workers=wk,
                progress=cb, cancel=job.cancel)
        except DownloadCancelled:
            raise
        except Exception as e:
            if job.cancel.is_set():
                raise DownloadCancelled("已取消")
            # 并行路径万一不兼容这个 session：退回 telethon 自带的串行下载
            self.status("并行下载失败（%s: %s）→ 改串行重试" % (type(e).__name__, e))
            part = dest / (job.entry.name + ".part")
            with contextlib.suppress(Exception):
                part.unlink()
            got_path = await client.download_media(msg, file=str(part), progress_callback=cb)
            if job.cancel.is_set():
                with contextlib.suppress(Exception):
                    Path(got_path or part).unlink()
                raise DownloadCancelled("已取消")
            if not got_path:
                raise RuntimeError("下载没拿到数据")
            final = dest / job.entry.name
            if final.exists():
                final.unlink()
            Path(got_path).replace(final)
        return Path(final), int(job.entry.size or 0)

    # ---- UI 事件 ---------------------------------------------------------
    def on_refresh(self):
        if self.busy:
            return
        self.busy = True
        self.status("正在读取会话…")
        fut = self.submit(self._do_refresh())
        fut.add_done_callback(self._after_refresh)

    def _after_refresh(self, fut):
        def apply():
            self.busy = False
            try:
                entity, entries = fut.result()
            except Exception as e:
                self.status("刷新失败：%s" % entity_error_text(e))
                return
            self.entity = entity
            self.entries = entries
            title = chat_title(entity)
            self.lbl_chat.configure(text=title if len(title) <= 34 else title[:32] + "…")
            self.lbl_count.configure(text="%d 个文件 / %s" % (
                len(entries), human_size(sum(e.size for e in entries))))
            self.render_tree()
            self.status("就绪")
        self.root.after(0, apply)

    def render_tree(self):
        """左树 = bucket.json 的 topics（话题即文件夹），节点数 = 配置里的 topic 个数。"""
        tv = self.tree_dirs
        tv.delete(*tv.get_children())
        self.groups = group_by_topic(self.entries)
        topics = sorted(bucket_topics().items(), key=lambda kv: topic_sort_key(kv[1]))
        if not topics:
            topics = [(topic_name(GENERAL_TOPIC), GENERAL_TOPIC)]
        for name, tid in topics:
            n = len(self.groups.get(int(tid), []))
            tv.insert("", "end", iid="topic:%d" % int(tid), text="%s (%d)" % (name, n))
        self.current_topic = None
        tv.selection_remove(*tv.selection())
        self.render_files(None)

    def render_files(self, topic_id: int | None):
        """话题过滤 → 文件名过滤 → 排序 → 填表。数据都在内存里，点表头/敲字都不联网。"""
        tv = self.tree_files
        tv.delete(*tv.get_children())
        scope = self.entries if topic_id is None else self.groups.get(int(topic_id), [])
        query = self.var_search.get() if hasattr(self, "var_search") else ""
        items = sort_entries(filter_entries(scope, query), self.sort_col, self.sort_desc)
        for e in items:
            tv.insert("", "end", iid=str(e.msg_id), values=(
                e.name, human_size(e.size), _fmt_dt(e.date), e.msg_id))
        self.matched, self.scope_total = len(items), len(scope)
        with contextlib.suppress(Exception):
            self.lbl_match.configure(text="命中 %d / 共 %d" % (len(items), len(scope)))
            self._update_headers()
            self.btn_download.state(["disabled"] if not tv.selection() else ["!disabled"])

    def _update_headers(self):
        """表头带上 ▲▼：当前列才显示箭头。"""
        for c, base in (("name", "文件名"), ("size", "大小"), ("date", "时间")):
            arrow = ""
            if c == self.sort_col:
                arrow = " ▼" if self.sort_desc else " ▲"
            with contextlib.suppress(Exception):
                self.tree_files.heading(c, text=base + arrow)

    def on_sort(self, col: str):
        """点表头：同一列再点就翻转升降序；换列用该列的默认方向。"""
        if col not in SORT_COLS:
            return
        if col == self.sort_col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col
            self.sort_desc = (col == "date")        # 时间默认倒序，名字/大小默认升序
        if not getattr(self, "_quiet", False):
            self.ui_cfg = ui_settings_save(sort_col=self.sort_col, sort_desc=self.sort_desc)
        self.render_files(self.current_topic)
        self.status("按%s%s排序：%d 行（%s）" % (
            {"name": "文件名", "size": "大小", "date": "时间"}[col],
            "降序" if self.sort_desc else "升序",
            len(self.tree_files.get_children()), "命中 %d / 共 %d" % (self.matched, self.scope_total)))

    def on_search_change(self, *_a):
        self.render_files(self.current_topic)

    def on_clear_search(self):
        if self.var_search.get():
            self.var_search.set("")
        with contextlib.suppress(Exception):
            self.ent_search.focus_set()
        self.render_files(self.current_topic)

    def on_dir_select(self, _evt=None):
        sel = self.tree_dirs.selection()
        if not sel:
            self.current_topic = None
            self.render_files(None)
            return
        iid = sel[0]
        self.current_topic = int(iid.split(":", 1)[1]) if iid.startswith("topic:") else None
        self.render_files(self.current_topic)
        self.status("话题 %s：%d 个文件" % (
            topic_name(self.current_topic) if self.current_topic else "全部",
            len(self.tree_files.get_children())))

    def on_show_all(self):
        self.tree_dirs.selection_remove(*self.tree_dirs.selection())
        self.current_topic = None
        self.render_files(None)
        self.status("全部文件：%d 个" % len(self.entries))

    # ---- 选中 / 下载入口（单击只选中，双击要确认）------------------------
    def _selected_entry(self) -> Entry | None:
        sel = self.tree_files.selection()
        if not sel:
            return None
        try:
            mid = int(sel[0])
        except ValueError:
            return None
        return next((e for e in self.entries if e.msg_id == mid), None)

    def on_file_select(self, _evt=None):
        has = bool(self.tree_files.selection())
        with contextlib.suppress(Exception):
            self.btn_download.state(["!disabled"] if has else ["disabled"])

    def on_download_selected(self):
        entry = self._selected_entry()
        if not entry:
            self.status("先点一行选中（单击不会下载，下载要确认）")
            return
        self.enqueue_download(entry)

    def on_double_click(self, evt=None):
        if evt is not None and not self.tree_files.identify_row(evt.y):
            return                                   # 点在空白处不算
        entry = self._selected_entry()
        if not entry:
            return
        self.enqueue_download(entry)

    def enqueue_download(self, entry: Entry) -> None:
        """入队前先确认（文件名 + 大小 + 保存目录，可勾「本次不再询问」）。"""
        if not self._confirm_download(entry):
            self.status("已取消下载 %s" % entry.name)
            return
        job = DownloadJob(entry=entry, dest=Path(self.dest), total=int(entry.size or 0))
        self.queue.append(job)
        self._refresh_queue_label()
        self.status("已加入队列：%s（队列 %d）" % (entry.name, len(self.queue)))
        self._pump()

    def _confirm_download(self, entry: Entry) -> bool:
        if not self.ui_cfg.get("confirm_download", True):
            return True
        import tkinter as tk
        from tkinter import ttk as _ttk
        top = tk.Toplevel(self.root)
        top.title("下载确认")
        top.transient(self.root)
        top.resizable(False, False)
        with contextlib.suppress(Exception):
            top.configure(bg=THEME["bg"])
        res = {"ok": False}
        box = _ttk.Frame(top, padding=THEME["pad"])
        box.pack(fill="both", expand=True)
        _ttk.Label(box, text=entry.name, font=THEME["font_bold"],
                   wraplength=440, justify="left").pack(anchor="w")
        vol = "   ·   %d 卷，下载后自动合并" % entry.split_total if entry.parts else ""
        _ttk.Label(box, text="大小 %s   ·   话题 %s   ·   msg_id %d%s"
                   % (human_size(entry.size), entry.topic, entry.msg_id, vol),
                   style="Muted.TLabel").pack(anchor="w", pady=(2, 8))
        var_dest = tk.StringVar(value=str(self.dest))
        _ttk.Label(box, text="保存到", style="Muted.TLabel").pack(anchor="w")
        _ttk.Entry(box, textvariable=var_dest, state="readonly",
                   width=56).pack(anchor="w", fill="x", pady=(2, 0))
        var_noask = tk.BooleanVar(value=False)
        _ttk.Checkbutton(box, text="本次不再询问（以后双击直接下载）",
                         variable=var_noask).pack(anchor="w", pady=(8, 0))
        row = _ttk.Frame(box)
        row.pack(fill="x", pady=(10, 0))

        def pick():
            with contextlib.suppress(Exception):
                top.grab_release()
            self.on_pick_dest()
            var_dest.set(str(self.dest))
            with contextlib.suppress(Exception):
                top.grab_set()

        def ok():
            res["ok"] = True
            top.destroy()

        _ttk.Button(row, text="下载", style="Accent.TButton", command=ok).pack(side="right")
        _ttk.Button(row, text="取消", command=top.destroy).pack(side="right",
                                                              padx=(0, THEME["gap"]))
        _ttk.Button(row, text="更改目录…", command=pick).pack(side="left")
        top.bind("<Return>", lambda _e: ok())
        top.bind("<Escape>", lambda _e: top.destroy())
        top.update_idletasks()
        with contextlib.suppress(Exception):
            x = self.root.winfo_rootx() + (self.root.winfo_width() - top.winfo_width()) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - top.winfo_height()) // 2
            top.geometry("+%d+%d" % (max(0, x), max(0, y)))
        with contextlib.suppress(Exception):
            top.grab_set()
        top.wait_window()
        if res["ok"] and var_noask.get():
            self.ui_cfg = ui_settings_save(confirm_download=False)
            self.status("已记住：以后双击直接下载（改回：ui_settings.json 里 confirm_download=true）")
        return bool(res["ok"])

    # ---- 下载队列 ---------------------------------------------------------
    def _pump(self) -> None:
        if self.job is not None or not self.queue:
            return
        job = self.queue.popleft()
        job.state = "下载中"
        job.started = time.monotonic()
        job.total = int(job.entry.size or 0)
        self.job = job
        with contextlib.suppress(Exception):
            Path(job.dest).mkdir(parents=True, exist_ok=True)
        self.status("开始下载 %s → %s" % (job.name, job.dest))
        self._refresh_queue_label()
        fut = self.submit(self._do_download(job))
        fut.add_done_callback(lambda f, j=job: self._after_download(j, f))

    def _after_download(self, job: DownloadJob, fut) -> None:
        def apply():
            self.set_progress(0)
            self.job = None
            try:
                final, expect = fut.result()
                size = final.stat().st_size
                job.state = "完成"
                job.done = size
                self.status("已下载 %s  %s → %s" % (
                    final.name, human_size(size), final))
            except DownloadCancelled:
                job.state = "已取消"
                self.status("已取消 %s（分片循环已中断，.part 已清理）" % job.name)
            except asyncio.CancelledError:
                job.state = "已取消"
                self.status("已取消 %s（分片循环已中断，.part 已清理）" % job.name)
            except Exception as e:
                job.state = "失败"
                self.status("下载失败 %s：%s" % (job.name, e))
            self._refresh_queue_label()
            self._pump()
        self.root.after(0, apply)

    def _refresh_queue_label(self) -> None:
        act = self.job
        waiting = len(self.queue)
        if act is None:
            self.var_queue.set("队列 %d%s" % (
                waiting, "   ·   等待中" if waiting else "   ·   空闲"))
            if self.btn_cancel.winfo_manager():
                self.btn_cancel.pack_forget()
            self._stop_tick()
            return
        self.var_queue.set("队列 %d（等待 %d）   ·   进行中 %s" % (
            waiting + 1, waiting, act.line()))
        if not self.btn_cancel.winfo_manager():
            self.btn_cancel.pack(side="left", padx=(THEME["gap"], 0))
        self._start_tick()

    def _start_tick(self) -> None:
        if self._tick_id:
            return

        def loop():
            self._tick_id = None
            if self.job is None:
                self._refresh_queue_label()
                return
            self._refresh_queue_label()
            self._tick_id = self.root.after(400, loop)

        self._tick_id = self.root.after(400, loop)

    def _stop_tick(self) -> None:
        if self._tick_id:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._tick_id)
        self._tick_id = None

    def on_cancel_download(self):
        job = self.job
        if job is None:
            n = len(self.queue)
            for j in self.queue:
                j.state = "已取消"
            self.queue.clear()
            self.status("已清空排队 %d 个" % n if n else "当前没有正在进行的下载")
            self._refresh_queue_label()
            return
        job.cancel.set()
        job.state = "取消中"
        self.status("正在取消 %s…（中断分片循环并清理 .part）" % job.name)
        with contextlib.suppress(Exception):
            self.btn_cancel.config(state="disabled")
        self.root.after(1500, lambda: self.btn_cancel.config(state="normal"))
        self._refresh_queue_label()

    # ---- 保存目录 ---------------------------------------------------------
    def set_dest(self, path) -> Path:
        p = Path(os.path.expandvars(str(path))).expanduser()
        self.dest = p
        self.ui_cfg = ui_settings_save(dest=str(p))
        with contextlib.suppress(Exception):
            p.mkdir(parents=True, exist_ok=True)      # 目录不存在就建
        with contextlib.suppress(Exception):
            self.var_dest.set(str(p))
        self.status("下载目录：%s（已写入 %s）" % (p, UI_SETTINGS_FILE))
        return p

    def on_pick_dest(self, _evt=None):
        from tkinter import filedialog
        cur = Path(str(self.dest))
        init = cur if cur.is_dir() else (cur.parent if cur.parent.is_dir() else Path.home())
        picked = filedialog.askdirectory(title="选择下载保存目录", initialdir=str(init))
        if not picked:
            return
        self.set_dest(picked)

    def on_open_dest(self):
        p = Path(self.dest)
        with contextlib.suppress(Exception):
            p.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(p))            # noqa: S606 - 自用程序，打开自己的下载目录
        except Exception as e:
            self.status("打不开目录：%s" % e)

    # ---- 右键菜单 ---------------------------------------------------------
    def on_context_menu(self, evt):
        import tkinter as tk
        row = self.tree_files.identify_row(evt.y)
        if not row:
            return
        self.tree_files.selection_set(row)
        entry = self._selected_entry()
        if not entry:
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="下载", command=lambda: self.enqueue_download(entry))
        menu.add_command(label="复制链接", command=lambda: self.on_copy_link(entry))
        menu.add_separator()
        menu.add_command(label="查看详情", command=lambda: self.on_show_detail(entry))
        try:
            menu.tk_popup(evt.x_root, evt.y_root)
        finally:
            with contextlib.suppress(Exception):
                menu.grab_release()

    def on_copy_link(self, entry: Entry | None = None):
        entry = entry or self._selected_entry()
        if not entry:
            return
        if self.entity is None:
            self.status("还没有会话信息（先刷新一次）")
            return
        link = tg_link(self.entity, entry.msg_id)
        self.root.clipboard_clear()
        self.root.clipboard_append(link)
        self.status("已复制链接：%s" % link)

    def on_show_detail(self, entry: Entry | None = None):
        entry = entry or self._selected_entry()
        if not entry:
            return
        from tkinter import messagebox
        link = tg_link(self.entity, entry.msg_id) if self.entity is not None else "-"
        messagebox.showinfo(
            "文件详情",
            "文件名：%s\n大小：%s\n时间：%s\n话题：%s\nmsg_id：%d\n链接：%s\n保存到：%s"
            % (entry.name, human_size(entry.size), _fmt_dt(entry.date), entry.topic,
               entry.msg_id, link, self.dest),
            parent=self.root)

    def on_upload_files(self):
        from tkinter import filedialog
        if self.busy:
            return
        paths = filedialog.askopenfilenames(title="选择要上传的文件")
        if not paths:
            return
        tid = self.current_topic
        items = [(Path(p), "", tid) for p in paths]
        self._start_put(items)

    def on_upload_dir(self):
        from tkinter import filedialog
        if self.busy:
            return
        base = filedialog.askdirectory(title="选择要上传的文件夹")
        if not base:
            return
        base_p = Path(base)
        tid = self.current_topic
        items: list[tuple[Path, str, int | None]] = []
        for p in sorted(base_p.rglob("*")):
            if p.is_file():
                rel = p.parent.relative_to(base_p).as_posix()
                sub = "/".join(x for x in (base_p.name, "" if rel == "." else rel) if x)
                items.append((p, sub, tid))
        if not items:
            self.status("文件夹是空的")
            return
        self.status("准备上传 %d 个文件到 %s…" % (len(items), topic_name(tid)))
        self._start_put(items)

    def _start_put(self, items):
        self.busy = True
        fut = self.submit(self._do_put(items))
        fut.add_done_callback(self._after_put)

    def _after_put(self, fut):
        def apply():
            self.busy = False
            self.set_progress(0)
            try:
                n = fut.result()
            except Exception as e:
                self.status("上传失败：%s" % e)
                return
            self.status("上传完成 %d 个文件" % n)
            self.on_refresh()
        self.root.after(0, apply)

    # ---- 登录 -------------------------------------------------------------
    def bootstrap(self):
        """启动：先用上次验证过的账号把身份区摆对，再异步 check 校正（不阻塞开窗）。"""
        if self.me:
            self.apply_login_state(self.me)
        self.copy_notes = report_session_copies()      # 防复制检查：只提示，不删不拦
        self.status("正在验证登录状态（%s）…" % SESSION.with_suffix(".session"))
        fut = self.submit(self._do_check())
        fut.add_done_callback(self._after_check)

    async def _do_check(self):
        # 复用 CLI 的 check（连接 + is_user_authorized + get_me），不另写一套
        return await do_check(self.args)

    def _after_check(self, fut):
        def apply():
            try:
                res = fut.result()
            except SystemExit as e:                  # 缺 TG_API_ID / TG_API_HASH
                text = str(e.code or "缺 TG_API_ID / TG_API_HASH")
                self.apply_login_state(None)
                self.status(text.splitlines()[0])
                return
            except Exception as e:
                self.apply_login_state(None, "%s: %s" % (type(e).__name__, e))
                return
            if res.get("ok"):
                self.apply_login_state(res)
                self.ui_cfg = ui_settings_save(last_me=res)
                msg = "已登录：%s" % me_line(res)
                if self.copy_notes:                 # 同源副本：挂在状态栏后面，不弹框
                    msg += "｜" + self.copy_notes[0]
                self.status(msg)
                self.on_refresh()        # check 已经断开，这里再连一次，不抢 session
            else:
                self.apply_login_state(None)
                why = str(res.get("why") or res.get("err") or "")
                if why:
                    write_log("check.txt", "启动校验失败：%s｜%s" % (res.get("path", ""), why))
                self.status("session 不在登录状态（%s）—— 点「登录」登录一次%s"
                            % (res.get("path", ""), ("｜" + why) if why else ""))
        self.root.after(0, apply)

    def apply_login_state(self, res: dict | None, err: str = "") -> None:
        """已登录 → 隐藏「登录」按钮，改成「已登录：名字(@username/尾号)」+「退出登录」。"""
        self.me = res if (res and res.get("ok")) else None
        if self.me:
            name = self.me.get("name") or "（无名）"
            uname = str(self.me.get("username") or "")
            phone = str(self.me.get("phone") or "")
            if uname:
                who = "@" + uname
            elif len(phone) >= 4:
                who = "尾号 " + phone[-4:]
            else:
                who = "id=%s" % self.me.get("id")
            with contextlib.suppress(Exception):
                self.btn_login.pack_forget()
                self.btn_logout.pack(side="right")
                self.lbl_me.configure(text="已登录：%s（%s）" % (name, who))
                self.lbl_me.pack(side="right", padx=(0, THEME["gap"]))
        else:
            with contextlib.suppress(Exception):
                self.lbl_me.pack_forget()
                self.btn_logout.pack_forget()
                if not self.btn_login.winfo_manager():
                    self.btn_login.pack(side="right")
            if err:
                self.status("登录状态未知：%s（仍可点「登录」）" % err)

    LOGGED_OUT_ROW = "ph:logged-out"
    LOGGED_OUT_DIRS_TEXT = "（未登录 — 点「登录」或「使用 Telegram 登录（手机确认）」）"

    def logged_out_snapshot(self) -> dict:
        """把「界面上跟上一个会话有关的东西」读成一个 dict：验收 / 排错都看它。"""
        tv = getattr(self, "tree_files", None)
        dirs = getattr(self, "tree_dirs", None)
        dkids = list(dirs.get_children()) if dirs is not None else []
        return {
            "tree_files_rows": len(tv.get_children()) if tv is not None else 0,
            "tree_dirs_rows": len(dkids),
            "tree_dirs_text": [str(dirs.item(i, "text")) for i in dkids] if dirs is not None else [],
            "lbl_match": str(getattr(getattr(self, "lbl_match", None), "cget", lambda _k: "")("text") or ""),
            "lbl_count": str(getattr(getattr(self, "lbl_count", None), "cget", lambda _k: "")("text") or ""),
            "lbl_chat": str(getattr(getattr(self, "lbl_chat", None), "cget", lambda _k: "")("text") or ""),
            "lbl_me": str(getattr(getattr(self, "lbl_me", None), "cget", lambda _k: "")("text") or ""),
            "search": str(getattr(self, "var_search", None).get()) if hasattr(self, "var_search") else "",
            "queue": str(getattr(self, "var_queue", None).get()) if hasattr(self, "var_queue") else "",
            "status": str(getattr(self, "var_status", None).get()) if hasattr(self, "var_status") else "",
            "btn_login_manager": (str(getattr(self, "btn_login", None).winfo_manager())
                                  if hasattr(self, "btn_login") else ""),
        }

    def reset_after_logout(self, backup_name: str = "") -> dict:
        """退出登录后把界面恢复成「干净的未登录态」，返回各控件读回值（给断言用）。

        逐项清：文件列表 / 左侧话题计数 / 命中 X 共 Y / N 个文件·大小 / 会话名 /
        搜索框 / 队列 / 进度条 / 状态栏。备份文件名只进状态栏，不留在任何计数里。
        """
        self.entries = []
        self.groups = {}
        self.current_topic = None
        self.matched = 0
        self.scope_total = 0
        self.entity = None
        if hasattr(self, "var_search"):
            self.var_search.set("")               # 清搜索框（会触发一次 render_files）
        tv = getattr(self, "tree_files", None)
        if tv is not None:
            tv.delete(*tv.get_children())
        dirs = getattr(self, "tree_dirs", None)
        if dirs is not None:
            dirs.delete(*dirs.get_children())
            dirs.insert("", "end", iid=self.LOGGED_OUT_ROW, text=self.LOGGED_OUT_DIRS_TEXT)
            dirs.selection_remove(*dirs.selection())
        for name in ("lbl_match", "lbl_count", "lbl_chat", "lbl_me"):
            w = getattr(self, name, None)
            if w is not None:
                with contextlib.suppress(Exception):
                    w.configure(text="")
        if hasattr(self, "var_queue"):
            self.var_queue.set("队列 0")
        with contextlib.suppress(Exception):
            self.progress.configure(value=0.0)
        with contextlib.suppress(Exception):
            self.btn_download.state(["disabled"])
        self.apply_login_state(None)              # 身份区切回「登录」按钮
        if hasattr(self, "var_status"):
            self.var_status.set(logged_out_status_text(backup_name))
        return self.logged_out_snapshot()

    def on_logout(self):
        from tkinter import messagebox
        if not messagebox.askyesno(
                "退出登录",
                "确定退出登录？\n\n本地 state/tg.session 会被改名备份（不删），"
                "下次要用得重新收验证码登录。",
                parent=self.root):
            return
        self.status("正在退出登录…")
        threading.Thread(target=self._logout_work, name="tg-logout", daemon=True).start()

    def _logout_work(self):
        if self.client is not None:            # 同一个 session 不能两处同时用
            async def drop():
                with contextlib.suppress(Exception):
                    await self.client.disconnect()
            with contextlib.suppress(Exception):
                self.submit(drop()).result(timeout=5)
            self.client = None
            self.entity = None
        src = SESSION.with_suffix(".session")
        moved: Path | None = None
        try:
            if src.exists():
                moved = src.with_name(
                    src.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
                src.replace(moved)
        except Exception as e:
            self.ui(self.status, "退出登录失败：%s" % e)
            return
        self.ui_cfg = ui_settings_save(last_me=None)

        def done():
            self.me = None
            # 一次清干净：列表 / 左侧话题计数 / 命中数 / 文件数与大小 / 会话名 / 搜索框
            # 全清，状态栏只留「未登录 —— 已退出登录；session 已备份为 …」（备份保留）。
            snap = self.reset_after_logout(moved.name if moved else "")
            log("退出登录后控件读回：%s" % json.dumps(snap, ensure_ascii=False))
        self.ui(done)

    def on_open_login(self):
        """「登录」按钮：打开登录面板（国家下拉 + 号码 + api 凭据 + 检查登录状态）。"""
        if self.busy:
            return
        panel = getattr(self, "login_panel", None)
        if panel is not None and panel.alive():
            panel.lift()
            return
        self.login_panel = LoginPanel(self)

    def on_login(self):
        """老入口（simpledialog 弹框）退役：统一走登录面板。"""
        self.on_open_login()

    def selftest(self) -> list[str]:
        """验收用（不联网）：登录态 / 排序 / 搜索 / 下载目录持久化，逐条给 PASS/FAIL。"""
        out: list[str] = []
        fails: list[str] = []
        self._quiet = True
        orig_sort = (self.sort_col, self.sort_desc)
        try:
            # ---- 1) 登录态：注入一个 me，登录按钮必须消失 ----
            fake = {"ok": True, "id": 123456789, "name": "自检账号",
                    "username": "selftest", "phone": "+8613800000000"}
            self.apply_login_state(fake)
            self.root.update_idletasks()
            login_mgr = self.btn_login.winfo_manager()
            me_text = self.lbl_me.cget("text")
            out.append("登录态: btn_login.manager=%r（空=隐藏） lbl_me=%r "
                       "btn_logout.manager=%r"
                       % (login_mgr, me_text, self.btn_logout.winfo_manager()))
            (out if login_mgr == "" else fails).append(
                "登录态: PASS" if login_mgr == "" else "登录态: FAIL（登录按钮仍可见）")
            # 未登录时按钮要回来
            self.apply_login_state(None)
            self.root.update_idletasks()
            out.append("登录态(未登录): btn_login.manager=%r"
                       % self.btn_login.winfo_manager())

            # ---- 2) 排序：假数据（时间默认倒序 → 点「文件名」升序 → 再点降序）----
            now = datetime.now(timezone.utc)
            e_new = Entry(3, "beta.zip", 300, now)
            e_old = Entry(1, "Alpha.txt", 100,
                          datetime.fromtimestamp(now.timestamp() - 600, timezone.utc))
            e_mid = Entry(2, "gamma.iso", 200,
                          datetime.fromtimestamp(now.timestamp() - 300, timezone.utc))
            self.entries = [e_old, e_mid, e_new]
            self.groups = {}
            self.current_topic = None
            self.sort_col, self.sort_desc = "date", True

            def rows() -> list[str]:
                return [self.tree_files.item(i, "values")[0]
                        for i in self.tree_files.get_children()]

            self.render_files(None)
            r_default = rows()
            self.on_sort("name")
            r_asc = rows()
            head_asc = self.tree_files.heading("name", "text")
            self.on_sort("name")
            r_desc = rows()
            head_desc = self.tree_files.heading("name", "text")
            self.on_sort("size")
            r_size = rows()
            self.on_sort("date")
            r_date = rows()
            want_default = ["beta.zip", "gamma.iso", "Alpha.txt"]     # 时间倒序
            want_asc = ["Alpha.txt", "beta.zip", "gamma.iso"]          # 名字升序
            want_desc = ["gamma.iso", "beta.zip", "Alpha.txt"]         # 名字降序
            want_size = ["Alpha.txt", "gamma.iso", "beta.zip"]         # 大小升序
            out.append("排序: 默认=%s / 文件名↑=%s(%r) / 文件名↓=%s(%r) / 大小↑=%s / 时间↓=%s"
                       % (r_default, r_asc, head_asc, r_desc, head_desc, r_size, r_date))
            for label, got, want in (("默认时间↓", r_default, want_default),
                                     ("文件名↑", r_asc, want_asc),
                                     ("文件名↓", r_desc, want_desc),
                                     ("大小↑", r_size, want_size),
                                     ("时间↓(回)", r_date, want_default)):
                (out if got == want else fails).append(
                    "排序 %s: %s" % (label, "PASS" if got == want else "FAIL（%s）" % got))
            for label, head, arrow in (("文件名↑", head_asc, "▲"),
                                       ("文件名↓", head_desc, "▼")):
                (out if arrow in head else fails).append(
                    "表头箭头 %s: %r → %s" % (label, head, "PASS" if arrow in head else "FAIL"))

            # ---- 3) 搜索：忽略大小写的子串，命中数 + 清空恢复 ----
            self.var_search.set("ALPHA")
            r_hit = rows()
            lbl = self.lbl_match.cget("text")
            self.var_search.set("p")                    # 命中 Alpha.txt / beta.zip
            r_hit2 = rows()
            lbl2 = self.lbl_match.cget("text")
            self.on_clear_search()
            r_clear = rows()
            lbl3 = self.lbl_match.cget("text")
            want_hit2 = ["beta.zip", "Alpha.txt"]       # 时间倒序
            out.append("搜索: 'ALPHA'→%s %r / 'p'→%s %r / 清空→%s %r"
                       % (r_hit, lbl, r_hit2, lbl2, r_clear, lbl3))
            for label, got, want in (("ALPHA 命中 1", (r_hit, lbl), (["Alpha.txt"], "命中 1 / 共 3")),
                                     ("p 命中 2", (r_hit2, lbl2), (want_hit2, "命中 2 / 共 3")),
                                     ("清空恢复", (r_clear, lbl3), (want_default, "命中 3 / 共 3"))):
                (out if got == want else fails).append(
                    "搜索 %s: %s" % (label, "PASS" if got == want else "FAIL（%r ≠ %r）" % (got, want)))

            # ---- 4) 下载目录：走 GUI 的 set_dest → 写 ui_settings.json → 读回 ----
            orig_dest = str(self.dest)
            probe = SESSION.parent / "selftest-dest"
            self.set_dest(probe)
            saved = ui_settings_load()
            out.append("下载目录: set_dest(%s) → ui_settings.dest=%r 文件存在=%s 目录已建=%s"
                       % (probe, saved.get("dest"), UI_SETTINGS_FILE.exists(),
                          Path(saved["dest"]).is_dir()))
            ok4 = str(saved.get("dest")) == str(probe) and Path(saved["dest"]).is_dir()
            (out if ok4 else fails).append(
                "下载目录持久化: %s" % ("PASS" if ok4 else "FAIL"))
            self.set_dest(orig_dest)                     # 复原（不留测试痕迹）
            out.append("下载目录(复原)=%r / confirm_download=%r / sort=%s%s"
                       % (ui_settings_load().get("dest"), ui_settings_load().get("confirm_download"),
                          self.sort_col, "↓" if self.sort_desc else "↑"))

            # ---- 5) 控件清单里的事实在 ----
            out.append("搜索框: %r  保存到: %r  取消按钮: manager=%r（空闲时应为空）"
                       % (self.ent_search.get(), self.var_dest.get(),
                          self.btn_cancel.winfo_manager()))
            # ---- 6) 登录面板：国家下拉默认 +86 / 号码校验驱动按钮 / 预览脱敏 / 诊断三行 ----
            panel = LoginPanel(self)
            panel.win.withdraw()
            self.root.update_idletasks()
            default_country = panel.var_country.get()
            choices = list(panel.cmb_country.cget("values"))
            choices_ok = ("+86 中国大陆" in choices and "+852 香港" in choices
                          and "+886 台湾" in choices and "+1 美国/加拿大" in choices)
            panel.var_local.set("13800000000")
            self.root.update_idletasks()
            prev_ok = panel.var_preview.get()
            btn_ok = "disabled" not in str(panel.btn_send.cget("state"))
            panel.var_local.set("+86 138")
            self.root.update_idletasks()
            prev_bad = panel.var_preview.get()
            btn_bad = "disabled" in str(panel.btn_send.cget("state"))
            # 诊断报告的第一行取决于「session 文件在不在盘上」——自检不能吃本机状态：
            # 先摆一个空的探针 session（只是存在，不参与任何连接），验完就删掉。
            probe_sess = SESSION.parent / "selftest-probe" / "tg.session"
            with contextlib.suppress(Exception):
                probe_sess.parent.mkdir(parents=True, exist_ok=True)
                probe_sess.write_bytes(b"")
            rep = diagnose_login(session=probe_sess, proxy="socks5://127.0.0.1:7897",
                                 proxy_ok=True, api_id=123456, last_api_id=123456,
                                 me={"ok": True, "id": 1, "name": "自检", "username": "st",
                                     "phone": "+8613800000000"})
            with contextlib.suppress(Exception):
                shutil.rmtree(probe_sess.parent, ignore_errors=True)
            panel.show_report(rep)
            self.root.update_idletasks()
            rep_text = panel.txt_report.get("1.0", "end").strip()
            # 登录入口：两组按钮都得在（「验证码登录」+「使用 Telegram 登录（手机确认）」）
            inv_panel = "\n".join(widget_inventory(panel.win))
            group_ok = TG_LOGIN_GROUP_TEXT in inv_panel and "验证码登录" in inv_panel
            link_btns = (str(panel.btn_copy_link.cget("text")),
                         str(panel.btn_open_link.cget("text")))
            qr_btn_text = str(panel.btn_qr.cget("text"))
            code_note_ok = "next_type=None" in str(panel.lbl_code_note.cget("text"))
            why_ok = "MTProto" in str(panel.lbl_tg_why.cget("text"))
            desktop_ok = panel.desktop_detected == tg_desktop_detected()
            panel.close()
            ok6 = (default_country == DEFAULT_COUNTRY and choices_ok and btn_ok
                   and btn_bad and "138" in prev_ok and "不要带" in prev_bad
                   and "一切正常" in rep_text and self.login_panel is None)
            out.append("登录面板: 默认=%r 选项齐全=%s 按钮可点/置灰=%s/%s 预览=%r 诊断末行=%r"
                       % (default_country, choices_ok, btn_ok, btn_bad, prev_ok,
                          rep_text.splitlines()[-1][:48] if rep_text else ""))
            (out if ok6 else fails).append("登录面板: %s" % ("PASS" if ok6 else "FAIL"))
            # ---- 7) 登录入口：「使用 Telegram 登录（手机确认）」+ 深链 ----
            dl = tg_login_deeplink("tg://login?token=abc123")
            dl_bad = tg_login_deeplink("")
            ok7 = (group_ok and link_btns == ("复制登录链接", "打开链接")
                   and qr_btn_text == panel.QR_BTN_TEXT and code_note_ok and why_ok
                   and desktop_ok and dl == "tg://login?token=abc123" and dl_bad == "")
            out.append("登录入口: 两组=%s 扫码=%r 链接按钮=%s 验证码说明=%s 原理说明=%s "
                       "桌面版检测=%s 深链=%r/空=%r"
                       % (group_ok, qr_btn_text, link_btns, code_note_ok, why_ok,
                          panel.desktop_detected, dl, dl_bad))
            (out if ok7 else fails).append("登录入口: %s" % ("PASS" if ok7 else "FAIL"))

            # ---- 8) 退出登录：界面必须清成「未登录」，一项都不许留 ----
            self.entries = [e_old, e_mid, e_new]      # 先摆出「上一次的数据」
            self.groups = {}
            self.var_search.set("")
            self.lbl_chat.configure(text="tgshelf (group 1234567890)")
            self.lbl_count.configure(text="3 个文件 / 600 B")
            self.render_tree()
            self.render_files(None)
            before = self.logged_out_snapshot()
            snap = self.reset_after_logout("tg.session.bak-20260101-000000")
            self.root.update_idletasks()
            bad = logged_out_problems(snap)
            out.append("退出登录清空: 清前 rows=%s dirs=%s match=%r count=%r chat=%r"
                       % (before["tree_files_rows"], before["tree_dirs_rows"],
                          before["lbl_match"], before["lbl_count"], before["lbl_chat"]))
            out.append("退出登录清空: 清后 %s" % json.dumps(snap, ensure_ascii=False))
            (out if not bad else fails).append(
                "退出登录清空: %s" % ("PASS" if not bad else "FAIL（%s）" % "；".join(bad)))
        finally:
            self._quiet = False
            self.entries = []
            self.sort_col, self.sort_desc = orig_sort          # 别把用户的排序偏好改掉
            self.ui_cfg = ui_settings_save(sort_col=self.sort_col,
                                           sort_desc=self.sort_desc)
            self.var_search.set("")
            self.apply_login_state(self.ui_cfg.get("last_me") or None)
            self.render_tree()                                 # 清掉「未登录」占位行
            with contextlib.suppress(Exception):
                self.lbl_chat.configure(text=chat_title_short(self.chat))
        out.append("RESULT: %s" % ("OK" if not fails else "FAIL " + " ; ".join(fails)))
        return out

    def shutdown(self):
        async def bye():
            if self.client:
                await self.client.disconnect()
        try:
            self.submit(bye()).result(timeout=3)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def widget_inventory(widget, depth: int = 0) -> list[str]:
    out = []
    text = ""
    try:
        text = str(widget.cget("text") or "")
    except Exception:
        try:
            text = str(widget.cget("textvariable") or "")
        except Exception:
            text = ""
    out.append("%s%s%s" % ("  " * depth, widget.winfo_class(),
                           (" " + text) if text else ""))
    for ch in widget.winfo_children():
        out.extend(widget_inventory(ch, depth + 1))
    return out


def cmd_gui(args) -> int:
    """默认 = 网盘式界面（pywebview + WebView2）；`--tk` 走老的 tkinter 单窗口。

    为什么两套并存：tkinter 那套是 `--selftest` 的结构自检与 254 条 pytest 的落点，
    拆掉等于把验收基线一起拆了；网盘式界面是新默认，包一层 js_api 复用同一批函数。
    """
    web_selftest = str(getattr(args, "web_selftest", "") or "")
    if not getattr(args, "selftest", False) and not getattr(args, "tk", False):
        if not web_selftest:
            # 只有一个进程能用这份 session（两个进程同用 = Telegram 把 key 作废）
            ok, why = acquire_single_instance()
            if not ok:
                say(why, log_name="instance.txt")
                return 3
        try:
            import tgshelf_web
        except Exception as e:                      # noqa: BLE001
            log("[错误] 网盘界面起不来（%s: %s）→ 回退 tkinter 界面"
                % (type(e).__name__, e))
            write_log("web-gui.txt", "import tgshelf_web 失败：%s: %s" % (type(e).__name__, e))
        else:
            try:
                code = tgshelf_web.run(
                    args, autoclose=float(getattr(args, "autoclose", 0) or 0),
                    web_selftest=web_selftest)
                if code == 0:
                    return 0
                log("[错误] 网盘界面退出码 %d（缺 pywebview / 读界面文件失败）→ 回退 tkinter 界面"
                    % code)
            except Exception as e:                  # noqa: BLE001
                log("[错误] 网盘界面异常（%s: %s）→ 回退 tkinter 界面"
                    % (type(e).__name__, e))
                write_log("web-gui.txt", "webview 异常：%s: %s" % (type(e).__name__, e))
    import tkinter as tk
    if not getattr(args, "selftest", False):
        ok, why = acquire_single_instance()
        if not ok:
            say(why, log_name="instance.txt")
            return 3
    root = tk.Tk()
    app = GuiApp(root, chat=args.chat, args=args)
    gui_build(app)
    log(app.geometry_note)
    log(app.theme_note)

    if args.selftest:
        lines = app.selftest()
        inv = widget_inventory(root)
        log("控件清单（%d 个）：" % len(inv))
        for line in inv:
            log("  " + line)
        log("--- 结构自检（不联网）---")
        for line in lines:
            log(line)
            write_log("selftest.txt", line)
        write_log("selftest.txt", "控件 %d 个 / %s / %s" % (len(inv), app.theme_note,
                                                           app.geometry_note))
        ok = not any(line.startswith("RESULT: FAIL") for line in lines)
        log("chat=%s  dest=%s  ui_settings=%s" % (args.chat, app.dest, UI_SETTINGS_FILE))
        log("gui selftest %s" % ("ok" if ok else "FAILED"))
        app.shutdown()
        root.destroy()
        return 0 if ok else 1

    def on_close():
        app.shutdown()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    if args.autoclose:
        def auto():
            rows = len(app.tree_files.get_children())
            dirs = len(app.tree_dirs.get_children())
            log("dirs=%d rows=%d match=%r count_label=%r status=%r queue=%r login=%r"
                % (dirs, rows, app.lbl_match.cget("text"), app.lbl_count.cget("text"),
                   app.var_status.get(), app.var_queue.get(), app.lbl_me.cget("text")))
            log("login_btn_visible=%r dest=%r" % (bool(app.btn_login.winfo_manager()),
                                                  app.var_dest.get()))
            log("gui ok")
            on_close()
        root.after(int(args.autoclose * 1000), auto)
    root.after(150, app.bootstrap)          # 先验登录态（已登录就不显示登录按钮），再刷新
    root.mainloop()
    return 0


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tgshelf",
                                description="把 Telegram 当网盘用（Saved Messages 优先）")
    p.add_argument("--proxy", default="", help="例 socks5://127.0.0.1:7897；默认取 TG_PROXY 或 Windows 系统代理")
    p.add_argument("--no-proxy", action="store_true", help="直连（不使用任何代理）")
    p.add_argument("--chat", default="",
                   help="会话：默认取 bucket.json 的 chat_id；也可 me / @username / 数字 id")
    sub = p.add_subparsers(dest="cmd", required=True)

    TOPIC_HELP = "话题：bucket.json 里的名字（照片/文档/…）或 topic id"

    login = sub.add_parser("login", help="交互式登录（手机号 + 验证码），或 --check 只验 session")
    login.add_argument("--check", action="store_true",
                       help="只验证现有 session（get_me），不发任何请求给他人")
    login.add_argument("--phone", default="", help="手机号（带国家码）；不传就交互式提示")
    login.add_argument("--code", default="", help="验证码；不传就交互式提示")
    login.add_argument("--password", default="", help="两步验证密码；只在需要时用")
    login.add_argument("--session", default="", help="session 路径，默认 state/tg.session")
    login.set_defaults(func=cmd_login)

    ls = sub.add_parser("ls", help="列出会话里的文件消息")
    ls.add_argument("--chat", default=argparse.SUPPRESS)
    ls.add_argument("--topic", default=None, help=TOPIC_HELP + "；不传=按话题分组列全桶")
    ls.add_argument("--json", action="store_true", help="输出 JSON")
    ls.add_argument("--limit", type=int, default=None, help="只取最近 N 条")
    ls.set_defaults(func=cmd_ls)

    put = sub.add_parser("put", help="上传文件")
    put.add_argument("paths", nargs="*", help="本地文件路径（可多个）")
    put.add_argument("--chat", default=argparse.SUPPRESS)
    put.add_argument("--topic", default=None, help=TOPIC_HELP + "；不传=General")
    put.add_argument("--dir", default="", help="兼容老约定，写进 caption：dir=照片/2026")
    put.add_argument("--caption", default="", help="附带的说明文字（另起一行）")
    put.add_argument("--sleep", type=float, default=0, help="每个文件之间歇 N 秒（防风控）")
    put.add_argument("--workers", type=int, default=0,
                     help="并发分片数；0=按 RTT 自动（>200ms 16 / 100-200ms 8 / 其余 4）")
    put.add_argument("--conns", type=int, default=1,
                     help="并行 TCP 连接数（默认 1；代理按连接限速时才需要调大）")
    put.add_argument("--no-resume", action="store_true",
                     help="忽略已有断点进度，从零开始传")
    put.add_argument("--clean", action="store_true",
                     help="先清掉 %d 天前的续传残留（可单独使用）" % RESUME_KEEP_DAYS)
    put.set_defaults(func=cmd_put)

    get = sub.add_parser("get", help="下载文件")
    get.add_argument("target", help="文件名（可模糊）或 msg_id")
    get.add_argument("--chat", default=argparse.SUPPRESS)
    get.add_argument("--topic", default=None, help=TOPIC_HELP + "；不传=全桶按 msg_id 找")
    get.add_argument("--dest", default="", help="下载目录，默认 %%USERPROFILE%%\\Downloads\\tgshelf")
    get.set_defaults(func=cmd_get)

    share = sub.add_parser("share", help="打印消息链接")
    share.add_argument("msg_id", type=int)
    share.add_argument("--chat", default=argparse.SUPPRESS)
    share.set_defaults(func=cmd_share)

    gui = sub.add_parser("gui", help="网盘式界面（默认；--tk 走老的 tkinter 窗口）")
    gui.add_argument("--chat", default=argparse.SUPPRESS)
    gui.add_argument("--tk", action="store_true", help="用 tkinter 老界面（结构自检也走它）")
    gui.add_argument("--selftest", action="store_true",
                     help="tkinter 界面：只建界面、打印控件清单后退出")
    gui.add_argument("--web-selftest", default="",
                     help="网盘界面：开窗后跑 DOM+API 自检，写 logs/<名字>，然后自动关窗")
    gui.add_argument("--debug", action="store_true", help="WebView2 开发者工具")
    gui.add_argument("--demo-job", action="store_true",
                     help="网盘界面：列表读出来就把最小文件加进下载队列（截「传输列表」用）")
    gui.add_argument("--autoclose", type=float, default=0, help="N 秒后自动关窗并打印 gui ok")
    gui.add_argument("--workers", type=int, default=0,
                     help="并发分片数；0=按 RTT 自动")
    gui.set_defaults(func=cmd_gui)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        argv = ["gui"]              # 双击 exe / 不带参数 = 直接出窗口
    console_probe()                 # 只在 TGSHELF_CONSOLE_PROBE=1 时写 logs\console.txt
    for note in migrate_state():    # 老 exe 目录里的 session → 新的固定目录（一次性）
        log(note)
        write_log("migrate.txt", note)
    args = build_parser().parse_args(argv)
    if not getattr(args, "chat", ""):
        args.chat = chat_default()          # bucket.json 的 chat_id 优先，没有才 me
    report_session_copies()                 # 防复制检查：同源副本只提示，不删文件、不拦启动
    try:
        return args.func(args)
    except KeyboardInterrupt:
        log("\n已中断")
        return 130
    except SystemExit:
        raise
    except Exception as e:
        msg = str(e) or type(e).__name__
        log("\n[错误] %s: %s" % (type(e).__name__, msg))
        low = msg.lower()
        if "proxy" in low or "connection" in low or "timeout" in low:
            log("提示：先看代理。TG_PROXY / 系统代理指向的端口在不在监听，"
                "Clash 是不是关掉了；想直连就加 --no-proxy。")
        return 1
    finally:
        release_single_instance()


if __name__ == "__main__":
    sys.exit(main())
