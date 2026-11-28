"""TG网盘 —— 网盘式界面（pywebview + WebView2 原生窗口）。

分工（和 spacehub 同一套做法）：
- 本文件 = js_api 层。界面（assets/index.html + app.css + app.js）只调这里的方法，
  每个方法都返回可直接 json 序列化的 dict；慢动作一律「立刻返回 + 前端轮询快照」。
- 网络动作不在这里重写：列目录走 `fetch_entries`、下载走 `download_entry`、
  上传走 `upload_file_auto`、登录走 `do_qr_login` / `do_login` / `do_check`。
- 不起本地 HTTP 服务、不拉外部浏览器：`webview.create_window(html=...)` 直接把
  打包进 exe 的 HTML 塞进 WebView2（「起服务 + 开浏览器」是杀软眼里最像木马的组合）。

为什么 assets 是「三份文件、一个页面」：pywebview 的 `html=` 走 NavigateToString，
没有 base URL，外链 CSS/JS 加载不到。所以 index.html 里留两个占位符，
`render_html()` 把 app.css / app.js 内联进去 —— 源码仍是分开的三份，好改好读。
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import tgshelf as T

APP_TITLE = "TG网盘"

SECTIONS = ("files", "recent", "starred", "trash", "transfers", "settings")

SECTION_TITLE = {
    "files": "我的文件",
    "recent": "最近",
    "starred": "收藏",
    "trash": "回收站",
    "transfers": "传输列表",
    "settings": "设置",
}

# 回收站 / 收藏都是本地概念：Telegram 侧没有回收站，也没有「收藏夹」API。
FAV_FILE = T.STATE / "favorites.json"
TRASH_FILE = T.STATE / "trash.json"
WEB_SETTINGS_FILE = T.STATE / "web_ui.json"
WEB_SETTINGS_DEFAULT = {
    "view": "list",           # list | grid
    "sort_col": "date",
    "sort_desc": True,
    "transfers_open": True,
    "dir_filter": "",
}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _read_json(path: Path, default):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
    return raw if isinstance(raw, type(default)) else default


def _write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        T.log("写 %s 失败：%s" % (path, e))


def web_settings_load() -> dict:
    data = dict(WEB_SETTINGS_DEFAULT)
    raw = _read_json(WEB_SETTINGS_FILE, {})
    if isinstance(raw, dict):
        data.update(raw)
    if data.get("view") not in ("list", "grid"):
        data["view"] = "list"
    if data.get("sort_col") not in T.SORT_COLS:
        data["sort_col"] = "date"
    data["sort_desc"] = bool(data.get("sort_desc", True))
    data["transfers_open"] = bool(data.get("transfers_open", True))
    data["dir_filter"] = str(data.get("dir_filter") or "")
    return data


def web_settings_save(**kv) -> dict:
    data = web_settings_load()
    data.update({k: v for k, v in kv.items() if v is not None})
    _write_json(WEB_SETTINGS_FILE, data)
    return data


def copy_text(text: str) -> bool:
    """写 Windows 剪贴板（CF_UNICODETEXT）。

    WebView2 里 `navigator.clipboard` 要 secure context，`html=` 加载的页面不是，
    所以复制走 Python。**每个 Win32 函数都写 argtypes/restype** —— 不声明 64 位
    指针会被截成 32 位，GlobalLock 拿到野指针直接 access violation。
    """
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        GMEM_MOVEABLE, CF_UNICODETEXT = 0x0002, 13
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.restype = ctypes.c_bool
        k32.GlobalFree.argtypes = [ctypes.c_void_p]
        k32.GlobalFree.restype = ctypes.c_void_p
        u32.OpenClipboard.argtypes = [ctypes.c_void_p]
        u32.OpenClipboard.restype = ctypes.c_bool
        u32.EmptyClipboard.restype = ctypes.c_bool
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.CloseClipboard.restype = ctypes.c_bool

        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            buf = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(buf)
            handle = k32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not handle:
                return False
            ptr = k32.GlobalLock(handle)
            if not ptr:
                k32.GlobalFree(handle)
                return False
            ctypes.memmove(ptr, buf, size)
            k32.GlobalUnlock(handle)
            if not u32.SetClipboardData(CF_UNICODETEXT, handle):
                k32.GlobalFree(handle)
                return False
            return True
        finally:
            u32.CloseClipboard()
    except Exception as e:  # noqa: BLE001
        T.log("复制到剪贴板失败：%s" % e)
        return False


def type_label(name: str, mime: str = "") -> str:
    """类型列：优先扩展名，没有就退到 MIME 的大类。"""
    ext = Path(name or "").suffix.lower().lstrip(".")
    if ext:
        return ext.upper() + " 文件"
    if mime:
        main = mime.split("/")[0]
        return {"video": "视频", "audio": "音频", "image": "图片"}.get(main, "文件")
    return "文件"


def date_human(dt) -> str:
    if not dt:
        return "--"
    try:
        local = dt.astimezone()
    except Exception:  # noqa: BLE001
        return "--"
    now = datetime.now(timezone.utc)
    days = (now - dt).total_seconds() / 86400.0
    if days < 1:
        return local.strftime("今天 %H:%M")
    if days < 2:
        return local.strftime("昨天 %H:%M")
    if days < 365:
        return local.strftime("%m-%d %H:%M")
    return local.strftime("%Y-%m-%d")


def avatar_text(me: dict | None) -> str:
    """头像位上的字：名字首字（中文取第一个字，英文取首字母）。"""
    if not me:
        return ""
    name = str(me.get("name") or me.get("username") or "").strip()
    return name[:1].upper() if name else "T"


def who_line(me: dict | None) -> str:
    if not me:
        return ""
    uname = str(me.get("username") or "")
    if uname:
        return "@" + uname
    phone = str(me.get("phone") or "")
    if len(phone) >= 4:
        return "尾号 " + phone[-4:]
    return "id=%s" % me.get("id")


# --------------------------------------------------------------------------
# 传输任务
# --------------------------------------------------------------------------
@dataclass
class WebJob:
    jid: int
    kind: str                    # download | upload
    name: str
    state: str = "排队"           # 排队/下载中/上传中/完成/失败/已取消/已暂停
    done: int = 0
    total: int = 0
    started: float = 0.0
    note: str = ""
    entry: object = None         # Entry | None
    path: Path | None = None
    dest: Path | None = None
    files: list = field(default_factory=list)   # 上传：[(Path, dir, topic)]
    cancel: threading.Event = field(default_factory=threading.Event)
    created: float = field(default_factory=time.time)

    def speed(self) -> float:
        dt = (time.monotonic() - self.started) if self.started else 0.0
        return (self.done / dt) if dt > 0.2 else 0.0

    @property
    def finished(self) -> bool:
        """排队/进行中之外都算「已结束」（面板上可清除）。"""
        return self.state in ("完成", "失败", "已取消")

    def as_dict(self) -> dict:
        pct = (self.done / self.total * 100.0) if self.total else 0.0
        spd = self.speed()
        eta = "--"
        if spd > 0 and self.total and self.done < self.total:
            eta = "%ds" % max(0, int((self.total - self.done) / spd))
        return {
            "id": self.jid, "kind": self.kind, "name": self.name, "state": self.state,
            "pct": round(min(100.0, max(0.0, pct)), 1),
            "done": T.human_size(self.done), "total": T.human_size(self.total),
            "speed": T.human_speed(spd) if spd else "--", "eta": eta,
            "note": self.note,
            "active": self.state in ("下载中", "上传中", "合并中"),
            "finished": self.state in ("完成", "失败", "已取消"),
        }


# --------------------------------------------------------------------------
# 登录 IO：把 do_qr_login / do_login 的 ask() 变成「前端填一个、后端拿一个」
# --------------------------------------------------------------------------
class WebLoginIo(T.LoginIo):
    def __init__(self, api: "WebApi"):
        self.api = api
        self._answer: str | None = None
        self._event = threading.Event()

    def ask(self, text: str, secret: bool = False) -> str:
        self.api._login_waiting = {"prompt": text, "secret": bool(secret)}
        self._answer = None
        self._event.clear()
        deadline = time.monotonic() + 300
        while not self._event.wait(0.2):
            if time.monotonic() > deadline or self.api._login_canceled:
                self.api._login_waiting = None
                raise T.LoginCancelled("登录输入超时 / 已取消")
        self.api._login_waiting = None
        return str(self._answer or "").strip()

    def supply(self, value: str) -> None:
        self._answer = value
        self._event.set()

    def info(self, text: str) -> None:
        T.write_log("web-login.txt", text)
        self.api._push_status(str(text))

    def notice(self, text: str) -> None:
        T.write_log("web-login.txt", text)
        self.api._login_note = str(text)


# --------------------------------------------------------------------------
# js_api
# --------------------------------------------------------------------------
class WebApi:
    """界面唯一入口。所有方法都可被 JS 直接 await。"""

    def __init__(self, chat: str = "me", args=None):
        self.chat = chat or "me"
        self.args = args
        self.lock = threading.RLock()
        self.entries: list = []
        self.groups: dict = {}
        self.topic: int | None = None
        self.dir_filter: str = ""
        cfg = web_settings_load()
        self.view: str = cfg["view"]
        self.sort_col: str = cfg["sort_col"]
        self.sort_desc: bool = cfg["sort_desc"]
        self.transfers_open: bool = cfg["transfers_open"]
        self.section: str = "files"
        self.query: str = ""
        self.status: str = "准备就绪"
        self.progress: float = 0.0
        self.busy: bool = False
        self.entries_version: int = 0
        self.dest: Path = Path(str(T.ui_settings_load()["dest"]))
        self.ui_cfg: dict = T.ui_settings_load()
        self.me: dict | None = self.ui_cfg.get("last_me") or None
        self.login_err: str = ""
        self.login_busy: bool = False
        self.login_waiting: dict | None = None
        self.login_note: str = ""
        self.login_qr: dict | None = None
        self._login_canceled: bool = False
        self._login_io: WebLoginIo | None = None
        # 收藏 / 回收站（本地清单）
        self.favorites: list[int] = [int(x) for x in _read_json(FAV_FILE, []) if str(x).isdigit()]
        self.trash: list[dict] = [d for d in _read_json(TRASH_FILE, []) if isinstance(d, dict)]
        # 传输队列
        self.jobs: list[WebJob] = []
        self.pending: deque[WebJob] = deque()
        self.job_seq: int = 0
        self.runner: threading.Thread | None = None
        self._window = None
        self.client = None
        self.entity = None
        self.chat_title: str = ""
        self.copy_notes: list[str] = []
        self.closed: bool = False
        # telethon 是 asyncio 的：网络动作全丢到自己的 loop 线程
        self.loop = asyncio.new_event_loop()
        self.worker = threading.Thread(target=self._loop_main, name="tg-loop", daemon=True)
        self.worker.start()
        T.log("web gui: state=%s dest=%s chat=%s" % (T.STATE, self.dest, self.chat))

    # ---- 线程 / 状态 ------------------------------------------------------
    def _loop_main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _push_status(self, text: str) -> None:
        with self.lock:
            self.status = text

    def _set_progress(self, pct: float) -> None:
        with self.lock:
            self.progress = max(0.0, min(100.0, float(pct)))

    # ---- 网络 ------------------------------------------------------------
    async def _ensure(self):
        """惰性连接：第一次真要数据时才连，连不上把原因原样抛给前端。"""
        if self.client is not None:
            return self.client, self.entity
        raw = T.proxy_raw(self.args)
        proxy = T.parse_proxy(raw) if raw else None
        if proxy and not T.proxy_alive(proxy):
            raise RuntimeError("代理不通：" + raw)
        client = T.get_client(self.args)
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            raise RuntimeError("session 未授权（%s）—— 点右上角「登录」登一次" % T.SESSION.with_suffix(".session"))
        entity = await T.resolve_entity(client, self.chat)
        self.client, self.entity = client, entity
        self.chat_title = T.chat_title(entity)
        return client, entity

    async def _do_check(self):
        return await T.do_check(self.args)

    async def _do_refresh(self):
        """两段式：先取最近 300 条让界面立刻有东西（网盘首屏不该等全量），再补全量。"""
        client, entity = await self._ensure()
        t0 = time.monotonic()
        quick = await T.fetch_entries(client, entity, limit=300)
        self._publish(entity, quick)
        T.log("refresh: 首屏 %d 条，用 %.1fs" % (len(quick), time.monotonic() - t0))
        t1 = time.monotonic()
        full = await T.fetch_entries(client, entity, limit=None)
        T.log("refresh: 全量 %d 条，用 %.1fs（首屏 %.1fs）"
              % (len(full), time.monotonic() - t1, t1 - t0))
        return entity, full

    def _publish(self, entity, entries) -> None:
        with self.lock:
            self.entity = entity
            self.entries = entries
            self.groups = T.group_by_topic(entries)
            self.entries_version += 1
            self.chat_title = T.chat_title(entity)

    # ---- 登录态 ----------------------------------------------------------
    def bootstrap(self) -> dict:
        """窗口起来第一件事：先把上次验证过的身份摆上，再后台校验一次（不阻塞开窗）。"""
        self.copy_notes = T.report_session_copies()
        if self.me and self.me.get("ok"):
            self._push_status("已登录：%s（正在重新校验…）" % T.me_line(self.me))
        else:
            self._push_status("正在校验登录状态（%s）…" % T.SESSION.with_suffix(".session"))
        threading.Thread(target=self._check_worker, name="tg-check", daemon=True).start()
        return self.hello()

    def _check_worker(self) -> None:
        try:
            res = self.submit(self._do_check()).result(timeout=90)
        except SystemExit as e:
            self._apply_login(None, str(e.code or "缺 TG_API_ID / TG_API_HASH"))
            return
        except Exception as e:  # noqa: BLE001
            self._apply_login(None, "%s: %s" % (type(e).__name__, e))
            return
        if res.get("ok"):
            self._apply_login(res)
            self.ui_cfg = T.ui_settings_save(last_me=res)
            msg = "已登录：%s" % T.me_line(res)
            if self.copy_notes:
                msg += "｜" + self.copy_notes[0]
            self._push_status(msg)
            self.refresh_async()
        else:
            why = str(res.get("why") or res.get("err") or "")
            if why:
                T.write_log("check.txt", "启动校验失败：%s｜%s" % (res.get("path", ""), why))
            self._apply_login(None, why)
            self._push_status("session 不在登录状态（%s）—— 点右上角「登录」登一次"
                              % res.get("path", ""))

    def _apply_login(self, res: dict | None, err: str = "") -> None:
        with self.lock:
            self.me = res if (res and res.get("ok")) else None
            self.login_err = err

    def login_state(self) -> dict:
        with self.lock:
            me = dict(self.me) if self.me else None
            return {"ok": bool(me), "me": me, "name": (me or {}).get("name", ""),
                    "who": who_line(me), "avatar": avatar_text(me),
                    "err": self.login_err, "busy": self.login_busy,
                    "waiting": self.login_waiting, "note": self.login_note,
                    "qr": self.login_qr}

    # ---- 列目录 ----------------------------------------------------------
    def refresh_async(self) -> dict:
        if self.busy:
            return {"accepted": False, "why": "正在读取"}
        self.busy = True
        self._push_status("正在读取会话…")
        threading.Thread(target=self._refresh_worker, name="tg-refresh", daemon=True).start()
        return {"accepted": True}

    def _refresh_worker(self) -> None:
        t0 = time.monotonic()
        try:
            entity, entries = self.submit(self._do_refresh()).result()
        except Exception as e:  # noqa: BLE001
            self.busy = False
            T.log("refresh 失败（%.1fs）：%s: %s" % (time.monotonic() - t0,
                                                  type(e).__name__, e))
            self._push_status("刷新失败：%s" % T.entity_error_text(e))
            return
        self._publish(entity, entries)
        self.busy = False
        self._push_status("就绪｜%d 个文件 / %s（%.1fs）" % (
            len(entries), T.human_size(sum(e.size for e in entries)),
            time.monotonic() - t0))

    def _scope(self) -> list:
        """当前分区 → 候选 Entry 列表（全部在内存里，切分区不联网）。"""
        with self.lock:
            entries = list(self.entries)
            topic = self.topic
            section = self.section
            favs = set(self.favorites)
        if section == "recent":
            return entries
        if section == "starred":
            return [e for e in entries if e.msg_id in favs]
        if section == "trash":
            gone = {int(d.get("msg_id") or 0) for d in self.trash}
            return [e for e in entries if e.msg_id in gone]
        if topic is not None:
            return [e for e in entries if e.topic_id == int(topic)]
        return entries

    def _entry_dict(self, e) -> dict:
        fav = e.msg_id in set(self.favorites)
        return {
            "msg_id": e.msg_id,
            "name": e.name,
            "size": int(e.size or 0),
            "size_human": T.human_size(e.size),
            "date": e.date.isoformat(timespec="seconds") if e.date else None,
            "date_human": date_human(e.date),
            "dir": e.dir or "",
            "mime": e.mime or "",
            "type": type_label(e.name, e.mime),
            "topic": e.topic,
            "topic_id": int(e.topic_id or 1),
            "split_total": int(e.split_total or 0),
            "parts": len(e.parts or []),
            "starred": bool(fav),
        }

    def list_view(self, section: str | None = None, topic=None, query: str | None = None,
                  sort: str | None = None, desc=None, view: str | None = None,
                  dir_filter: str | None = None) -> dict:
        """一次把「这个分区该画什么」全给前端：面包屑 / 话题树 / 目录 / 文件行。"""
        if section in SECTIONS:
            self.section = section
        if query is not None:
            self.query = str(query)
        if view in ("list", "grid"):
            self.view = view
        if dir_filter is not None:
            self.dir_filter = str(dir_filter)
        if sort in T.SORT_COLS:
            if sort == self.sort_col:
                self.sort_desc = (not self.sort_desc) if desc is None else bool(desc)
            else:
                self.sort_col = sort
                self.sort_desc = (sort == "date") if desc is None else bool(desc)
        elif desc is not None:
            self.sort_desc = bool(desc)
        if topic is not None:
            self.topic = None if str(topic) in ("", "None", "-1") else int(topic)

        scope = self._scope()
        if self.dir_filter:
            scope = [e for e in scope if (e.dir or "") == self.dir_filter]
        items = T.filter_entries(scope, self.query)
        items = T.sort_entries(items, self.sort_col, self.sort_desc)

        # 目录（caption 里的 dir=）：网盘式「子目录」
        dirs: dict[str, int] = {}
        for e in T.filter_entries(self._scope(), self.query):
            key = e.dir or ""
            dirs[key] = dirs.get(key, 0) + 1
        dir_list = [{"name": k or "（未分类）", "value": k, "count": v}
                    for k, v in sorted(dirs.items(), key=lambda kv: (kv[0] == "", kv[0]))]

        with self.lock:
            topics_cfg = T.bucket_topics()
            counts = {}
            for name, tid in topics_cfg.items():
                counts[tid] = len([e for e in self.entries if e.topic_id == int(tid)])
            topic_list = [{"id": int(tid), "name": name or T.topic_name(tid),
                           "count": counts[tid]}
                          for name, tid in sorted(topics_cfg.items(),
                                                  key=lambda kv: T.topic_sort_key(kv[1]))]
            section_counts = {
                "files": len(self.entries),
                "recent": min(len(self.entries), 200),
                "starred": len([e for e in self.entries if e.msg_id in set(self.favorites)]),
                "trash": len(self.trash),
            }
            total_bytes = sum(int(e.size or 0) for e in self.entries)

        # 面包屑：网盘式「全部文件 > 会话 > 话题 > 子目录」，点前面任一级都能回去
        crumbs = [{"label": "全部文件", "value": ""}]
        chat_label = self.chat_title or T.chat_title_short(self.chat)
        if self.section == "files":
            if chat_label:
                crumbs.append({"label": chat_label, "value": "chat"})
            if self.topic is not None:
                crumbs.append({"label": T.topic_name(self.topic), "value": "topic:%d" % self.topic})
            if self.dir_filter:
                crumbs.append({"label": self.dir_filter, "value": "dir"})
        else:
            crumbs.append({"label": SECTION_TITLE.get(self.section, "我的文件"), "value": "sec"})
        web_settings_save(view=self.view, sort_col=self.sort_col, sort_desc=self.sort_desc,
                          dir_filter=self.dir_filter, transfers_open=self.transfers_open)
        return {
            "ok": True,
            "section": self.section,
            "section_title": SECTION_TITLE.get(self.section, "我的文件"),
            "chat": self.chat_title or T.chat_title_short(self.chat),
            "view": self.view,
            "sort": {"col": self.sort_col, "desc": self.sort_desc},
            "query": self.query,
            "topic": self.topic,
            "dir_filter": self.dir_filter,
            "breadcrumb": crumbs,
            "topics": topic_list,
            "dirs": dir_list,
            "items": [self._entry_dict(e) for e in items],
            "matched": len(items),
            "scope_total": len(scope),
            "counts": section_counts,
            "total_files": len(self.entries),
            "total_human": T.human_size(total_bytes),
            "version": self.entries_version,
        }

    # ---- 轮询快照 --------------------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            jobs = [j.as_dict() for j in self.jobs[-30:]]
            active = next((j.as_dict() for j in self.jobs if j.state in
                           ("下载中", "上传中", "合并中")), None)
            return {
                "status": self.status,
                "busy": self.busy,
                "progress": round(self.progress, 1),
                "version": self.entries_version,
                "login": self.login_state(),
                "jobs": jobs,
                "active": active,
                "queued": len(self.pending),
                "transfers_open": self.transfers_open,
                "section": self.section,
                "dest": str(self.dest),
                "note": self.login_err,
                "chat": self.chat_title or T.chat_title_short(self.chat),
            }

    def hello(self) -> dict:
        return {"title": APP_TITLE, "chat": T.chat_title_short(self.chat),
                "state": str(T.STATE), "dest": str(self.dest),
                "sections": [{"id": s, "title": SECTION_TITLE[s]} for s in SECTIONS],
                "login": self.login_state(), "version": 0}

    # ---- 传输队列 --------------------------------------------------------
    def _new_job(self, **kw) -> WebJob:
        with self.lock:
            self.job_seq += 1
            job = WebJob(jid=self.job_seq, **kw)
            self.jobs.append(job)
            if len(self.jobs) > 200:
                self.jobs = [j for j in self.jobs if not j.finished][-100:]
            return job

    def enqueue_download(self, msg_id) -> dict:
        try:
            mid = int(msg_id)
        except Exception:  # noqa: BLE001
            return {"ok": False, "why": "msg_id 不对"}
        entry = next((e for e in self.entries if e.msg_id == mid), None)
        if entry is None:
            return {"ok": False, "why": "列表里没有这一行（先刷新）"}
        job = self._new_job(kind="download", name=entry.name, entry=entry,
                           dest=Path(self.dest), total=int(entry.size or 0))
        self.pending.append(job)
        self._kick()
        self._push_status("已加入下载队列：%s（待传 %d）" % (entry.name, len(self.pending)))
        return {"ok": True, "id": job.jid, "name": entry.name}

    def enqueue_upload(self, files: list, dir_: str = "", topic=None) -> dict:
        """files = 本地绝对路径列表（拖拽 / 文件对话框都走这里）。"""
        paths: list[Path] = []
        for raw in files or []:
            try:
                p = Path(str(raw))
            except Exception:  # noqa: BLE001
                continue
            if p.is_file():
                paths.append(p)
        if not paths:
            return {"ok": False, "why": "没有可上传的文件（拖进来的是文件夹就会这样）"}
        tid = self.topic if topic is None else (None if topic in ("", None) else int(topic))
        items = [(p, dir_, tid) for p in paths]
        total = sum(p.stat().st_size for p in paths)
        job = self._new_job(kind="upload", name=paths[0].name if len(paths) == 1
                           else "%s 等 %d 个文件" % (paths[0].name, len(paths)),
                           files=items, total=total)
        self.pending.append(job)
        self._kick()
        self._push_status("已加入上传队列：%d 个文件 / %s" % (len(paths), T.human_size(total)))
        return {"ok": True, "id": job.jid, "count": len(paths)}

    def _kick(self) -> None:
        with self.lock:
            if self.runner is not None and self.runner.is_alive():
                return
            self.runner = threading.Thread(target=self._run_jobs, name="tg-jobs", daemon=True)
            self.runner.start()

    def _run_jobs(self) -> None:
        while True:
            with self.lock:
                if self.closed or not self.pending:
                    return
                job = self.pending.popleft()
            try:
                if job.kind == "download":
                    self._run_download(job)
                else:
                    self._run_upload(job)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    job.state = "失败"
                    job.note = "%s: %s" % (type(e).__name__, e)
                self._push_status("%s失败：%s（%s）" % (job.kind == "download" and "下载" or "上传",
                                                     job.name, e))
            finally:
                self._set_progress(0.0)

    def _run_download(self, job: WebJob) -> None:
        entry = job.entry
        job.state = "下载中"
        job.started = time.monotonic()
        dest = Path(job.dest or self.dest)
        with contextlib.suppress(Exception):
            dest.mkdir(parents=True, exist_ok=True)
        self._push_status("开始下载 %s → %s" % (job.name, dest))

        def cb(done, total, _elapsed=None):
            job.done = int(done or 0)
            if total:
                job.total = int(total)
            pct = (job.done / job.total * 100.0) if job.total else 0.0
            self._set_progress(pct)
            if entry.parts:
                job.state = "合并中" if job.done >= (job.total or 1) else "下载中"

        async def go():
            client, entity = await self._ensure()
            workers = int(getattr(self.args, "workers", 0) or 0) or 4
            return await T.download_entry(client, entity, entry, dest,
                                          workers=workers, progress=cb, cancel=job.cancel)

        try:
            final, got, _sha = self.submit(go()).result()
        except T.DownloadCancelled:
            job.state = "已暂停" if job.cancel.is_set() else "已取消"
            job.note = "已中断（重试会从头下；.part 已清理）"
            self._push_status("已中断 %s" % job.name)
            return
        except Exception as e:  # noqa: BLE001
            if job.cancel.is_set():
                job.state = "已暂停"
                job.note = "已中断"
                return
            job.state = "失败"
            job.note = "%s: %s" % (type(e).__name__, e)
            self._push_status("下载失败 %s：%s" % (job.name, e))
            return
        job.state = "完成"
        job.done = int(final.stat().st_size) if Path(final).exists() else int(got or 0)
        job.total = job.done or job.total
        job.note = str(final)
        self._push_status("已下载 %s  %s → %s" % (Path(final).name,
                                                 T.human_size(job.done), final))

    def _run_upload(self, job: WebJob) -> None:
        items = list(job.files)
        job.state = "上传中"
        job.started = time.monotonic()
        self._push_status("开始上传 %d 个文件…" % len(items))

        async def go():
            client, entity = await self._ensure()
            wk = int(getattr(self.args, "workers", 0) or 0)
            if wk <= 0:
                wk = T.auto_workers(await T.measure_rtt(client, 5))
            sent = 0
            base = 0
            for path, dir_, topic_id in items:
                if job.cancel.is_set():
                    raise T.DownloadCancelled("已取消")
                size = path.stat().st_size
                t0 = time.monotonic()

                def cb(s, total, _size=size, _t0=t0, _base=base, _name=path.name):
                    job.done = int(_base + (s or 0))
                    job.total = int(_base + (_total_of(size)))
                    pct = (job.done / job.total * 100.0) if job.total else 0.0
                    self._set_progress(pct)
                    self._push_status("上传 %s  %.1f%%  %s / %s" % (
                        _name, pct, T.human_size(job.done), T.human_size(job.total)))

                await T.upload_file_auto(client, entity, path, dir_=dir_, extra="",
                                         workers=wk, part_size=T.PART_SIZE, progress=cb,
                                         topic_id=topic_id,
                                         resume=not getattr(self.args, "no_resume", False))
                base += size
                sent += 1
                job.done = base
            return sent

        def _total_of(x):
            return int(x)

        try:
            n = self.submit(go()).result()
        except T.DownloadCancelled:
            job.state = "已取消"
            job.note = "已取消（剩下的文件不再上传）"
            self._push_status("已取消上传 %s" % job.name)
            return
        except Exception as e:  # noqa: BLE001
            job.state = "失败"
            job.note = "%s: %s" % (type(e).__name__, e)
            self._push_status("上传失败 %s：%s" % (job.name, e))
            return
        job.state = "完成"
        job.total = job.done = max(job.done, job.total)
        self._push_status("上传完成 %d 个文件" % n)
        self.refresh_async()

    def cancel_job(self, job_id=None) -> dict:
        with self.lock:
            target = None
            if job_id is None:
                target = next((j for j in self.jobs if j.state in ("下载中", "上传中", "合并中")), None)
            else:
                target = next((j for j in self.jobs if j.jid == int(job_id)), None)
            if target is None:
                n = len(self.pending)
                for j in self.pending:
                    j.state = "已取消"
                self.pending.clear()
                return {"ok": True, "cleared": n}
            target.cancel.set()
            if target.state in ("排队",):
                target.state = "已取消"
            else:
                target.note = "取消中…"
            return {"ok": True, "id": target.jid}

    def retry_job(self, job_id) -> dict:
        with self.lock:
            old = next((j for j in self.jobs if j.jid == int(job_id)), None)
            if old is None:
                return {"ok": False, "why": "没有这个任务"}
            if old.kind == "download" and old.entry is not None:
                old.cancel.clear()
                old.state = "排队"
                old.done = 0
                self.pending.append(old)
                self._kick()
                return {"ok": True, "id": old.jid}
            if old.kind == "upload" and old.files:
                old.cancel.clear()
                old.state = "排队"
                old.done = 0
                self.pending.append(old)
                self._kick()
                return {"ok": True, "id": old.jid}
        return {"ok": False, "why": "这个任务没法重试"}

    def clear_finished(self) -> dict:
        with self.lock:
            before = len(self.jobs)
            self.jobs = [j for j in self.jobs if not j.finished]
            return {"ok": True, "removed": before - len(self.jobs)}

    # ---- 文件操作 --------------------------------------------------------
    def star(self, msg_id, on=None) -> dict:
        mid = int(msg_id)
        with self.lock:
            has = mid in self.favorites
            want = (not has) if on is None else bool(on)
            if want and not has:
                self.favorites.append(mid)
            if not want and has:
                self.favorites = [x for x in self.favorites if x != mid]
            _write_json(FAV_FILE, self.favorites)
            return {"ok": True, "starred": want, "count": len(self.favorites)}

    def delete_msg(self, msg_id) -> dict:
        """真删（Telegram 里没有客户端回收站）：删前先记本地清单，删后刷新。"""
        mid = int(msg_id)
        entry = next((e for e in self.entries if e.msg_id == mid), None)
        if entry is None:
            return {"ok": False, "why": "列表里没有这一行"}

        async def go():
            client, entity = await self._ensure()
            ids = [mid] + [int(getattr(p, "msg_id", 0) or 0) for p in (entry.parts or [])]
            ids = [i for i in ids if i]
            await client.delete_messages(entity, ids)
            return len(ids)

        try:
            n = self.submit(go()).result()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        with self.lock:
            self.trash.insert(0, {"msg_id": mid, "name": entry.name,
                                  "size": int(entry.size or 0),
                                  "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                  "parts": n})
            self.trash = self.trash[:500]
            _write_json(TRASH_FILE, self.trash)
            self.entries = [e for e in self.entries if e.msg_id != mid]
            self.groups = T.group_by_topic(self.entries)
            self.entries_version += 1
        self._push_status("已删除 %s（含 %d 条消息；Telegram 侧不可恢复）" % (entry.name, n))
        return {"ok": True, "deleted": entry.name, "messages": n}

    def set_dir(self, msg_id, dir_: str) -> dict:
        """「重命名 / 移动」：Telegram 不让改文件名，但 caption 里的 dir= 是本程序自己的目录。"""
        mid = int(msg_id)
        entry = next((e for e in self.entries if e.msg_id == mid), None)
        if entry is None:
            return {"ok": False, "why": "列表里没有这一行"}
        new_dir = T.norm_dir(dir_)

        async def go():
            client, entity = await self._ensure()
            msg = await client.get_messages(entity, ids=mid)
            if msg is None:
                raise RuntimeError("取不到消息 %d" % mid)
            await client.edit_message(entity, mid, T.build_caption(new_dir, entry.caption))
            return new_dir

        try:
            got = self.submit(go()).result()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        with self.lock:
            for e in self.entries:
                if e.msg_id == mid:
                    e.dir = got
            self.entries_version += 1
        self._push_status("已把 %s 移到目录「%s」" % (entry.name, got or "（未分类）"))
        return {"ok": True, "dir": got}

    def detail(self, msg_id) -> dict:
        mid = int(msg_id)
        entry = next((e for e in self.entries if e.msg_id == mid), None)
        if entry is None:
            return {"ok": False, "why": "列表里没有这一行"}
        link = ""
        with contextlib.suppress(Exception):
            if self.entity is not None:
                link = T.tg_link(self.entity, mid)
        return {"ok": True, "item": self._entry_dict(entry), "link": link,
                "dest": str(self.dest),
                "caption": entry.caption or "",
                "sha256": entry.split_sha256 or ""}

    def copy_link(self, msg_id) -> dict:
        info = self.detail(msg_id)
        if not info.get("ok"):
            return info
        link = info.get("link") or ""
        if not link:
            return {"ok": False, "why": "这个会话拿不到消息链接（私聊/收藏夹没有 t.me 链接）"}
        ok = copy_text(link)
        self._push_status(("已复制链接 " if ok else "复制失败，链接是 ") + link)
        return {"ok": True, "link": link, "copied": ok}

    def new_folder(self, name: str) -> dict:
        """新建「文件夹」= 新建话题（只有 forum 群能建）；建不了就如实说。"""
        name = str(name or "").strip()
        if not name:
            return {"ok": False, "why": "名字不能为空"}

        async def go():
            client, entity = await self._ensure()
            forum = bool(getattr(entity, "forum", False))
            if not forum:
                raise RuntimeError("这个会话不是「论坛群」，Telegram 里没有文件夹概念；"
                                   "先把它建成论坛群，或用文件详情里的「移动到目录」")
            from telethon.tl.functions.channels import CreateForumTopicRequest
            res = await client(CreateForumTopicRequest(channel=entity, title=name))
            return int(getattr(getattr(res, "updates", None), "id", 0) or 0)

        try:
            tid = self.submit(go()).result()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": str(e) if isinstance(e, RuntimeError)
                    else "%s: %s" % (type(e).__name__, e)}
        self._push_status("已新建话题「%s」%s" % (name, "（id=%s）" % tid if tid else ""))
        self.refresh_async()
        return {"ok": True, "topic": tid}

    # ---- 本机对话框 / 系统操作 -------------------------------------------
    def pick_upload_files(self) -> dict:
        import webview
        try:
            picked = self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        if not picked:
            return {"ok": False, "cancelled": True}
        return self.enqueue_upload(list(picked))

    def pick_upload_dir(self) -> dict:
        import webview
        try:
            picked = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        if not picked:
            return {"ok": False, "cancelled": True}
        base = Path(picked[0] if isinstance(picked, (list, tuple)) else picked)
        items = []
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.parent.relative_to(base).as_posix()
                sub = "/".join(x for x in (base.name, "" if rel == "." else rel) if x)
                items.append(str(p))
        if not items:
            return {"ok": False, "why": "文件夹是空的"}
        # 目录结构写进 caption 的 dir=，前端显示为「子目录」
        res = self.enqueue_upload(items, dir_=base.name)
        res["dir"] = base.name
        return res

    def pick_dest(self) -> dict:
        import webview
        try:
            picked = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        if not picked:
            return {"ok": False, "cancelled": True}
        return self.set_dest(picked[0] if isinstance(picked, (list, tuple)) else picked)

    def set_dest(self, path) -> dict:
        p = Path(os.path.expandvars(str(path))).expanduser()
        with contextlib.suppress(Exception):
            p.mkdir(parents=True, exist_ok=True)
        self.dest = p
        self.ui_cfg = T.ui_settings_save(dest=str(p))
        self._push_status("下载目录：%s" % p)
        return {"ok": True, "dest": str(p)}

    def open_dest(self) -> dict:
        p = Path(self.dest)
        with contextlib.suppress(Exception):
            p.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(p))       # noqa: S606 - 打开自己的下载目录
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": str(e)}

    def set_view(self, view: str) -> dict:
        if view in ("list", "grid"):
            self.view = view
            web_settings_save(view=view)
        return {"ok": True, "view": self.view}

    def toggle_transfers(self, on=None) -> dict:
        self.transfers_open = (not self.transfers_open) if on is None else bool(on)
        web_settings_save(transfers_open=self.transfers_open)
        return {"ok": True, "open": self.transfers_open}

    # ---- 登录动作 --------------------------------------------------------
    def login_start_qr(self) -> dict:
        if self.login_busy:
            return {"ok": False, "why": "登录进行中"}
        self.login_busy = True
        self._login_canceled = False
        self.login_note = ""
        self.login_qr = {"state": "starting", "url": "", "note": "正在申请登录令牌…"}
        threading.Thread(target=self._qr_worker, name="tg-qr", daemon=True).start()
        return {"ok": True}

    def _qr_worker(self) -> None:
        io = WebLoginIo(self)
        self._login_io = io

        def on_url(url: str) -> None:
            try:
                matrix = T.qr_matrix(url)
            except Exception:  # noqa: BLE001
                matrix = None
            self.login_qr = {"state": "waiting", "url": url, "matrix": matrix,
                             "note": "用手机 Telegram「设置 → 设备 → 扫描二维码」扫它"}

        try:
            res = asyncio.run(T.do_qr_login(io, self.args, session=T.SESSION, on_url=on_url))
        except T.LoginCancelled as e:
            self.login_qr = {"state": "canceled", "note": str(e)}
            self.login_busy = False
            return
        except Exception as e:  # noqa: BLE001
            self.login_qr = {"state": "failed",
                             "note": "%s: %s" % (type(e).__name__, e)}
            self.login_busy = False
            self._push_status("登录失败：%s" % e)
            return
        self.login_qr = {"state": "done", "note": "已登录：%s" % T.me_line(res)}
        self._apply_login(res)
        self.ui_cfg = T.ui_settings_save(last_me=res)
        self.login_busy = False
        self.client = None                  # do_qr_login 自己连过又断了，这里重新连
        self.entity = None
        self._push_status("已登录：%s" % T.me_line(res))
        self.refresh_async()

    def login_start_code(self, phone: str) -> dict:
        if self.login_busy:
            return {"ok": False, "why": "登录进行中"}
        phone = str(phone or "").strip()
        self.login_busy = True
        self._login_canceled = False
        self.login_note = "正在发送验证码…"
        threading.Thread(target=self._code_worker, args=(phone,), name="tg-code",
                         daemon=True).start()
        return {"ok": True}

    def _code_worker(self, phone: str) -> None:
        io = WebLoginIo(self)
        self._login_io = io
        try:
            res = asyncio.run(T.do_login(io, self.args, session=T.SESSION, phone=phone))
        except T.LoginCancelled as e:
            self.login_note = str(e)
            self.login_busy = False
            return
        except Exception as e:  # noqa: BLE001
            self.login_note = "%s: %s" % (type(e).__name__, e)
            self.login_busy = False
            self._push_status("登录失败：%s" % e)
            return
        self._apply_login(res)
        self.ui_cfg = T.ui_settings_save(last_me=res)
        self.login_busy = False
        self.login_note = "已登录：%s" % T.me_line(res)
        self.client = None
        self.entity = None
        self._push_status("已登录：%s" % T.me_line(res))
        self.refresh_async()

    def login_supply(self, value: str) -> dict:
        io = self._login_io
        if io is None:
            return {"ok": False, "why": "现在没有在等输入"}
        io.supply(str(value or ""))
        return {"ok": True}

    def login_cancel(self) -> dict:
        self._login_canceled = True
        io = self._login_io
        if io is not None:
            io.supply("")
        self.login_busy = False
        self.login_qr = {"state": "canceled", "note": "已取消登录"}
        return {"ok": True}

    def logout(self) -> dict:
        if self.client is not None:
            async def drop():
                with contextlib.suppress(Exception):
                    await self.client.disconnect()
            with contextlib.suppress(Exception):
                self.submit(drop()).result(timeout=5)
            self.client = None
            self.entity = None
        src = T.SESSION.with_suffix(".session")
        moved = None
        try:
            if src.exists():
                moved = src.with_name(
                    src.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
                src.replace(moved)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "why": "退出登录失败：%s" % e}
        self.ui_cfg = T.ui_settings_save(last_me=None)
        with self.lock:
            self.me = None
            self.entries = []
            self.groups = {}
            self.topic = None
            self.entries_version += 1
        self._push_status(T.logged_out_status_text(moved.name if moved else ""))
        return {"ok": True, "backup": moved.name if moved else ""}

    def shutdown(self) -> None:
        self.closed = True
        with contextlib.suppress(Exception):
            self.loop.call_soon_threadsafe(self.loop.stop)

    # ---- 验收探针 --------------------------------------------------------
    def probe(self) -> dict:
        """给自检用：不依赖界面，只报后端状态（测试与冒烟都读它）。"""
        dnd = -1
        try:                                    # 拖拽是否真的挂上了（>0 = WebView2 会上报文件路径）
            from webview.dom import _dnd_state
            dnd = int(_dnd_state.get("num_listeners", 0))
        except Exception:  # noqa: BLE001
            pass
        return {
            "section": self.section, "view": self.view,
            "sort": [self.sort_col, self.sort_desc],
            "entries": len(self.entries), "version": self.entries_version,
            "jobs": len(self.jobs), "pending": len(self.pending),
            "favorites": len(self.favorites), "trash": len(self.trash),
            "login": bool(self.me), "dest": str(self.dest),
            "dnd_listeners": dnd,
            "sections": list(SECTIONS),
        }


# --------------------------------------------------------------------------
# 页面资源
# --------------------------------------------------------------------------
def asset_dir() -> Path:
    """打包后：exe 同级 `_internal/assets`（spec 里 datas 打到这）；源码跑：项目 assets/。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        for cand in (base / "assets", Path(sys.executable).parent / "assets",
                     base / "_internal" / "assets"):
            if (cand / "index.html").is_file():
                return cand
    return Path(__file__).resolve().parent / "assets"


