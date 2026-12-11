# PowerShell wrapper: passes everything to save-commit.sh through Git Bash.
#   .\scripts\save-commit.ps1 -m "feat: add login page" C:\path\to\login.tsx openby/app/login.tsx
#   .\scripts\save-commit.ps1 --list
$bash = Join-Path $env:ProgramFiles 'Git\bin\bash.exe'
if (-not (Test-Path $bash)) { $bash = 'bash' }
$script = (Join-Path $PSScriptRoot 'save-commit.sh') -replace '\\', '/'
$conv = foreach ($a in $args) { if ($a -match '^[A-Za-z]:\\') { $a -replace '\\', '/' } else { $a } }
& $bash $script @conv
exit $LASTEXITCODE
