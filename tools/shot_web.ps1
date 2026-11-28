# 给「TG网盘」窗口截屏（验收用）：按 PID 找主窗口 → 置前 → 只截它自己的 bbox → 存 PNG
#
#   powershell -ExecutionPolicy Bypass -File tools\shot_web.ps1 -Pid 1234 -Out ..\out\ui-20261124 -Name gui-01-list
#
# 两条规矩（space-hub 2026-11-24 踩过）：
#   1. 截图前必须 SetProcessDPIAware()，否则 125% 缩放下拍到的只是屏幕左上角一块；
#   2. 只截自己窗口的 bbox（GetWindowRect），不要截全屏 —— 用户桌面上可能开着别的东西。
param(
    [Parameter(Mandatory = $true)][int]$AppPid,
    [Parameter(Mandatory = $true)][string]$Out,
    [Parameter(Mandatory = $true)][string]$Name,
    [switch]$AllMonitors
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class W32Shot {
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
"@
[void][W32Shot]::SetProcessDPIAware()

$proc = Get-Process -Id $AppPid -ErrorAction Stop
$h = $proc.MainWindowHandle
if ($h -eq [IntPtr]::Zero) { throw "PID $AppPid 没有主窗口（还没起来？）" }
if (-not [W32Shot]::IsWindowVisible($h)) { throw "PID $AppPid 的窗口不可见" }

[void][W32Shot]::ShowWindow($h, 9)              # SW_RESTORE
[void][W32Shot]::BringWindowToTop($h)
[void][W32Shot]::SetForegroundWindow($h)
Start-Sleep -Milliseconds 600

$r = New-Object W32Shot+RECT
if (-not [W32Shot]::GetWindowRect($h, [ref]$r)) { throw "GetWindowRect 失败" }
$w = $r.Right - $r.Left
$hh = $r.Bottom - $r.Top
if ($w -le 0 -or $hh -le 0) { throw "窗口尺寸异常：${w}x${hh}" }

New-Item -ItemType Directory -Force -Path $Out | Out-Null
$file = Join-Path $Out ("{0}.png" -f $Name)
$bmp = New-Object System.Drawing.Bitmap($w, $hh)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size($w, $hh)))
$bmp.Save($file, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Host ("shot: {0}  {1}x{2}  rect=({3},{4})-({5},{6})" -f $file, $w, $hh, $r.Left, $r.Top, $r.Right, $r.Bottom)

