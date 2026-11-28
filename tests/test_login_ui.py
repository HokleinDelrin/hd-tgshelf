# -*- coding: utf-8 -*-
"""登录面板相关的离线测试：国家/手机号、凭据写回、登录状态诊断、GUI 面板结构。

    python -m pytest tests -q

一条都不连网、不写真注册表（writer / _reg_env 全部打桩）、不碰真 session。
"""
from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402

HASH_OK = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def isolated_creds(monkeypatch):
    """save_creds 会写 os.environ，测完复原，别污染别的测试。"""
    before = {k: os.environ.get(k) for k in ("TG_API_ID", "TG_API_HASH")}
    monkeypatch.setattr(T, "_CREDS", None, raising=False)
    yield
    for k, v in before.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    T.forget_creds_cache()


# ---------------------------------------------------------------- 国家/地区
def test_countries_cover_required_prefixes():
    prefixes = [p for p, _n in T.COUNTRIES]
    for want in ("+86", "+852", "+853", "+886", "+81", "+82", "+1", "+44",
                 "+65", "+60", "+61", "+7", "+49", "+33"):
        assert want in prefixes, want
    assert len(prefixes) == len(set(prefixes)), "国家码不许重复"


def test_default_country_is_mainland():
    assert T.DEFAULT_COUNTRY == "+86 中国大陆"
    assert T.country_choices()[0] == T.DEFAULT_COUNTRY


@pytest.mark.parametrize("label,want", [
    ("+86 中国大陆", "+86"), ("+852 香港", "+852"), ("+1 美国/加拿大", "+1"),
    ("  +886 台湾 ", "+886"), ("+971 阿联酋", "+971"),
])
def test_country_prefix_parses(label, want):
    assert T.country_prefix(label) == want


@pytest.mark.parametrize("label", ["", "86", "中国大陆", "电话 +86"])
def test_country_prefix_rejects_garbage(label):
    with pytest.raises(ValueError):
        T.country_prefix(label)


# ---------------------------------------------------------------- 手机号
@pytest.mark.parametrize("local", ["13800000000", "138 0000 0000", "138-0000-0000",
                                   "(138)00000000", "123456"])
def test_phone_problem_accepts(local):
    assert T.phone_problem(local) == ""


@pytest.mark.parametrize("local,kw", [
    ("", "先填手机号"),
    ("+8613800000000", "只能填数字"),
    ("138abc", "只能填数字"),
    ("12345", "6–15 位"),
    ("1234567890123456", "6–15 位"),
])
def test_phone_problem_rejects(local, kw):
    assert kw in T.phone_problem(local)


def test_join_phone_builds_e164():
    assert T.join_phone("+86 中国大陆", "13800000000") == "+8613800000000"
    assert T.join_phone("+852 香港", "9123 4567") == "+85291234567"
    assert T.join_phone("+1 美国/加拿大", "4155550123") == "+14155550123"


def test_join_phone_rejects_bad_number():
    with pytest.raises(ValueError):
        T.join_phone("+86 中国大陆", "12ab")
    with pytest.raises(ValueError):
        T.join_phone("+86 中国大陆", "+8613800000000")


def test_phone_preview_masks_and_counts():
    got = T.phone_preview("+86 中国大陆", "13800000000")
    assert got == "将发送到：+86 138…（11 位数字）"
    bad = T.phone_preview("+86 中国大陆", "12")
    assert bad.startswith("将发送到：—（") and "6–15 位" in bad


# ---------------------------------------------------------------- 凭据格式
@pytest.mark.parametrize("api_id,api_hash,kw", [
    ("", "", "都还没填"),
    ("", HASH_OK, "缺 api_id"),
    ("abc", HASH_OK, "只能是数字"),
    ("123456", "", "缺 api_hash"),
    ("123456", "abc", "32 位十六进制"),
])
def test_creds_problem_reports(api_id, api_hash, kw):
    assert kw in T.creds_problem(api_id, api_hash)


