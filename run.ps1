# Starts the SSRS Analytics Team platform on http://127.0.0.1:8700
$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
Set-Location $PSScriptRoot
$py = 'C:\Users\Developer\tools\python\python.exe'          # portable Python (installers blocked by policy)
if (-not (Test-Path $py)) { $py = 'python' }
if (-not (Test-Path 'settings.json')) { Copy-Item 'settings.example.json' 'settings.json' }
$site = Get-Content 'settings.json' -Raw | ConvertFrom-Json
$map = $site.share_map
if ($map -and $map.drive -and -not (Test-Path "$($map.drive)\")) { net use $map.drive $map.unc /persistent:no | Out-Null }
& $py -c "import sys; sys.path.insert(0,'.'); from app.main import run; run()"