def render_html() -> str:
    """把 app.css / app.js 内联进 index.html（NavigateToString 没有 base URL）。"""
    d = asset_dir()
    html = (d / "index.html").read_text(encoding="utf-8")
    css = (d / "app.css").read_text(encoding="utf-8") if (d / "app.css").is_file() else ""
    js = (d / "app.js").read_text(encoding="utf-8") if (d / "app.js").is_file() else ""
    return html.replace("/*__APP_CSS__*/", css).replace("//__APP_JS__", js)


def window_size(want=(1280, 820), minimum=(980, 620)) -> tuple[int, int, int, int]:
    """按**工作区**（屏幕高 - 任务栏）算尺寸：不许超出屏幕、不许被任务栏遮住。

    判据（全局 AGENTS §11）：窗口底边 ≤ 工作区底边；装不下就缩，缩到底就靠滚动条。
    """
    try:
        u = ctypes.windll.user32
        rect = ctypes.create_string_buffer(16)
        # SPI_GETWORKAREA = 48
        ok = u.SystemParametersInfoW(48, 0, rect, 0)
        left, top, right, bottom = (ctypes.c_long * 4).from_buffer(rect)
        ww, wh = int(right - left), int(bottom - top)
        if not ok or ww <= 0 or wh <= 0:
            ww, wh = int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
    except Exception:  # noqa: BLE001
        ww, wh = 0, 0
    if not ww or not wh:
        return want[0], want[1], minimum[0], minimum[1]
    w = max(minimum[0], min(want[0], ww - 60))
    h = max(minimum[1], min(want[1], wh - 60))
    return w, h, min(minimum[0], w), min(minimum[1], h)


