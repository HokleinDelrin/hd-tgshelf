# -*- coding: utf-8 -*-
"""PyInstaller **runtime hook**：把控制台窗口藏起来（不是没有）。

用户的规矩（2026-11-20）：GUI 程序可以带控制台——这样 `print`、`--check` 都正常——
但**不许让人看到黑框，也不许抢前台**。

为什么必须是 runtime hook：它在解释器启动前就跑，能消掉「闪一下」的那一帧；
写在 main() 开头做不到，那帧已经画出来了。

两个判断：
1. `GetConsoleWindow()` 为 0 = 本来没有控制台（windowed 构建），什么都不用做。
2. `GetConsoleProcessList` 返回 >1 = 这个控制台是**别人（cmd/PowerShell）的**，
   藏了会把人家的终端窗口也藏掉，所以只藏「只有我们自己挂着」的控制台。
"""
import ctypes

SW_HIDE = 0

try:
    _k32 = ctypes.windll.kernel32
    _hwnd = _k32.GetConsoleWindow()
    if _hwnd:
        _buf = (ctypes.c_uint * 8)()
        _attached = _k32.GetConsoleProcessList(_buf, 8)     # 0=失败，否则是进程个数
        if _attached <= 1:                                   # 独占的控制台 = 自己双击起来的
            ctypes.windll.user32.ShowWindow(_hwnd, SW_HIDE)
except Exception:                      # 藏窗口失败也不能拦住程序启动
    pass
