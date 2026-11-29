$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
& $python .\src\shell.py @args
