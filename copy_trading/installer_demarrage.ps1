# Lance Astro Copy Trading a chaque ouverture de session Windows (sans droits admin).
$demarrage = [Environment]::GetFolderPath('Startup')
$cible = Join-Path $PSScriptRoot 'lancer_cache.vbs'
$sh = New-Object -ComObject WScript.Shell
$lnk = $sh.CreateShortcut((Join-Path $demarrage 'Astro Copy Trading.lnk'))
$lnk.TargetPath = 'wscript.exe'
$lnk.Arguments = '"' + $cible + '"'
$lnk.WorkingDirectory = $PSScriptRoot
$lnk.Save()
Start-Process wscript.exe -ArgumentList ('"' + $cible + '"')
Write-Host "Installe et lance. Journal : $PSScriptRoot\bot.log"
