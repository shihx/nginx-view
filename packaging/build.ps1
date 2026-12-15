# Windows 单文件打包（PyInstaller）
# 用法：powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# 产物：dist\nginx-view.exe（把 data\ 和 web\dist 一起带走或首次运行自动建）

param(
  [string]$Name = 'nginx-view',
  [switch]$SkipFrontend
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
  $py = Join-Path $root '.venv\Scripts\python.exe'
  if (-not (Test-Path $py)) { throw "没找到 $py，请先建 venv 并 pip install -e ." }

  if (-not $SkipFrontend) {
    Write-Host '==> 构建前端'
    Push-Location (Join-Path $root 'web')
    try { npm run build } finally { Pop-Location }
  }

  Write-Host '==> 检查 PyInstaller'
  & $py -m PyInstaller --version | Out-Null

  Write-Host '==> PyInstaller onefile'
  $env:PYTHONPATH = ''
  & $py -m PyInstaller `
    --noconfirm --clean --onefile --console `
    --name $Name `
    --paths (Join-Path $root 'src') `
    --add-data "web/dist;web/dist" `
    --collect-submodules uvicorn `
    --hidden-import uvicorn.logging `
    --hidden-import uvicorn.loops.auto `
    --hidden-import uvicorn.protocols.http.auto `
    --hidden-import uvicorn.protocols.websockets.auto `
    --hidden-import uvicorn.lifespan.on `
    --exclude-module torch `
    --exclude-module tensorflow `
    --exclude-module matplotlib `
    --exclude-module numpy `
    --exclude-module pandas `
    (Join-Path $root 'packaging\entry.py')
  if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败，退出码 $LASTEXITCODE" }

  $exe = Join-Path $root "dist\$Name.exe"
  if (-not (Test-Path $exe)) { throw "没生成 $exe" }
  $mb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
  Write-Host "==> 完成：$exe（$mb MB）"
  Write-Host "    试跑：dist\$Name.exe --port 8000"
} finally {
  Pop-Location
}
