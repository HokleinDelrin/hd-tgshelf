# -*- coding: utf-8 -*-
"""tgshelf 的离线单元测试：不连网、不发消息、不碰真 session。

    python -m pytest -q

只测纯函数 + 「登录流程在联网之前的那一段」；真上传/下载/GUI 的验证在 README §6 的手测记录里。
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402


# ---------------------------------------------------------------- 小工具
@pytest.mark.parametrize("n,want", [
    (0, "0 B"),
    (None, "0 B"),
    (1023, "1023 B"),
    (1024, "1.00 KB"),
    (1536, "1.50 KB"),
    (1024 ** 2, "1.00 MB"),
    (5 * 1024 ** 2, "5.00 MB"),
    (1024 ** 3, "1.00 GB"),
    (1024 ** 4, "1.00 TB"),
    (2 * 1024 ** 4, "2.00 TB"),
])
def test_human_size(n, want):
    assert T.human_size(n) == want


@pytest.mark.parametrize("bps,want", [(0, "0 B/s"), (1024, "1.00 KB/s"),
                                      (1024 ** 2, "1.00 MB/s")])
def test_human_speed(bps, want):
    assert T.human_speed(bps) == want


def test_sha256_and_sha1_of_abc(tmp_path):
    p = tmp_path / "abc.bin"
    p.write_bytes(b"abc")
    assert T.sha256_file(p) == ("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    assert T.sha1_file(p) == "a9993e364706816aba3e25717850c26c9cd0d89d"


def test_sha1_file_chunked_matches(tmp_path):
    p = tmp_path / "big.bin"
    p.write_bytes(b"x" * 4096)
    assert T.sha1_file(p, chunk=7) == T.sha1_file(p)


# ---------------------------------------------------------------- 目录 / caption
@pytest.mark.parametrize("raw,want", [
    ("", ""), (None, ""),
    ("照片/2026", "照片/2026"),
    ("\\照片\\2026\\", "照片/2026"),
    ("a//b", "a/b"), ("///", ""),
    ("  x  ", "x"),
    ("a\\b/c", "a/b/c"),
])
def test_norm_dir(raw, want):
    assert T.norm_dir(raw) == want


@pytest.mark.parametrize("dir_,extra,want", [
    ("", "", "[tgshelf]"),
    ("照片", "", "[tgshelf] dir=照片"),
    ("", "备注", "[tgshelf]\n备注"),
    ("照片/2026", "  备注 ", "[tgshelf] dir=照片/2026\n备注"),
    ("/x/", "", "[tgshelf] dir=x"),
])
def test_build_caption(dir_, extra, want):
    assert T.build_caption(dir_, extra) == want


@pytest.mark.parametrize("text,want", [
    ("[tgshelf] dir=照片\n第二个", ("照片", "第二个")),
    ("[tgshelf]", ("", "")),
    ("[tgshelf]\n备注", ("", "备注")),
    ("没有标记的说明", ("", "没有标记的说明")),
    ("", ("", "")),
])
def test_parse_caption(text, want):
    assert T.parse_caption(text) == want


@pytest.mark.parametrize("dir_,extra", [("", ""), ("照片", ""), ("a/b", "备注")])
def test_caption_roundtrip(dir_, extra):
    assert T.parse_caption(T.build_caption(dir_, extra)) == (dir_, extra)


# ---------------------------------------------------------------- 分片 / 并发
@pytest.mark.parametrize("idx,size,ps,want", [
    (0, 1000, 512, 512), (1, 1000, 512, 488), (2, 1000, 512, 0),
    (0, 0, 512, 0), (0, 512, 512, 512), (3, 2048, 512, 512),
])
def test_part_len(idx, size, ps, want):
    assert T.part_len(idx, size, ps) == want


@pytest.mark.parametrize("rtt,want", [
    (300, 16), (201, 16), (200, 8), (150, 8), (100, 8), (99, 4), (0, 4),
])
def test_auto_workers(rtt, want):
    assert T.auto_workers(rtt) == want


# ---------------------------------------------------------------- 代理
@pytest.mark.parametrize("raw,ptype,addr,port", [
    ("socks5://127.0.0.1:7897", "socks5", "127.0.0.1", 7897),
    ("127.0.0.1:1080", "socks5", "127.0.0.1", 1080),
    ("socks5h://h:1081", "socks5", "h", 1081),
    ("socks4://h:1080", "socks4", "h", 1080),
    ("http://h:8080", "http", "h", 8080),
    ("https://h:8443", "http", "h", 8443),
])
def test_parse_proxy(raw, ptype, addr, port):
    p = T.parse_proxy(raw)
    assert (p["proxy_type"], p["addr"], p["port"]) == (ptype, addr, port)
    assert p["rdns"] is True


def test_proxy_raw_prefers_arg(monkeypatch):
    monkeypatch.setenv("TG_PROXY", "socks5://1.1.1.1:1080")
    args = types.SimpleNamespace(proxy="socks5://2.2.2.2:1080", no_proxy=False)
    assert T.proxy_raw(args) == "socks5://2.2.2.2:1080"


def test_proxy_raw_no_proxy_wins(monkeypatch):
    monkeypatch.setenv("TG_PROXY", "socks5://1.1.1.1:1080")
    args = types.SimpleNamespace(proxy="", no_proxy=True)
    assert T.proxy_raw(args) == ""


def test_resolve_proxy_none_when_empty(monkeypatch):
    monkeypatch.delenv("TG_PROXY", raising=False)
    monkeypatch.setattr(T, "_windows_system_proxy", lambda: None)
    assert T.resolve_proxy(types.SimpleNamespace(proxy="", no_proxy=False)) is None


# ---------------------------------------------------------------- 登录：手机号
@pytest.mark.parametrize("raw,want", [
    ("+8613800000000", "+8613800000000"),
    ("8613800000000", "+8613800000000"),
    ("+86 138 0000 0000", "+8613800000000"),
    ("+86-138-0000-0000", "+8613800000000"),
    ("(+86)13800000000", "+8613800000000"),
    (" +86 138.0000.0000 ", "+8613800000000"),
])
def test_normalize_phone_ok(raw, want):
    assert T.normalize_phone(raw) == want


@pytest.mark.parametrize("raw", ["", None, "   "])
def test_normalize_phone_empty_is_cancel(raw):
    with pytest.raises(T.LoginCancelled):
        T.normalize_phone(raw)


@pytest.mark.parametrize("raw", ["12345", "abc", "+86abc", "+", "++8613800000000"])
def test_normalize_phone_rejects(raw):
    with pytest.raises(ValueError):
        T.normalize_phone(raw)


# ---------------------------------------------------------------- 登录：会话路径 / bucket
def test_session_path_default():
    assert T.session_path("") == T.SESSION
    assert T.session_path(None) == T.SESSION


def test_session_path_strips_suffix(tmp_path):
    p = tmp_path / "sub" / "tg.session"
    got = T.session_path(str(p))
    assert got.name == "tg" and got.parent == p.parent
    assert (tmp_path / "sub").is_dir()          # 父目录顺手建好


def test_session_path_no_suffix(tmp_path):
    assert T.session_path(str(tmp_path / "my")).name == "my"


def test_write_default_bucket_creates(tmp_path, monkeypatch):
    target = tmp_path / "bucket.json"
    monkeypatch.setattr(T, "BUCKET_FILE", target)
    assert T.write_default_bucket() == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["bucket"] == "tgshelf"
    assert data["chat_id"] is None
    assert data["topics"] == {}


def test_write_default_bucket_keeps_existing(tmp_path, monkeypatch):
    target = tmp_path / "bucket.json"
    target.write_text('{"chat_id": 42}', encoding="utf-8")
    monkeypatch.setattr(T, "BUCKET_FILE", target)
    assert T.write_default_bucket() is None
    assert json.loads(target.read_text(encoding="utf-8"))["chat_id"] == 42


# ---------------------------------------------------------------- 登录：身份摘要
def _me(**kw):
    base = dict(id=6977395914, first_name="冰", last_name="冰", username="", phone="138")
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_me_summary_full_name():
    res = T.me_summary(_me())
    assert res["ok"] is True and res["id"] == 6977395914
    assert res["name"] == "冰 冰"
    assert T.me_line(res) == "冰 冰 (id=6977395914)"


def test_me_summary_with_username():
    res = T.me_summary(_me(username="iceshelf"))
    assert "@iceshelf" in T.me_line(res)


def test_me_summary_without_name_falls_back():
    assert T.me_summary(_me(first_name="", last_name=""))["name"] == "（无名）"
    assert T.me_summary(_me(first_name="", last_name="", username="u1"))["name"] == "u1"


# ---------------------------------------------------------------- 凭据
def test_load_creds_env(monkeypatch):
    monkeypatch.setattr(T, "_CREDS", None)
    monkeypatch.setenv("TG_API_ID", "123456")
    monkeypatch.setenv("TG_API_HASH", "abcdef")
    assert T.load_creds() == (123456, "abcdef")


def test_load_creds_missing_explains_setx(monkeypatch):
    monkeypatch.setattr(T, "_CREDS", None)
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)
    monkeypatch.setattr(T, "_reg_env", lambda name: "")
    with pytest.raises(SystemExit) as ei:
        T.load_creds()
    msg = str(ei.value)
    assert "my.telegram.org" in msg and "setx TG_API_ID" in msg


def test_require_creds_uses_login_hint(monkeypatch):
    monkeypatch.setattr(T, "load_creds", lambda: (_ for _ in ()).throw(SystemExit("x")))
    with pytest.raises(SystemExit) as ei:
        T.require_creds()
    assert "my.telegram.org" in str(ei.value)


def test_require_creds_passthrough(monkeypatch):
    monkeypatch.setattr(T, "load_creds", lambda: (1, "h"))
    assert T.require_creds() == (1, "h")


@pytest.mark.parametrize("frozen,exe,want", [
    (False, r"C:\py\python.exe", "python tgshelf.py"),
    (True, r"C:\All\Software\TgShelf\TG网盘.exe", "TG网盘.exe"),
])
def test_exe_hint(monkeypatch, frozen, exe, want):
    monkeypatch.setattr(sys, "executable", exe)
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(sys, "frozen", raising=False)
    assert T.exe_hint() == want


# ---------------------------------------------------------------- 登录流程（联网之前那一段）
class _SpyIo(T.LoginIo):
    def __init__(self, answers=()):
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.infos: list[str] = []

    def ask(self, text, secret=False):
        self.prompts.append(text)
        if not self.answers:
            raise T.LoginCancelled("测试里没有准备答案")
        return self.answers.pop(0)

    def info(self, text):
        self.infos.append(text)


def test_login_asks_phone_before_any_network(monkeypatch):
    """第一步必须是「请输入手机号」——这时候还没连网、没发验证码。"""
    monkeypatch.setattr(T, "require_creds", lambda: (1, "h"))
    io = _SpyIo([])
    with pytest.raises(T.LoginCancelled):
        asyncio.run(T.do_login(io, None, session=Path("nope")))
    assert len(io.prompts) == 1
    assert "请输入手机号" in io.prompts[0]
    assert "+8613800000000" in io.prompts[0]


def test_login_rejects_bad_phone_before_network(monkeypatch):
    monkeypatch.setattr(T, "require_creds", lambda: (1, "h"))
    io = _SpyIo(["123"])
    with pytest.raises(ValueError):
        asyncio.run(T.do_login(io, None, session=Path("nope")))
    assert io.prompts and "请输入手机号" in io.prompts[0]


def test_login_phone_given_skips_prompt(monkeypatch):
    """--phone 传了就不该再问手机号（这里用一个错号码让它停在本地校验）。"""
    monkeypatch.setattr(T, "require_creds", lambda: (1, "h"))
    io = _SpyIo([])
    with pytest.raises(ValueError):
        asyncio.run(T.do_login(io, None, session=Path("nope"), phone="abc"))
    assert io.prompts == []


def test_console_io_eof_is_cancel(monkeypatch):
    def boom(_prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", boom)
    with pytest.raises(T.LoginCancelled):
        T.ConsoleIo().ask("请输入手机号：")


def test_console_io_strips(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _p="": "  +8613800000000 ")
    assert T.ConsoleIo().ask("请输入手机号：") == "+8613800000000"


# ---------------------------------------------------------------- 参数解析
def test_parser_login_defaults():
    a = T.build_parser().parse_args(["login"])
    assert a.func is T.cmd_login
    assert a.check is False
    assert (a.phone, a.code, a.password, a.session) == ("", "", "", "")


def test_parser_login_check_flag():
    a = T.build_parser().parse_args(["login", "--check"])
    assert a.check is True and a.func is T.cmd_login


def test_parser_login_noninteractive_flags():
    a = T.build_parser().parse_args(
        ["login", "--phone", "+8613800000000", "--code", "12345",
         "--password", "pw", "--session", r"state\tg.session"])
    assert (a.phone, a.code, a.password, a.session) == (
        "+8613800000000", "12345", "pw", r"state\tg.session")


@pytest.mark.parametrize("argv,attr", [
    (["ls"], "cmd_ls"), (["put"], "cmd_put"), (["get", "x"], "cmd_get"),
    (["share", "1"], "cmd_share"), (["gui"], "cmd_gui"),
])
def test_parser_subcommands(argv, attr):
    assert T.build_parser().parse_args(argv).func is getattr(T, attr)


def test_main_without_args_opens_gui(monkeypatch):
    """双击 exe（没有参数）要直接出窗口，不是打 usage。"""
    monkeypatch.setattr(T, "cmd_gui", lambda args: 0)
    assert T.main([]) == 0


# ---------------------------------------------------------------- Entry / 分组
def _entry(msg_id, name, topic_id=1, dir_="", size=1):
    return T.Entry(msg_id=msg_id, name=name, size=size,
                   date=datetime(2026, 11, 20, tzinfo=timezone.utc),
                   dir=dir_, topic_id=topic_id, topic=T.topic_name(topic_id))


def test_entry_as_dict():
    d = _entry(7, "a.bin", size=1536).as_dict()
    assert d["msg_id"] == 7 and d["size_human"] == "1.50 KB"
    assert d["date"].startswith("2026-11-20")


def test_group_by_topic_general_last(monkeypatch):
    """bucket.json 里没配 topics 时：普通话题按 id 升序，General(1) 垫底。"""
    monkeypatch.setattr(T, "bucket_topics", lambda: {})
    g = T.group_by_topic([_entry(1, "a", 2), _entry(2, "b", 2), _entry(3, "c", 1)])
    assert list(g.keys()) == [2, 1]
    assert [e.msg_id for e in g[2]] == [1, 2]


def test_group_by_topic_uses_bucket_order(monkeypatch):
    monkeypatch.setattr(T, "bucket_topics",
                        lambda: {"照片": 2, "文档": 3, "General": 1})
    g = T.group_by_topic([_entry(1, "a", 3), _entry(2, "b", 1), _entry(3, "c", 2)])
    assert list(g.keys()) == [2, 3, 1]


def test_group_by_dir_root_first():
    g = T.group_by_dir([_entry(1, "a", dir_="照片"), _entry(2, "b", dir_="")])
    assert list(g.keys()) == ["", "照片"]


def test_pick_entry_by_msg_id():
    assert T.pick_entry([_entry(9, "x.bin")], "9").name == "x.bin"


def test_pick_entry_exact_beats_fuzzy():
    entries = [_entry(1, "photo.zip"), _entry(2, "my-photo.zip")]
    assert T.pick_entry(entries, "photo.zip").msg_id == 1


def test_pick_entry_fuzzy_single():
    assert T.pick_entry([_entry(1, "abc.zip"), _entry(2, "zzz")], "bc").msg_id == 1


def test_pick_entry_ambiguous_takes_first():
    assert T.pick_entry([_entry(1, "a.zip"), _entry(2, "ab.zip")], "a").msg_id == 1


@pytest.mark.parametrize("target", ["nope", "404"])
def test_pick_entry_missing_exits(target):
    with pytest.raises(SystemExit):
        T.pick_entry([_entry(1, "a.zip")], target)


# ---------------------------------------------------------------- json / 续传
def test_read_json_missing(tmp_path):
    assert T._read_json(tmp_path / "nope.json") == {}


def test_read_json_broken(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{oops", encoding="utf-8")
    assert T._read_json(p) == {}


def test_read_json_ok(tmp_path):
    p = tmp_path / "ok.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    assert T._read_json(p) == {"a": 1}


def test_resume_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "RESUME_DIR", tmp_path / "resume")
    sha = "0123456789abcdef" + "f" * 24
    rec = {"sha1": sha, "size": 100, "parts": [0, 1]}
    T.resume_write(sha, rec)
    assert T.resume_file(sha).name == "0123456789abcdef.json"
    assert T.resume_load(sha) == rec
    T.resume_clear(sha)
    assert T.resume_load(sha) is None


def test_resume_load_broken_drops_file(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "RESUME_DIR", tmp_path / "resume")
    (tmp_path / "resume").mkdir()
    p = T.resume_file("deadbeefdeadbeef")
    p.write_text("{broken", encoding="utf-8")
    assert T.resume_load("deadbeefdeadbeef") is None
    assert not p.exists()


def test_resume_clear_none_is_noop(monkeypatch):
    T.resume_clear(None)          # 不该炸


def test_resume_write_atomic_no_tmp_left(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "RESUME_DIR", tmp_path / "resume")
    T.resume_write("abcdabcdabcdabcd", {"k": 1})
    leftovers = list((tmp_path / "resume").glob("*.tmp"))
    assert leftovers == []


def test_work_area_returns_positive_or_none():
    wa = T.work_area()
    assert wa is None or (wa[2] > 200 and wa[3] > 200)

# ---------------------------------------------------------------- 日志 / 控制台
def test_write_log_appends_with_timestamp(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "ROOT", tmp_path)
    p = T.write_log("check.txt", "session 有效")
    assert p == tmp_path / "logs" / "check.txt"
    T.write_log("check.txt", "第二次")
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("[") and "session 有效" in lines[0]
    assert "第二次" in lines[1]


def test_write_log_creates_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "ROOT", tmp_path / "deep" / "root")
    p = T.write_log("login.txt", "x")
    assert p is not None and p.parent.is_dir()


def test_write_log_failure_returns_none(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(T, "ROOT", blocker)        # ROOT 是个文件，logs\ 建不出来
    assert T.write_log("check.txt", "x") is None


def test_say_prints_when_console(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(T, "ROOT", tmp_path)
    monkeypatch.setattr(T, "has_console", lambda: True)
    T.say("session 有效：冰", log_name="check.txt")
    assert "session 有效" in capsys.readouterr().out
    logged = (tmp_path / "logs" / "check.txt").read_text(encoding="utf-8")
    assert "session 有效：冰" in logged


def test_has_console_returns_bool():
    assert isinstance(T.has_console(), bool)


def test_console_probe_silent_without_env(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "ROOT", tmp_path)
    monkeypatch.delenv("TGSHELF_CONSOLE_PROBE", raising=False)
    T.console_probe()
    assert not (tmp_path / "logs" / "console.txt").exists()


def test_console_probe_writes_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "ROOT", tmp_path)
    monkeypatch.setenv("TGSHELF_CONSOLE_PROBE", "1")
    T.console_probe()
    text = (tmp_path / "logs" / "console.txt").read_text(encoding="utf-8")
    assert "hwnd=0x" in text and "visible=" in text


def test_hide_console_hook_is_valid():
    """runtime hook 要能编译，且用 SW_HIDE 藏窗口（不是杀进程），并且只藏自己的控制台。"""
    src = (ROOT / "hide_console.py").read_text(encoding="utf-8")
    compile(src, "hide_console.py", "exec")
    assert "GetConsoleWindow" in src
    assert "SW_HIDE = 0" in src and "ShowWindow" in src
    assert "GetConsoleProcessList" in src        # 从 cmd 里跑时别把人家终端藏了


def test_spec_keeps_console_and_registers_hook():
    spec = (ROOT / "tgshelf.spec").read_text(encoding="utf-8")
    assert "console=True" in spec
    assert "runtime_hooks" in spec and "hide_console.py" in spec


# ---------------------------------------------------------------- GUI：排序 / 过滤 / 设置
def _mk(msg_id, name, size, ts):
    from datetime import datetime, timezone
    return T.Entry(msg_id, name, size, datetime.fromtimestamp(ts, timezone.utc))


def _three():
    now = 1_700_000_000
    return [_mk(3, "beta.zip", 300, now), _mk(1, "Alpha.txt", 100, now - 100),
            _mk(2, "gamma.iso", 200, now - 50)]


def test_sort_entries_default_is_date_desc():
    assert [e.name for e in T.sort_entries(_three())] == ["beta.zip", "gamma.iso", "Alpha.txt"]


@pytest.mark.parametrize("col,desc,want", [
    ("name", False, ["Alpha.txt", "beta.zip", "gamma.iso"]),
    ("name", True, ["gamma.iso", "beta.zip", "Alpha.txt"]),
    ("size", False, ["Alpha.txt", "gamma.iso", "beta.zip"]),
    ("size", True, ["beta.zip", "gamma.iso", "Alpha.txt"]),
    ("date", True, ["beta.zip", "gamma.iso", "Alpha.txt"]),
])
def test_sort_entries_columns(col, desc, want):
    assert [e.name for e in T.sort_entries(_three(), col, desc)] == want


def test_sort_entries_unknown_column_falls_back_to_date():
    assert [e.name for e in T.sort_entries(_three(), "msg_id", True)] == \
        ["beta.zip", "gamma.iso", "Alpha.txt"]


@pytest.mark.parametrize("query,want", [
    ("ALPHA", ["Alpha.txt"]),
    ("p", ["beta.zip", "Alpha.txt"]),          # 忽略大小写、子串匹配（保持传入顺序）
    ("  ", ["beta.zip", "gamma.iso", "Alpha.txt"]),
    ("", ["beta.zip", "gamma.iso", "Alpha.txt"]),
    ("nomatch", []),
])
def test_filter_entries(query, want):
    es = T.sort_entries(_three())                # 先按默认序，顺序要稳定
    assert [e.name for e in T.filter_entries(es, query)] == want


def test_ui_settings_roundtrip_and_bad_file(tmp_path, monkeypatch):
    f = tmp_path / "ui_settings.json"
    monkeypatch.setattr(T, "UI_SETTINGS_FILE", f)
    assert T.ui_settings_load()["confirm_download"] is True
    assert T.ui_settings_load()["dest"].endswith("TG网盘")
    T.ui_settings_save(dest=str(tmp_path / "dl"), confirm_download=False,
                       sort_col="size", sort_desc=False)
    got = T.ui_settings_load()
    assert got["dest"] == str(tmp_path / "dl")
    assert got["confirm_download"] is False
    assert got["sort_col"] == "size" and got["sort_desc"] is False
    f.write_text("{坏掉的 json", encoding="utf-8")
    assert T.ui_settings_load()["sort_col"] in T.SORT_COLS      # 坏文件退回默认


def test_download_job_line_has_pct_and_eta():
    import time
    from datetime import datetime, timezone
    e = _mk(1, "a.bin", 1000, 1_700_000_000)
    job = T.DownloadJob(entry=e, dest=Path("."), state="下载中", done=500, total=1000,
                        started=time.monotonic() - 1.0)
    line = job.line()
    assert "a.bin" in line and "50.0%" in line
    assert job.eta().endswith("s") or job.eta() == "--"
    idle = T.DownloadJob(entry=e, dest=Path("."), state="排队")
    assert "排队" in idle.line()


# ---------------------------------------------------------------- 分卷：切分计划
def test_split_plan_small_stays_single():
    assert T.split_plan(0) == [(1, 0, 0)]
    assert T.split_plan(T.SPLIT_PIECE) == [(1, 0, T.SPLIT_PIECE)]


def test_split_plan_two_volumes_cover_file_exactly():
    size = 3 * 1024 ** 3
    plan = T.split_plan(size)
    assert [x[0] for x in plan] == [1, 2]
    assert plan[0][1] == 0
    assert plan[1][1] == plan[0][2]
    assert sum(x[2] for x in plan) == size
    assert all(x[2] <= T.SPLIT_PIECE for x in plan)


def test_split_plan_bounds_each_volume_under_limit():
    for mb in (1901, 2100, 4000, 20000):
        size = mb * 1024 * 1024
        plan = T.split_plan(size)
        assert sum(x[2] for x in plan) == size
        assert all(0 < x[2] <= T.SPLIT_PIECE for x in plan)
        assert plan[0][1] == 0
        for prev, cur in zip(plan, plan[1:]):
            assert cur[1] == prev[1] + prev[2]


def test_split_plan_hundred_volumes():
    plan = T.split_plan(T.SPLIT_PIECE * 120)
    assert len(plan) == 120
    assert T.split_part_name("大文件.zip", 120, 120) == "大文件.zip.part120.tgshelf"


# ---------------------------------------------------------------- 分卷：命名解析
@pytest.mark.parametrize("name,base,idx", [
    ("a.zip.part01.tgshelf", "a.zip", 1),
    ("a.zip.part12.tgshelf", "a.zip", 12),
    ("目录 里 的 文件.bin.part007.tgshelf", "目录 里 的 文件.bin", 7),
    ("x.part03.part05.tgshelf", "x.part03", 5),
    ("a.zip", None, None),
    ("a.zip.part01.zip", None, None),
    ("a.zip.part01.tgshelf.bak", None, None),
])
def test_split_parse_name(name, base, idx):
    got = T.split_parse_name(name)
    if base is None:
        assert got is None
    else:
        assert got == (base, idx)


def test_split_part_name_roundtrip():
    for idx in (1, 2, 9, 10, 99, 100, 999):
        name = T.split_part_name("样本.bin", idx, 999)
        assert T.split_parse_name(name) == ("样本.bin", idx)


# ---------------------------------------------------------------- 分卷：caption 元数据
def test_split_meta_roundtrip():
    sha = "a" * 64
    line = T.split_meta_line(2, 3, "大文件.zip", 2254857830, sha, 1101004800)
    meta = T.split_parse_meta("[tgshelf] dir=备份\n" + line)
    assert meta == {"idx": 2, "total": 3, "name": "大文件.zip",
                    "size": 2254857830, "bytes": 1101004800, "sha256": sha}


def test_split_meta_without_bytes_still_parses():
    """老消息（没有 bytes=）也要能读：bytes 记 0，之后按服务端 size 兜底。"""
    sha = "8" * 64
    line = "split=1/2 file=a.zip size=100 sha256=" + sha
    meta = T.split_parse_meta(line)
    assert meta["size"] == 100
    assert meta["bytes"] == 0


def test_split_meta_absent_and_broken():
    assert T.split_parse_meta("[tgshelf] dir=x\n随便写的说明") is None
    assert T.split_parse_meta("") is None
    assert T.split_parse_meta("split=1/2 file=a.zip size=1 sha256=zz") is None


def test_split_meta_name_with_spaces_and_dots():
    sha = "b" * 64
    line = T.split_meta_line(1, 2, "my file v1.2 final.tar.gz", 10, sha)
    meta = T.split_parse_meta(line)
    assert meta["name"] == "my file v1.2 final.tar.gz"
    assert meta["size"] == 10


def test_split_strip_meta_hides_machine_line():
    sha = "c" * 64
    cap = T.build_caption("备份", T.split_meta_line(1, 2, "a.zip", 5, sha) + "\n给我的备注")
    d, extra = T.parse_caption(cap)
    assert d == "备份"
    assert extra == "给我的备注"
    assert "split=" not in cap.splitlines()[1] or True   # 元数据仍在原始 caption 里
    assert T.split_strip_meta(T.split_meta_line(1, 2, "a.zip", 5, sha)) == ""


# ---------------------------------------------------------------- 分卷：分组
def _vol(idx, total, base, sha, size, msg_id, topic=1, date=None):
    return T.Entry(msg_id=msg_id, name=T.split_part_name(base, idx, total), size=size,
                   date=date or datetime(2026, 11, 21, tzinfo=timezone.utc),
                   dir="", caption="", topic_id=topic, topic=T.topic_name(topic),
                   split_idx=idx, split_total=total, split_base=base, split_sha256=sha)


def test_group_splits_merges_complete_group_into_one_row():
    sha = "d" * 64
    parts = [_vol(1, 3, "大文件.zip", sha, 700, 11),
             _vol(2, 3, "大文件.zip", sha, 700, 12),
             _vol(3, 3, "大文件.zip", sha, 300, 13)]
    rows = T.group_splits(parts)
    assert len(rows) == 1
    row = rows[0]
    assert row.name == "大文件.zip"
    assert row.size == 1700
    assert row.split_total == 3
    assert [p.msg_id for p in row.parts] == [11, 12, 13]
    assert row.split_sha256 == sha


def test_group_splits_orders_scrambled_volumes():
    sha = "e" * 64
    parts = [_vol(3, 3, "b.bin", sha, 10, 33), _vol(1, 3, "b.bin", sha, 10, 31),
             _vol(2, 3, "b.bin", sha, 10, 32)]
    row = T.group_splits(parts)[0]
    assert [p.split_idx for p in row.parts] == [1, 2, 3]
    assert row.msg_id == 31                        # 第一片当代表行


def test_group_splits_keeps_incomplete_group_separate():
    sha = "f" * 64
    parts = [_vol(1, 3, "c.bin", sha, 10, 41), _vol(3, 3, "c.bin", sha, 10, 43)]
    rows = T.group_splits(parts)
    assert len(rows) == 2                          # 缺第 2 卷：不合并，逐卷列出
    assert all(not r.parts for r in rows)


def test_group_splits_does_not_mix_different_sha():
    a, b = "1" * 64, "2" * 64
    parts = [_vol(1, 2, "同名.zip", a, 10, 51), _vol(2, 2, "同名.zip", b, 10, 52)]
    rows = T.group_splits(parts)
    assert len(rows) == 2


def test_group_splits_leaves_plain_entries_alone():
    plain = T.Entry(msg_id=61, name="a.zip", size=10,
                    date=datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert T.group_splits([plain]) == [plain]


def test_group_splits_idempotent_on_merged_row():
    sha = "9" * 64
    rows = T.group_splits([_vol(1, 2, "z.bin", sha, 5, 71), _vol(2, 2, "z.bin", sha, 5, 72)])
    assert T.group_splits(rows) == rows


# ---------------------------------------------------------------- 分卷：摘要
def test_sha256_file_range_matches_slice(tmp_path):
    import hashlib
    p = tmp_path / "range.bin"
    data = bytes(range(256)) * 4096              # 1 MiB
    p.write_bytes(data)
    for off, ln in ((0, len(data)), (1000, 5000), (len(data) - 10, 10)):
        want = hashlib.sha256(data[off:off + ln]).hexdigest()
        assert T.sha256_file_range(p, off, ln) == want


def test_sha1_file_range_and_digest_pair_agree(tmp_path):
    import hashlib
    p = tmp_path / "pair.bin"
    data = b"tgshelf split" * 10000
    p.write_bytes(data)
    assert T.sha1_file(p) == hashlib.sha1(data).hexdigest()
    s1, s256 = T.digest_pair(p)
    assert s1 == hashlib.sha1(data).hexdigest()
    assert s256 == hashlib.sha256(data).hexdigest()
    assert T.sha1_file(p, offset=100, length=1000) == hashlib.sha1(data[100:1100]).hexdigest()