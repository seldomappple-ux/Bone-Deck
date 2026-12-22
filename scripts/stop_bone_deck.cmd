@echo off
powershell -NoProfile -Command "$conns = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue; if (-not $conns) { Write-Host 'Bone Deck 未在运行。'; exit 0 }; $pids = $conns.OwningProcess | Sort-Object -Unique; foreach ($p in $pids) { $proc = Get-CimInstance Win32_Process -Filter \"ProcessId=$p\" -ErrorAction SilentlyContinue; if ($proc -and $proc.CommandLine -match 'atlas') { Stop-Process -Id $p -Force; Write-Host \"已停止 Bone Deck (PID $p)\" } else { Write-Host \"跳过非 Bone Deck 进程 (PID $p)\" } }"
pause