def _maximize(win) -> None:
    """把窗口最大化到**工作区**（屏幕减任务栏）。

    pywebview 的 `win.maximize()` 在窗口还没 show 时会被忽略，实测连开三次窗口位置
    逐次 +64（Windows 级联），最后一张截图窗口底边 1127 > 屏幕高 1080 —— 压在任务栏上。
    所以这里直接拿 WinForms 的原生句柄调 `ShowWindow(SW_MAXIMIZE)`，系统保证不越界。
    """
    try:
        handle = win.native.Handle.ToInt64()
        ctypes.windll.user32.ShowWindow(ctypes.c_void_p(handle), 3)      # SW_MAXIMIZE
        return
    except Exception:  # noqa: BLE001
        pass
    with contextlib.suppress(Exception):
        win.maximize()


def run(args=None, *, autoclose: float = 0.0, web_selftest: str = "") -> int:
    """开窗口。`args` 是 tgshelf 的 argparse 命名空间。"""
    try:
        import webview
    except Exception as e:  # noqa: BLE001
        T.log("没装上 pywebview，窗口起不来：%s" % e)
        return 3
    try:
        html = render_html()
    except OSError as e:
        T.log("读界面文件失败：%s" % e)
        return 2
    chat = getattr(args, "chat", "me") or "me"
    api = WebApi(chat=chat, args=args)
    w, h, min_w, min_h = window_size()
    T.log("屏幕工作区 %dx%d → 窗口 %dx%d（min %dx%d）" % (w, h, w, h, min_w, min_h))
    win = webview.create_window(APP_TITLE + " — Telegram 网盘", html=html, js_api=api,
                                width=w, height=h, min_size=(min_w, min_h),
                                background_color="#f5f6f8")
    api._window = win

    from webview.dom import DOMEventHandler

    def on_drop(event) -> None:
        files = []
        for f in (event.get("dataTransfer", {}) or {}).get("files", []) or []:
            path = f.get("pywebviewFullPath") or f.get("name")
            if path:
                files.append(path)
        if not files:
            api._push_status("拖进来的不是文件（文件夹请用「上传文件夹」）")
            return
        res = api.enqueue_upload(files, dir_=api.dir_filter)
        api._push_status(("已加入上传队列 %d 个文件" % res.get("count", 0))
                         if res.get("ok") else "拖拽上传失败：%s" % res.get("why"))

    def on_drag(event) -> None:
        pass

    def after_start():
        try:
            win.dom.body.events.drop += DOMEventHandler(on_drop, True, True)
            win.dom.body.events.dragover += DOMEventHandler(on_drag, True, True)
        except Exception as e:  # noqa: BLE001
            T.log("注册拖拽失败（按钮上传仍可用）：%s" % e)
        _maximize(win)

    def after_loaded():
        T.write_log("web-demo.txt", "loaded 事件触发（demo_job=%r）"
                    % bool(getattr(args, "demo_job", False)))
        _maximize(win)                       # 页面就绪再来一次：show 之前调有时被忽略
        api.bootstrap()
        if getattr(args, "demo_job", False):
            threading.Thread(target=_demo_job_worker, args=(api,), daemon=True).start()
        if autoclose:
            def closer():
                time.sleep(float(autoclose))
                T.log("autoclose 到点，关闭窗口")
                with contextlib.suppress(Exception):
                    win.destroy()
            threading.Thread(target=closer, daemon=True).start()
        if web_selftest:
            threading.Thread(target=_selftest_worker, args=(win, api, web_selftest),
                             daemon=True).start()

    win.events.loaded += after_loaded

    def on_closed():
        api.shutdown()

    win.events.closed += on_closed
    webview.start(after_start, debug=bool(getattr(args, "debug", False)))
    return 0


