# Soundings: remove it from this computer (Windows; double-click uninstall.bat, which runs this file).
# It asks before each step:
#   1. the AI models Soundings downloads (embeddinggemma and the gemma4 sizes), which Ollama keeps in
#      %USERPROFILE%\.ollama; models you added yourself are left alone and listed;
#   2. this folder: the app, its Python, its own copy of Ollama, and your chats, notebooks and collections.
# Nothing else on the computer is touched.
$ErrorActionPreference = "Continue"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Api = "http://127.0.0.1:11434"
$Models = @("embeddinggemma", "gemma4:e2b", "gemma4:e4b", "gemma4:26b")

function Ask($question) {
    $a = Read-Host "$question [yes/no]"
    return $a -match '^(y|yes)$'
}
function Up {
    try { Invoke-RestMethod "$Api/api/version" -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}

Write-Host "Remove Soundings from this computer"
Write-Host "==================================="
$running = Get-Process python, pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Here\*" }
if ($running) {  # this copy of Soundings is running
    Write-Host "Soundings seems to be running. Close its window first, then run this again."
    exit 1
}

# 1. The models
$started = $null
if (-not (Up)) {
    $candidates = @("$Here\.ollama\bin\ollama.exe", "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe")
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    $exe = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if ($exe) {
        $started = Start-Process -FilePath $exe -ArgumentList "serve" -WindowStyle Hidden -PassThru
        for ($i = 0; $i -lt 20 -and -not (Up); $i++) { Start-Sleep -Milliseconds 500 }
    }
}
if (Up) {
    $installed = @((Invoke-RestMethod "$Api/api/tags").models | ForEach-Object { $_.name })
    $found = @($Models | Where-Object { $installed -contains $_ -or $installed -contains "$($_):latest" })
    if ($found.Count -gt 0) {
        Write-Host ""
        Write-Host "AI models Soundings downloads, found on this computer: $($found -join ', ')"
        Write-Host "(If you used any of these before Soundings, with Ollama or another app, answer no to keep them.)"
        if (Ask "Remove these models?") {
            foreach ($m in $found) {
                $body = @{ model = $m; name = $m } | ConvertTo-Json
                try {
                    Invoke-RestMethod "$Api/api/delete" -Method Delete -Body $body -ContentType "application/json" | Out-Null
                    Write-Host "  removed $m"
                } catch { Write-Host "  could not remove $($m): $($_.Exception.Message)" }
            }
        }
    } else {
        Write-Host "None of the models Soundings downloads are on this computer."
    }
    $others = @($installed | Where-Object { $_ -notin ($Models + @("embeddinggemma:latest")) })
    if ($others.Count -gt 0) {
        Write-Host ""
        Write-Host "Other models stay on this computer (remove them in Ollama if you want):"
        $others | ForEach-Object { Write-Host "  $_" }
    }
} else {
    Write-Host "Ollama is not available, so the models could not be checked. They are kept in $env:USERPROFILE\.ollama\models."
}
if ($started) { Stop-Process -Id $started.Id -Force -ErrorAction SilentlyContinue }

# 2. This folder
Write-Host ""
$size = (Get-ChildItem $Here -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
Write-Host ("This folder: {0} ({1:N1} GB)" -f $Here, ($size / 1GB))
Write-Host "It holds the app, its Python, its own Ollama if it downloaded one, and your chats, notebooks and collections."
if (Ask "Delete this folder? This cannot be undone.") {
    Set-Location $env:TEMP
    # This script is inside the folder, so the deletion runs from a separate process after this one ends.
    $parent = Split-Path -Parent $Here
    $cleanup = "Start-Sleep 2; Remove-Item -LiteralPath '$Here' -Recurse -Force; " +
               "if ((Split-Path -Leaf '$parent') -eq 'Soundings') { Remove-Item -LiteralPath '$parent' -ErrorAction SilentlyContinue }"
    Start-Process powershell -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $cleanup -WindowStyle Hidden
    Write-Host "Deleting $Here ..."
} else {
    Write-Host "Kept the folder."
}
Write-Host ""
Write-Host "Done."