@pytest.mark.parametrize("api_id,api_hash", [(123456, HASH_OK), ("987654", HASH_OK.upper())])
def test_creds_problem_ok(api_id, api_hash):
    assert T.creds_problem(api_id, api_hash) == ""


# ---------------------------------------------------------------- 凭据写回
def test_save_creds_writes_both_values_and_reads_back(isolated_creds, monkeypatch):
    wrote: dict = {}
    T.save_creds(123456, HASH_OK.upper(),
                 writer=lambda k, v: wrote.__setitem__(k, v), broadcast=False)
    assert wrote == {"TG_API_ID": "123456", "TG_API_HASH": HASH_OK}
    monkeypatch.setattr(T, "_reg_env", lambda name: wrote.get(name, ""))
    T.forget_creds_cache()
    assert T.load_creds() == (123456, HASH_OK)


def test_save_creds_is_live_without_restart(isolated_creds):
    T.save_creds(654321, HASH_OK, writer=lambda k, v: None, broadcast=False)
    assert T.load_creds() == (654321, HASH_OK)          # 进程内立刻生效
    assert os.environ["TG_API_ID"] == "654321"
    assert os.environ["TG_API_HASH"] == HASH_OK


@pytest.mark.parametrize("api_id,api_hash", [("abc", HASH_OK), ("123456", "abc"), ("", "")])
def test_save_creds_rejects_bad_values(isolated_creds, api_id, api_hash):
    wrote: dict = {}
    with pytest.raises(ValueError):
        T.save_creds(api_id, api_hash, writer=lambda k, v: wrote.__setitem__(k, v),
                     broadcast=False)
    assert wrote == {}


def test_creds_status_from_env(monkeypatch):
    monkeypatch.setenv("TG_API_ID", "777")
    assert T.creds_status() == {"api_id": 777, "source": "env"}


def test_creds_status_from_registry(monkeypatch):
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.setattr(T, "_reg_env",
                        lambda n: "888" if n == "TG_API_ID" else "")
    assert T.creds_status() == {"api_id": 888, "source": "registry"}


def test_creds_status_missing(monkeypatch):
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.setattr(T, "_reg_env", lambda _n: "")
    assert T.creds_status() == {"api_id": 0, "source": "missing"}


# ---------------------------------------------------------------- 上次登录状态
def test_login_state_roundtrip(tmp_path, monkeypatch):
    f = tmp_path / "login_state.json"
    monkeypatch.setattr(T, "LOGIN_STATE_FILE", f)
    assert T.login_state_load() == {"api_id": 0, "phone": "", "at": ""}
    T.login_state_save(api_id=123456, phone="+8613800000000", at="2026-11-21 16:00")
    got = T.login_state_load()
    assert got == {"api_id": 123456, "phone": "+8613800000000", "at": "2026-11-21 16:00"}
    raw = f.read_text(encoding="utf-8")
    assert "api_hash" not in raw and "session" not in raw   # 只存 id/号码/时间


def test_login_state_broken_file_is_empty(tmp_path, monkeypatch):
    f = tmp_path / "login_state.json"
    f.write_text("{不是 json", encoding="utf-8")
    monkeypatch.setattr(T, "LOGIN_STATE_FILE", f)
    assert T.login_state_load()["api_id"] == 0


# ---------------------------------------------------------------- 诊断
def _me_ok():
    return {"ok": True, "id": 42, "name": "冰冰", "username": "bing",
            "phone": "+8613800003951"}


def test_diagnose_all_ok(tmp_path):
    sess = tmp_path / "tg"
    (tmp_path / "tg.session").write_bytes(b"x" * 16)
    rep = T.diagnose_login(session=sess, proxy="socks5://127.0.0.1:7897", proxy_ok=True,
                           api_id=123456, last_api_id=123456, me=_me_ok())
    assert rep["ok"] and rep["level"] == "ok" and rep["api_changed"] is False
    assert len(rep["lines"]) == 3
    assert "存在，修改于" in rep["lines"][0]
    assert "@bing" in rep["lines"][1] and "尾号" not in rep["lines"][1]
    assert "可达" in rep["lines"][2]
    assert "一切正常" in rep["advice"]