def _demo_job_worker(api: WebApi) -> None:
    """验收辅助（`gui --demo-job`）：等列表读出来，挑一个约 300 MB 的文件加进下载队列
    —— 够大能看见进度条在动，又不至于为了截图烧掉几个 G。只入队一个文件。"""
    try:
        for _ in range(60):
            time.sleep(0.5)
            with api.lock:
                entries = list(api.entries)
            if entries:
                break
        if not entries:
            T.write_log("web-demo.txt", "demo-job: 没有可下载的文件（列表为空）")
            return
        target = min(entries, key=lambda e: abs(int(e.size or 0) - 800 * 1024 * 1024))
        res = api.enqueue_download(target.msg_id)
        T.write_log("web-demo.txt", "demo-job: %s" % json.dumps(res, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        T.write_log("web-demo.txt", "demo-job 失败：%s: %s" % (type(e).__name__, e))


def _selftest_worker(win, api: WebApi, out_name: str) -> None:
    """窗口起来以后跑一遍界面自检：DOM 事实 + 后端状态写 logs/<out_name>，然后关窗。"""
    lines: list[str] = []
    try:
        time.sleep(float(os.environ.get("TGSHELF_WEB_WAIT") or "1.5"))   # 等首屏 + bootstrap
        script = """
        (function(){
          const q = s => document.querySelector(s);
          const qa = s => Array.from(document.querySelectorAll(s));
          return JSON.stringify({
            nav: qa('.nav-item').map(e=>e.dataset.section),
            rows: qa('#files-body tr[data-id]').length,
            gridCards: qa('#grid-view .card').length,
            crumbs: qa('#crumbs span[data-crumb]').map(e=>e.textContent.trim()),
            hasUpload: !!q('#btn-upload'),
            hasNewFolder: !!q('#btn-newfolder'),
            hasSearch: !!q('#search'),
            view: q('#files-table') && getComputedStyle(q('#files-table')).display !== 'none' ? 'list':'grid',
            header: (q('#who-name')||{}).textContent || '',
            status: (q('#status-text')||{}).textContent || '',
            bodyOverflowY: getComputedStyle(document.body).overflowY,
            heightOK: document.documentElement.scrollHeight <= window.innerHeight + 2
          });
        })()
        """
        raw = win.evaluate_js(script)
        lines.append("DOM: %s" % raw)
        st = api.probe()
        lines.append("API: %s" % json.dumps(st, ensure_ascii=False))
        snap = api.snapshot()
        lines.append("SNAPSHOT: status=%r busy=%r rows_version=%r jobs=%d login=%r"
                     % (snap["status"], snap["busy"], snap["version"],
                        len(snap["jobs"]), snap["login"]["ok"]))
        lines.append("RESULT: OK")
    except Exception as e:  # noqa: BLE001
        lines.append("RESULT: FAIL %s: %s" % (type(e).__name__, e))
    for line in lines:
        T.write_log(out_name, line)
    with contextlib.suppress(Exception):
        win.destroy()

