# -*- coding: utf-8 -*-
"""从打包后的 onedir exe 里读回主脚本（tgshelf）字节码常量，确认新代码真在包里。

onelir 的这个包里没有单独的 pyz-00.pyz —— PYZ 被打进 exe 的 CArchive，
所以先 extract 出 PYZ 字节，再按 Zlib 包解析。

跑法：python tools\\verify_exe_const.py "C:\\All\\Software\\TgShelf\\TG网盘.exe" 扫码登录
"""
import sys
import tempfile
import types
from pathlib import Path


def walk_consts(code, out, depth=0):
    if depth > 40:
        return
    for c in code.co_consts:
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, types.CodeType):
            walk_consts(c, out, depth + 1)


def main() -> int:
    exe = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\All\Software\TgShelf\TG网盘.exe")
    want = sys.argv[2] if len(sys.argv) > 2 else "扫码登录"
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    arc = CArchiveReader(str(exe))
    names = list(arc.toc.keys()) if hasattr(arc.toc, "keys") else [e[-1] for e in arc.toc]
    print("EXE_ENTRIES", len(names))
    if "tgshelf" not in names:
        print("NO_SCRIPT_ENTRY", names)
        return 2
    # 主脚本作为一个独立条目放在 CArchive 里（没进 PYZ），内容是 marshal 过的 code
    import marshal
    code = marshal.loads(arc.extract("tgshelf"))
    pyz_name = next((n for n in names if str(n).endswith(".pyz")), None)
    print("SCRIPT_ENTRY tgshelf  PYZ", pyz_name)
    consts = []
    walk_consts(code, consts)
    hits = [c for c in consts if want in c]
    print("CONST_COUNT", len(consts), "HITS", len(hits))
    for c in hits[:6]:
        print("  HIT>", c.replace("\n", " ")[:90])
    fnames = [c.co_name for c in code.co_consts if isinstance(c, types.CodeType)]
    print("TOP_FUNCS", fnames[:8])
    print("QR_TOP_FUNCS", [n for n in fnames if "qr" in n.lower()])
    panel = next((c for c in code.co_consts
                  if isinstance(c, types.CodeType) and c.co_name == "LoginPanel"), None)
    if panel is not None:
        methods = [c.co_name for c in panel.co_consts if isinstance(c, types.CodeType)]
        print("LOGINPANEL_QR_METHODS", [m for m in methods if "qr" in m.lower()])
    # 顺带确认 qrcode 库在包里（它是 Canvas 画二维码的数据来源）
    if pyz_name:
        tmp = Path(tempfile.gettempdir()) / "tg_verify_pyz.pyz"
        tmp.write_bytes(arc.extract(pyz_name))
        members = list(ZlibArchiveReader(str(tmp)).toc)
        print("QRCODE_IN_PYZ", [m for m in members if m.startswith("qrcode")][:5])
        tmp.unlink(missing_ok=True)
    return 0 if hits else 1


if __name__ == "__main__":
    raise SystemExit(main())
