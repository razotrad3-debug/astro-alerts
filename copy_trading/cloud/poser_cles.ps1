# Pose les cles dans le Worker Cloudflare, directement depuis tes fichiers
# (rien n'est affiche), puis branche Telegram sur le Worker.
$ErrorActionPreference = 'Stop'
$env:WRANGLER_HIDE_BANNER = 'true'
Set-Location $PSScriptRoot

function Lire-Env($chemin) {
    $t = @{}
    foreach ($l in Get-Content -LiteralPath $chemin -Encoding UTF8) {
        if ($l -match '^\s*([A-Z_]+)\s*=\s*(.*)$') { $t[$Matches[1]] = $Matches[2].Trim() }
    }
    return $t
}

$bitunix = Lire-Env (Join-Path $PSScriptRoot '..\..\..\blofin-assistant (Bitunix+BloFin)\secrets\bitunix.env')
$watcher = Lire-Env (Join-Path $PSScriptRoot '..\..\.env')

# Envoi groupé via un fichier JSON temporaire : un pipe PowerShell ajouterait un
# retour à la ligne à chaque clé, et Bitunix la refuserait ("Token invalid").
$secrets = [ordered]@{
    BITUNIX_API_KEY    = "$($bitunix.BITUNIX_API_KEY)".Trim()
    BITUNIX_API_SECRET = "$($bitunix.BITUNIX_API_SECRET)".Trim()
    TELEGRAM_BOT_TOKEN = "$($watcher.TELEGRAM_BOT_TOKEN)".Trim()
}
foreach ($k in $secrets.Keys) { if (-not $secrets[$k]) { throw "Valeur manquante : $k" } }
$tmp = Join-Path $env:TEMP ("copy_" + [guid]::NewGuid().ToString('N') + ".json")
try {
    [IO.File]::WriteAllText($tmp, ($secrets | ConvertTo-Json -Compress))
    npx wrangler secret bulk $tmp | Select-Object -Last 2
} finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }

$cle = (Get-Content -LiteralPath (Join-Path $PSScriptRoot '.copy_secret') -Raw).Trim()
$url = 'https://astro-copy-trading.astro-copy-trading.workers.dev'
Write-Host "`nBranchement de Telegram :"
$chat = (Get-Content -LiteralPath (Join-Path $PSScriptRoot '.copy_chat') -Raw).Trim()
Invoke-RestMethod "$url/installer?cle=$cle&chat=$chat" | ConvertTo-Json -Compress -Depth 5
Write-Host "`nEtat :"
Invoke-RestMethod "$url/sante" | ConvertTo-Json -Compress