def test_diagnose_session_missing(tmp_path):
    rep = T.diagnose_login(session=tmp_path / "tg", proxy="", proxy_ok=None)
    assert rep["ok"] is False and rep["level"] == "error"
    assert "不存在" in rep["lines"][0]
    assert "重新登一次" in rep["advice"]


def test_diagnose_session_expired(tmp_path):
    (tmp_path / "tg.session").write_bytes(b"x")
    rep = T.diagnose_login(session=tmp_path / "tg", proxy="socks5://127.0.0.1:7897",
                           proxy_ok=True, me=None)
    assert rep["ok"] is False
    assert "未登录" in rep["lines"][1]
    assert "session 在但 Telegram 不认" in rep["advice"]


def test_diagnose_proxy_down(tmp_path):
    (tmp_path / "tg.session").write_bytes(b"x")
    rep = T.diagnose_login(session=tmp_path / "tg", proxy="socks5://127.0.0.1:7897",
                           proxy_ok=False, me=None)
    assert "不通" in rep["lines"][2]
    assert "代理不通" in rep["advice"]


def test_diagnose_api_id_changed(tmp_path):
    (tmp_path / "tg.session").write_bytes(b"x")
    rep = T.diagnose_login(session=tmp_path / "tg", proxy="", proxy_ok=None,
                           api_id=999, last_api_id=123, me=_me_ok())
    assert rep["api_changed"] is True
    assert "api_id 从 123 变成了 999" in rep["advice"]
    assert rep["level"] == "warn"        # 能用，但要提醒别乱换 api_id


def test_diagnose_error_line_keeps_reason(tmp_path):
    (tmp_path / "tg.session").write_bytes(b"x")
    rep = T.diagnose_login(session=tmp_path / "tg", err="RuntimeError: 连不上 Telegram")
    assert "失败 —— RuntimeError: 连不上 Telegram" in rep["lines"][1]


# ---------------------------------------------------------------- GUI 面板
def test_login_panel_builds_and_validates():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as e:                       # 没有可用显示
        pytest.skip("没有可用的 Tk 显示：%s" % e)
    root.withdraw()
    args = T.build_parser().parse_args(["gui"])
    try:
        app = T.GuiApp(root, args=args)
        T.gui_build(app)
        panel = T.LoginPanel(app)
        panel.win.withdraw()
        root.update_idletasks()
        assert panel.var_country.get() == T.DEFAULT_COUNTRY
        assert "+886 台湾" in list(panel.cmb_country.cget("values"))
        assert panel.ent_api_hash.cget("show") == "•"

        panel.var_local.set("13800000000")
        root.update_idletasks()
        assert panel.var_preview.get() == "将发送到：+86 138…（11 位数字）"
        assert "disabled" not in str(panel.btn_send.cget("state"))
        assert panel.phone_e164() == "+8613800000000"

        panel.var_local.set("+86 138")
        root.update_idletasks()
        assert "disabled" in str(panel.btn_send.cget("state"))
        assert "只能填数字" in panel.var_hint.get()

        rep = T.diagnose_login(session=Path("state/tg"), proxy="socks5://1.2.3.4:1080",
                               proxy_ok=False, me=_me_ok())
        panel.show_report(rep)
        root.update_idletasks()
        assert "代理不通" in panel.txt_report.get("1.0", "end")

        app.on_open_login()
        assert getattr(app, "login_panel", None) is not panel   # 面板已关，重新开一个
        panel.close()
        assert app.login_panel is not None
        app.login_panel.close()
        app.shutdown()
    finally:
        with contextlib.suppress(Exception):
            root.destroy()
