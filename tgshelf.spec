# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包脚本 —— onedir（**不是 onefile**）。

为什么 onedir：onefile 每次启动都要把 ~30 MB 解压到 %TEMP%，双击要等好几秒，
杀软也更容易把它当木马（「拾卷」踩过这个坑）。onedir 只是多一个 _internal 目录，
整个目录一起搬就行。

    python -m PyInstaller --noconfirm --clean tgshelf.spec
    powershell -ExecutionPolicy Bypass -File tools\package.ps1 -Build   # 打包 + 复制 + 快捷方式

产物：dist\TG网盘\TG网盘.exe（console 子程序，所以 `TG网盘.exe login --check` 有输出）。
配置与 session 不放 _internal：tgshelf.py 里 app_root() 按 exe 定位，
运行后 bucket.json / state\ 就在 exe 旁边。
"""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve()          # noqa: F821 - PyInstaller 注入
NAME = "TG网盘"

a = Analysis(                            # noqa: F821
    [str(ROOT / "tgshelf.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        # 网盘式界面：三份资源必须进包。`html=` 走 NavigateToString（没有 base URL），
        # 所以 tgshelf_web.render_html() 把 css/js 内联进 index.html 再喂 WebView2。
        (str(ROOT / "assets" / "index.html"), "assets"),
        (str(ROOT / "assets" / "app.css"), "assets"),
        (str(ROOT / "assets" / "app.js"), "assets"),
        (str(ROOT / "assets" / "app.ico"), "assets"),
    ],
    hiddenimports=[
        "qrcode", "qrcode.constants",      # 扫码登录：tg://login URL → 黑白矩阵（Canvas 画）
        "telethon", "telethon.errors", "telethon.crypto", "telethon.extensions",
        "telethon.network", "telethon.sessions", "telethon.tl", "telethon.tl.functions",
        "telethon.tl.types",
        "tgshelf_web",                     # 网盘式界面（js_api 层）
        "webview", "webview.platforms.edgechromium", "webview.platforms.winforms",
        "clr_loader", "pythonnet",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(ROOT / "hide_console.py")],   # 启动第一帧就把控制台藏掉（不是没有）
    excludes=[                           # 测试 / 工具 / 重科学库都不进包
        "pytest", "_pytest", "tests", "tools", "numpy", "pandas", "matplotlib",
        "scipy", "docx", "openpyxl", "IPython", "jupyter", "notebook",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)                        # noqa: F821

exe = EXE(                               # noqa: F821
    pyz, a.scripts, [], exclude_binaries=True,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,                        # 有控制台：print / --check 正常；黑框由 runtime hook 藏起来
    icon=str(ROOT / "assets" / "app.ico"),
)

coll = COLLECT(                          # noqa: F821
    exe, a.binaries, a.datas,
    strip=False, upx=False, name=NAME,
)
