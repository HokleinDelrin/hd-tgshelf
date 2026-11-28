# 打包 + 部署到 C:\All\Software\TgShelf\ + 建开始菜单快捷方式，最后读回三项。
#
#   powershell -ExecutionPolicy Bypass -File tools\package.ps1          # 只复制/部署（用已有 dist）
#   powershell -ExecutionPolicy Bypass -File tools\package.ps1 -Build   # 先重新打包
#
# 规矩（~/.dsh/AGENTS.md §11）：
#   - 运行目录用 ASCII：C:\All\Software\<ASCII>\，不要放工作区（那里有 Low Mandatory Level 标签）
#   - onedir 要整个目录一起搬（exe + _internal）
#   - 快捷方式三项（TargetPath / WorkingDirectory / IconLocation）必须读回来
param(
    [switch]$Build,
    [string]$Dest = "C:\All\Software\TgShelf"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root "dist\TG网盘"
$Exe  = Join-Path $Dest "TG网盘.exe"

if ($Build) {
    # 清掉旧的 build/（PyInstaller 的增量缓存偶尔会把 exclude 吞掉）
    Remove-Item -Recurse -Force (Join-Path $Root "build") -ErrorAction SilentlyContinue
    Push-Location $Root
    python -m PyInstaller --noconfirm --clean tgshelf.spec
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { throw "PyInstaller 失败，退出码 $code" }
}

if (-not (Test-Path $Dist)) { throw "没有 $Dist —— 先加 -Build 打包一次" }

# 0) 旧版先备份：更新一律**原地覆盖同一 exe 路径**（快捷方式/图钉绑在路径上，不用重建）
if (Test-Path $Exe) {
    $Bak = "{0}.bak-{1}" -f $Dest, (Get-Date -Format "yyyyMMdd-HHmmss")
    robocopy $Dest $Bak /E /NFL /NDL /NJH /NJS /NP | Out-Null
    Write-Host "旧版已备份到 $Bak"
}
# 1) 复制（不是移动）：整个 onedir 一起过去
New-Item -ItemType Directory -Force -Path (Join-Path $Dest "logs") | Out-Null
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
# /E 而不是 /MIR：/MIR 会把 dest 里的 state\ 和 bucket.json 一起删掉
robocopy $Dist $Dest /E /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 失败，退出码 $LASTEXITCODE" }

# 2) 配置与 state 放 exe 旁边（exe 里 app_root() 按 exe 定位）
$Bucket = Join-Path $Root "bucket.json"
if (Test-Path $Bucket) { Copy-Item $Bucket (Join-Path $Dest "bucket.json") -Force }

$StateSrc = Join-Path $Root "state"
$StateDst = Join-Path $Dest "state"
New-Item -ItemType Directory -Force -Path $StateDst | Out-Null
$Sess = Join-Path $StateSrc "tg.session"
$SessDst = Join-Path $StateDst "tg.session"
# 目标已有 session 就不覆盖（那边的登录可能更新）：只在缺失时复制一份让他开机就能用
if ((Test-Path $Sess) -and -not (Test-Path $SessDst)) {
    Copy-Item $Sess $SessDst
    Write-Host "已复制 state\tg.session（那边已有的话不会被覆盖）"
}

# 3) 开始菜单快捷方式
$Lnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\TG网盘.lnk"
$sh = New-Object -ComObject WScript.Shell
$sc = $sh.CreateShortcut($Lnk)
$sc.TargetPath = $Exe
$sc.WorkingDirectory = $Dest
$sc.IconLocation = "$Exe,0"
$sc.Description = "TG网盘 —— 把 Telegram 当网盘用"
$sc.Save()

# 4) 读回三项（不许只说"已放进开始菜单"）
$rb = $sh.CreateShortcut($Lnk)
$size = (Get-Item $Exe).Length
Write-Host ""
Write-Host ("exe : {0}  ({1:N2} MB, 时间戳 {2})" -f $Exe, ($size / 1MB), (Get-Item $Exe).LastWriteTime)
Write-Host ("lnk : {0}" -f $Lnk)
Write-Host ("TargetPath       = {0}" -f $rb.TargetPath)
Write-Host ("WorkingDirectory = {0}" -f $rb.WorkingDirectory)
Write-Host ("IconLocation     = {0}" -f $rb.IconLocation)
$label = (icacls $Dest | Select-String -Pattern "Mandatory Label")
Write-Host ("完整性标签       = {0}" -f ($(if ($label) { $label.Line.Trim() } else { "无（正常，不会被沙箱降权）" })))
