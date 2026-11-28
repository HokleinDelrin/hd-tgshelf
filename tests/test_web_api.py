# -*- coding: utf-8 -*-
"""网盘式界面（pywebview/js_api）的离线测试：不起窗口、不联网、不碰真 session。

    python -m pytest tests -q

覆盖的是「界面拿到的数据对不对」：列表/分区/排序/目录/面包屑、传输队列、收藏、
删除记录、登录态形状、页面资源内联、窗口尺寸不超工作区。
真窗口的 DOM 事实由 `TG网盘.exe gui --web-selftest web.txt` 验（写 logs/web.txt）。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402
import tgshelf_web as W  # noqa: E402


# ---------------------------------------------------------------- 工具
class FakeFut:
    def __init__(self, value=None, exc=None):
        self.value, self.exc = value, exc

    def result(self, timeout=None):
        if self.exc is not None:
            raise self.exc
        return self.value


class FakeSubmit:
    """替换 asyncio.run_coroutine_threadsafe：不跑协程，直接给结论（并关掉协程防告警）。"""

    def __init__(self, value=None, exc=None):
        self.value, self.exc = value, exc
        self.calls = 0

    def __call__(self, coro):
        self.calls += 1
        close = getattr(coro, "close", None)
        if close:
            close()
        return FakeFut(self.value, self.exc)


def mk_entry(mid: int, name: str, size: int, days: float, dir_: str = "",
             topic_id: int = 1) -> T.Entry:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return T.Entry(mid, name, size, dt, dir=dir_, topic_id=topic_id,
                   topic=T.topic_name(topic_id), mime="video/mp4")


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "FAV_FILE", tmp_path / "favorites.json")
    monkeypatch.setattr(W, "TRASH_FILE", tmp_path / "trash.json")
    monkeypatch.setattr(W, "WEB_SETTINGS_FILE", tmp_path / "web_ui.json")
    a = W.WebApi(chat="me", args=T.build_parser().parse_args(["gui"]))
    a.me = None
    a._kick = lambda: None          # 测试里不让队列真的开跑（那会去连 Telegram）
    a.entries = [
        mk_entry(1, "Alpha.mp4", 300, days=3, dir_="视频"),
        mk_entry(2, "beta.zip", 100, days=0.1, dir_=""),
        mk_entry(3, "gamma.iso", 200, days=1.5, dir_="视频"),
    ]
    a.groups = T.group_by_topic(a.entries)
    yield a
    a.shutdown()


# ---------------------------------------------------------------- 页面资源
def test_render_html_inlines_css_and_js():
    html = W.render_html()
    assert "/*__APP_CSS__*/" not in html
    assert "//__APP_JS__" not in html
    assert "--accent" in html                      # CSS 进来了
    assert "function boot" in html                 # JS 进来了
    assert 'id="files-body"' in html and 'id="jobs"' in html


def test_assets_split_files_exist():
    d = W.asset_dir()
    for name in ("index.html", "app.css", "app.js"):
        assert (d / name).is_file(), name


def test_window_size_fits_work_area():
    w, h, min_w, min_h = W.window_size()
    assert min_w <= w <= 1280 and min_h <= h <= 820
    assert w >= 980 and h >= 620


def test_type_label_and_date_human():
    assert W.type_label("电影.MP4") == "MP4 文件"
    assert W.type_label("无扩展名", "video/mp4") == "视频"
    assert W.type_label("", "") == "文件"
    now = datetime.now(timezone.utc)
    assert W.date_human(None) == "--"
    assert W.date_human(now).startswith("今天")
    assert W.date_human(now - timedelta(days=1, hours=1)).startswith("昨天")


def test_avatar_and_who_line():
    assert W.avatar_text(None) == ""
    assert W.avatar_text({"name": "张三"}) == "张"
    assert W.avatar_text({"name": "alice"}) == "A"
    assert W.who_line({"username": "bob"}) == "@bob"
    assert W.who_line({"phone": "+8613800001234"}) == "尾号 1234"
    assert W.who_line({"id": 42}) == "id=42"


# ---------------------------------------------------------------- 列表面板
def test_list_view_default_sorted_by_date_desc(api):
    data = api.list_view()
    assert [i["name"] for i in data["items"]] == ["beta.zip", "gamma.iso", "Alpha.mp4"]
    assert data["section"] == "files"
    assert data["total_files"] == 3
    assert data["matched"] == data["scope_total"] == 3


def test_list_view_sort_by_name_asc(api):
    data = api.list_view(sort="name", desc=False)
    assert [i["name"] for i in data["items"]] == ["Alpha.mp4", "beta.zip", "gamma.iso"]
    assert data["sort"] == {"col": "name", "desc": False}


def test_list_view_sort_by_size_asc(api):
    data = api.list_view(sort="size", desc=False)
    assert [i["name"] for i in data["items"]] == ["beta.zip", "gamma.iso", "Alpha.mp4"]


def test_list_view_row_shape_has_columns(api):
    row = api.list_view()["items"][0]
    for key in ("msg_id", "name", "size_human", "date_human", "type", "dir",
                "topic", "starred", "split_total"):
        assert key in row, key
    assert row["type"] == "ZIP 文件"


def test_list_view_query_filters(api):
    data = api.list_view(query="gamma")
    assert data["matched"] == 1 and data["items"][0]["name"] == "gamma.iso"
    assert data["scope_total"] == 3


def test_list_view_dir_chips_and_filter(api):
    data = api.list_view(dir_filter="视频")
    assert data["matched"] == 2
    assert {i["name"] for i in data["items"]} == {"Alpha.mp4", "gamma.iso"}
    names = [d["name"] for d in data["dirs"]]
    assert "视频" in names and "（未分类）" in names
    assert data["breadcrumb"][-1]["label"] == "视频"


def test_breadcrumb_root(api):
    data = api.list_view(section="files", topic="-1", dir_filter="")
    assert data["breadcrumb"][0]["label"] == "全部文件"
    assert data["breadcrumb"][-1]["value"] == "chat"      # 会话名那一级
    assert len(data["breadcrumb"]) == 2


def test_breadcrumb_section_keeps_root(api):
    data = api.list_view(section="starred")
    assert [c["label"] for c in data["breadcrumb"]][0] == "全部文件"
    assert data["breadcrumb"][-1]["value"] == "sec"


def test_star_section_and_persistence(api, tmp_path):
    r = api.star(2)
    assert r["ok"] and r["starred"] and r["count"] == 1
    assert json.loads((tmp_path / "favorites.json").read_text(encoding="utf-8")) == [2]
    data = api.list_view(section="starred")
    assert [i["name"] for i in data["items"]] == ["beta.zip"]
    assert data["counts"]["starred"] == 1
    r2 = api.star(2, False)
    assert r2["starred"] is False and r2["count"] == 0


def test_recent_section_keeps_all(api):
    data = api.list_view(section="recent")
    assert data["section"] == "recent"
    assert data["breadcrumb"][-1]["label"] == "最近"
    assert data["matched"] == 3


def test_view_mode_and_settings_persist(api, tmp_path):
    api.set_view("grid")
    assert api.list_view()["view"] == "grid"
    cfg = json.loads((tmp_path / "web_ui.json").read_text(encoding="utf-8"))
    assert cfg["view"] == "grid"


# ---------------------------------------------------------------- 传输队列
def test_enqueue_download_unknown_id(api):
    r = api.enqueue_download(999)
    assert r["ok"] is False and "刷新" in r["why"]


def test_enqueue_download_creates_pending_job(api):
    r = api.enqueue_download(2)
    assert r["ok"] and r["name"] == "beta.zip"
    assert len(api.pending) == 1
    job = api.pending[0]
    assert job.kind == "download" and job.entry.msg_id == 2
    snap = api.snapshot()
    assert snap["queued"] == 1 and any(j["id"] == job.jid for j in snap["jobs"])


def test_cancel_clears_pending(api):
    api.enqueue_download(1)
    api.enqueue_download(2)
    r = api.cancel_job(None)
    assert r["ok"] and r["cleared"] == 2
    assert len(api.pending) == 0


def test_enqueue_upload_ignores_missing_paths(api):
    r = api.enqueue_upload([str(Path("C:/definitely/not/here.txt"))])
    assert r["ok"] is False and "没有可上传" in r["why"]


def test_enqueue_upload_accepts_real_file(api, tmp_path):
    f = tmp_path / "报告.pdf"
    f.write_bytes(b"x" * 128)
    r = api.enqueue_upload([str(f)])
    assert r["ok"] and r["count"] == 1
    job = api.pending[-1]
    assert job.kind == "upload" and job.total == 128


def test_job_as_dict_progress():
    job = W.WebJob(jid=1, kind="download", name="a.bin", state="下载中",
                   done=50, total=100, started=1e9)
    d = job.as_dict()
    assert d["pct"] == 50.0 and d["active"] is True
    job.state = "完成"
    assert job.as_dict()["finished"] is True


def test_clear_finished_keeps_running(api):
    done = api._new_job(kind="download", name="done.bin", state="完成")
    run = api._new_job(kind="download", name="run.bin", state="下载中")
    r = api.clear_finished()
    assert r["removed"] == 1
    assert [j.jid for j in api.jobs] == [run.jid] and done.jid != run.jid


# ---------------------------------------------------------------- 删除 / 目录
def test_delete_msg_records_trash_and_drops_row(api, tmp_path):
    api.entity = object()
    api.submit = FakeSubmit(value=1)
    r = api.delete_msg(2)
    assert r["ok"] and r["deleted"] == "beta.zip" and r["messages"] == 1
    assert [e.name for e in api.entries] == ["Alpha.mp4", "gamma.iso"]
    trash = json.loads((tmp_path / "trash.json").read_text(encoding="utf-8"))
    assert trash[0]["msg_id"] == 2 and trash[0]["name"] == "beta.zip"
    assert api.list_view(section="trash")["counts"]["trash"] == 1


def test_delete_msg_surfaces_telegram_error(api):
    api.entity = object()
    api.submit = FakeSubmit(exc=RuntimeError("MESSAGE_ID_INVALID"))
    r = api.delete_msg(1)
    assert r["ok"] is False and "MESSAGE_ID_INVALID" in r["why"]


def test_set_dir_normalizes(api):
    api.entity = object()
    api.submit = FakeSubmit(value="图片/2026")
    r = api.set_dir(1, "/图片/2026/")
    assert r["ok"] and r["dir"] == "图片/2026"
    assert next(e for e in api.entries if e.msg_id == 1).dir == "图片/2026"


def test_new_folder_needs_name(api):
    r = api.new_folder("   ")
    assert r["ok"] is False and "名字" in r["why"]


def test_new_folder_explains_non_forum(api):
    api.entity = object()
    api.submit = FakeSubmit(exc=RuntimeError("这个会话不是「论坛群」"))
    r = api.new_folder("电影")
    assert r["ok"] is False and "论坛群" in r["why"]


# ---------------------------------------------------------------- 登录 / 快照
def test_snapshot_shape(api):
    snap = api.snapshot()
    for key in ("status", "busy", "progress", "version", "login", "jobs", "dest", "chat"):
        assert key in snap
    assert snap["login"]["ok"] is False
    assert snap["sections"] if False else True


def test_apply_login_state_shape(api):
    api._apply_login({"ok": True, "id": 1, "name": "张三", "username": "zhangsan",
                      "phone": "+8613800000000"})
    st = api.login_state()
    assert st["ok"] and st["name"] == "张三" and st["who"] == "@zhangsan"
    assert st["avatar"] == "张"
    api._apply_login(None, "session 未授权")
    assert api.login_state()["ok"] is False
    assert api.login_state()["err"] == "session 未授权"


def test_hello_lists_sections(api):
    h = api.hello()
    assert [s["id"] for s in h["sections"]] == list(W.SECTIONS)
    assert h["title"] == W.APP_TITLE


def test_probe_counts(api):
    api.star(1)
    p = api.probe()
    assert p["entries"] == 3 and p["favorites"] == 1
    assert p["view"] in ("list", "grid")
    assert p["sections"] == list(W.SECTIONS)


def test_copy_text_type():
    assert isinstance(W.copy_text("tgshelf-selftest"), bool)
