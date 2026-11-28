"""2026-11-24 登录链路的两件事（都来自用户原话）：

1) 「网盘的事情…我就是收不到」（验证码渠道 / 原始错误码 / 别等短信）
2) 「这个登录态，一天登录一次也太蠢了吧」（session 固定位置 + 单实例锁 + 错误码人话）
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import tgshelf as T


class FakeSent:
    """send_code_request 的返回值替身：只需要 type / next_type / timeout。"""

    def __init__(self, type_name, next_type=None, timeout=None):
        self.type = _inst(type_name)
        self.next_type = _inst(next_type)
        self.timeout = timeout


def _inst(x):
    """类对象 → 它的实例；None → None（code_channel_text 只看 type(...).__name__）。"""
    if x is None:
        return None
    if isinstance(x, type):
        return x()
    return type(x, (object,), {})()


class SentCodeTypeApp:
    pass


class SentCodeTypeSms:
    pass


class SentCodeTypeCall:
    pass


class SentCodeTypeFlashCall:
    pass


# ---- 1) 渠道文字：必须说清「短信不会来」 -----------------------------------
def test_channel_app_only_says_no_sms():
    text = T.code_channel_text(FakeSent(SentCodeTypeApp))
    assert "App 内消息" in text
    assert "别等短信" in text                    # next_type=None 的结论
    assert "next_type=None" in text              # 原文附上，方便对日志


def test_channel_sms_with_fallback_is_labelled():
    text = T.code_channel_text(FakeSent(SentCodeTypeSms, next_type=SentCodeTypeCall, timeout=60))
    assert "短信" in text
    assert "60 秒内有效" in text
    assert "兜底" in text and "SentCodeTypeCall" in text


def test_channel_unknown_type_does_not_lie():
    text = T.code_channel_text(FakeSent(None))
    assert "未知渠道" in text


def test_channel_flash_call_text():
    assert "闪信" in T.code_channel_text(FakeSent(SentCodeTypeFlashCall))


# ---- 2) 原始错误码 → 人话 ---------------------------------------------------
def test_explain_auth_unregistered():
    human = T.explain_auth_error(
        "AuthKeyUnregisteredError: The key is not registered in the system")
    assert "已被 Telegram 注销" in human
    assert "AuthKeyUnregisteredError" in human    # 原始码不许丢


def test_explain_auth_duplicated():
    assert "两处同时使用" in T.explain_auth_error("AuthKeyDuplicatedError: x")


def test_explain_unknown_keeps_raw():
    assert T.explain_auth_error("SomethingWeird: y") == "SomethingWeird: y"


def test_explain_empty():
    assert "没给出错误码" in T.explain_auth_error("")


# ---- 3) diagnose_login 把错误码挂到第二行 ----------------------------------
def test_diagnose_shows_raw_error(tmp_path):
    rep = T.diagnose_login(session=tmp_path / "tg", err="AuthKeyUnregisteredError: gone")
    assert rep["ok"] is False
    assert any("AuthKeyUnregisteredError" in ln for ln in rep["lines"])


# ---- 4) state 固定到 %LOCALAPPDATA%，与 exe 位置无关 -----------------------
def test_state_dir_follows_localappdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert T.state_dir() == tmp_path / "TgShelf" / "state"


def test_session_sits_under_state():
    assert T.SESSION.parent == T.STATE
    assert T.SESSION.name == "tg"


# ---- 5) 迁移：老 exe 目录的 session 搬一次 ---------------------------------
def test_migrate_state_moves_session(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    new = tmp_path / "new"
    legacy.mkdir()
    (legacy / "tg.session").write_bytes(b"old")
    (legacy / "ui_settings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(T, "LEGACY_STATE", legacy)
    monkeypatch.setattr(T, "STATE", new)
    notes = T.migrate_state()
    assert (new / "tg.session").read_bytes() == b"old"
    assert (new / "ui_settings.json").exists()
    assert notes and "搬到" in notes[0]
    assert T.migrate_state() == []            # 幂等：第二次什么都不做


def test_migrate_state_keeps_newer_file(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    new = tmp_path / "new"
    legacy.mkdir()
    new.mkdir()
    (legacy / "tg.session").write_bytes(b"old")
    (new / "tg.session").write_bytes(b"new")
    monkeypatch.setattr(T, "LEGACY_STATE", legacy)
    monkeypatch.setattr(T, "STATE", new)
    T.migrate_state()
    assert (new / "tg.session").read_bytes() == b"new"


# ---- 6) 单实例锁：第二个进程必须被挡住 -------------------------------------
CHILD = (
    "import sys, time\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import tgshelf as T\n"
    "print(T.acquire_single_instance())\n"
    "sys.stdout.flush()\n"
    "time.sleep(6)\n"
)


def test_single_instance_blocks_second_process(tmp_path):
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(tmp_path)
    root = str(Path(T.__file__).resolve().parent)
    child = subprocess.Popen([sys.executable, "-c", CHILD, root],
                             env=env, stdout=subprocess.PIPE, text=True)
    try:
        first = child.stdout.readline().strip()
        assert first.startswith("(True"), first       # 子进程先拿到锁
        monkey = pytest.MonkeyPatch()
        try:
            monkey.setattr(T, "STATE", tmp_path / "TgShelf" / "state")
            monkey.setattr(T, "LOCK_FILE", tmp_path / "TgShelf" / "state" / ".instance.lock")
            monkey.setattr(T, "_LOCK_HANDLE", None)
            ok, why = T.acquire_single_instance()
            assert ok is False
            assert "已经有一个" in why
        finally:
            monkey.undo()
    finally:
        child.kill()
        child.wait(timeout=10)


def test_single_instance_reacquire_after_release(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "STATE", tmp_path / "state")
    monkeypatch.setattr(T, "LOCK_FILE", tmp_path / "state" / ".instance.lock")
    monkeypatch.setattr(T, "_LOCK_HANDLE", None)
    ok, why = T.acquire_single_instance()
    assert ok is True and why == ""
    T.release_single_instance()
    monkeypatch.setattr(T, "_LOCK_HANDLE", None)
    ok2, _ = T.acquire_single_instance()
    assert ok2 is True
    T.release_single_instance()
