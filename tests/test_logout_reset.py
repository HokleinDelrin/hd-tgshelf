# -*- coding: utf-8 -*-
"""退出登录清空 / 「使用 Telegram 登录（手机确认）」的离线测试。

    python -m pytest tests -q

全是纯函数，不建 Tk、不连网、不碰真 session。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402

CLEAN = {
    "tree_files_rows": 0,
    "tree_dirs_rows": 1,
    "tree_dirs_text": [T.GuiApp.LOGGED_OUT_DIRS_TEXT],
    "lbl_match": "",
    "lbl_count": "",
    "lbl_chat": "",
    "lbl_me": "",
    "search": "",
    "queue": "队列 0",
    "status": "未登录 —— 已退出登录；session 已备份为 tg.session.bak-20260101-000000",
    "btn_login_manager": "pack",
}


# ---------------------------------------------------------------- 深链
@pytest.mark.parametrize("raw,want", [
    ("tg://login?token=abc123", "abc123"),
    ("tg://login?token=AbC-dE_f&x=1", "AbC-dE_f"),
    ("https://example.com/?token=zzz", "zzz"),
    ("tg://login", ""),
    ("", ""),
    (None, ""),
])
def test_deep_link_token(raw, want):
    assert T.deep_link_token(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("tg://login?token=abc123", "tg://login?token=abc123"),
    ("https://example.com/?token=zzz", "tg://login?token=zzz"),
    ("tg://login", "tg://login"),
    ("", ""),
])
def test_tg_login_deeplink_always_tg_scheme(raw, want):
    assert T.tg_login_deeplink(raw) == want


def test_login_group_texts_state_the_reason():
    """原理必须写在文案里：没有 OAuth/Login Widget，只有手机确认；验证码可能不发短信。"""
    assert "使用 Telegram 登录（手机确认）" == T.TG_LOGIN_GROUP_TEXT
    assert "OAuth" in T.TG_LOGIN_GROUP_WHY
    assert "MTProto" in T.TG_LOGIN_GROUP_WHY
    assert "next_type=None" in T.TG_CODE_NOTE_TEXT
    assert "不读取它的数据" in T.TG_DESKTOP_NOTE_TEXT


def test_desktop_probe_only_looks_at_tdata(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert T.tg_desktop_detected() is False
    (tmp_path / "Telegram Desktop" / "tdata").mkdir(parents=True)
    assert T.tg_desktop_detected() is True
    assert T.tg_desktop_tdata_dir().name == "tdata"


def test_desktop_probe_without_appdata(monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    assert T.tg_desktop_tdata_dir() is None
    assert T.tg_desktop_detected() is False


# ---------------------------------------------------------------- 退出登录
def test_logged_out_status_keeps_backup_name():
    text = T.logged_out_status_text("tg.session.bak-20261123-192025")
    assert text.startswith("未登录")
    assert "已备份为 tg.session.bak-20261123-192025" in text
    assert "无 —— 本来就没有 session" in T.logged_out_status_text("")


def test_clean_snapshot_has_no_problem():
    assert T.logged_out_problems(CLEAN) == []


@pytest.mark.parametrize("key,value,hint", [
    ("tree_files_rows", 141, "文件列表"),
    ("tree_dirs_rows", 9, "话题"),
    ("lbl_match", "命中 141 / 共 141", "命中"),
    ("lbl_count", "141 个文件 / 86.68 GB", "个文件"),
    ("lbl_chat", "tgshelf (group 1234567890)", "会话名"),
    ("search", "zip", "搜索框"),
    ("status", "已退出登录", "未登录"),
    ("btn_login_manager", "", "登录"),
])
def test_leftover_is_reported(key, value, hint):
    bad = T.logged_out_problems(dict(CLEAN, **{key: value}))
    assert bad, "应当报出残留"
    assert any(hint in b for b in bad), bad


def test_leftover_topic_text_is_reported():
    snap = dict(CLEAN, tree_dirs_text=["照片 (141)", T.GuiApp.LOGGED_OUT_DIRS_TEXT])
    bad = T.logged_out_problems(snap)
    assert any("左侧仍有 2 个话题" in b for b in bad), bad


def test_status_without_backup_name_is_reported():
    bad = T.logged_out_problems(dict(CLEAN, status="未登录"))
    assert any("备份" in b for b in bad), bad
