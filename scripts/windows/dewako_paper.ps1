# Dewako ETH 1.0 - PAPER run on this PC (simulated money only; live trading stays LOCKED; no exchange keys are used or asked for).
#
#   First time / update:   powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action setup
#   Check on it:           powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action status
#   Stop it:               powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action stop
#   Live vs backtest:      powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action verify   (read-only)
#   Paper test bot:        ... -Action testbot [-Step report|start|stop|baseline]   (report is read-only; see docs/PAPER_TEST_BOT.md)
#   Before the baseline:   ... -Action preflight   (read-only checks; the baseline step runs it too and refuses on a FAIL)
#   (-Action run is what the scheduled task calls, -Action watchdog what the watchdog task calls every 5 minutes,
#    -Action selftest what CI runs under Windows PowerShell 5.1 and PowerShell 7; you do not need to run them yourself.)
#
# What setup does, in order (re-running it is safe: it updates the code and restarts, it never creates a second bot):
#   1. checks git and Python 3.12/3.13      2. clones or fast-forwards the repo into <Root>\dewako-ai-trading-engine2 (main)
#   3. creates a virtualenv with the exact versions CI tests (constraints-test.txt)
#   4. keeps all state OUTSIDE the repo in <Root>\paper-state (database, logs, secrets) so git updates never touch it
#   5. registers a scheduled task "Dewako Paper" that starts the app at logon, and "Dewako Paper Watchdog" that checks it every
#      5 minutes and starts it again if no engine process is left, or restarts an engine that made no bot decision for over
#      4h15m (every check is written to paper-state\logs\watchdog.log; a stale restart is marked ALERT)
#   6. starts it, creates the first admin, creates + enables bot "dewako-eth-paper" (Dewako ETH 1.0, ETH/USDT, 4h, PAPER)
#   7. stops this PC from sleeping or hibernating on AC power
#   8. verifies: the app is healthy, live Binance data gives the 1,210 candles the strategy needs, the bot is enabled
param(
    [ValidateSet("setup", "run", "status", "stop", "watchdog", "selftest", "verify", "testbot", "preflight")] [string]$Action = "setup",
    [ValidateSet("report", "start", "stop", "baseline")] [string]$Step = "report",   # testbot only
    [string]$Root = "C:\Users\Dewako\Documents\DEWAKO-AI",
    [string]$TestUrl = "",         # selftest only: a local HTTP server serving rows0.json / rows1.json / rows2.json (CI starts one)
    [switch]$TestTasks             # selftest only (CI): also register a throw-away watchdog task, read it back, and remove it
)
$ErrorActionPreference = "Stop"
$Repo    = Join-Path $Root "dewako-ai-trading-engine2"
$State   = Join-Path $Root "paper-state"
$Venv    = Join-Path $Root ".venv"
$Py      = Join-Path $Venv "Scripts\python.exe"
$Secrets = Join-Path $State "secrets.json"
$Api     = "http://127.0.0.1:8000"
$Task    = "Dewako Paper"
$Watch   = "Dewako Paper Watchdog"
$Logs    = Join-Path $State "logs"
$BotId   = "dewako-eth-paper"
$TestBot = "plumbing-test"         # Plumbing Test 0.1: paper-only schedule bot that exercises the order path (docs/PAPER_TEST_BOT.md)
$TestOverride = @{ max_consecutive_losses = 50; cooldown_minutes = 0 }

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "ok  $m" -ForegroundColor Green }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }
function RandomSecret([int]$n = 24) {
    $b = New-Object byte[] $n; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
    return ([BitConverter]::ToString($b) -replace '-', '').ToLower()              # 48 hex characters
}
# Native programs (git, pip, python, uvicorn) write normal progress to stderr; under PowerShell 5.1 with ErrorActionPreference=Stop
# that alone aborts the script. Run them with Continue and judge them by their exit code instead.
function Native([scriptblock]$b) {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { & $b } finally { $ErrorActionPreference = $old }
}
function Load-Secrets {
    if (Test-Path $Secrets) { return Get-Content $Secrets -Raw | ConvertFrom-Json }
    $s = [pscustomobject]@{ bootstrap_token = (RandomSecret); admin_user = "dewako"; admin_password = (RandomSecret) }
    New-Item -ItemType Directory -Force -Path $State | Out-Null
    $s | ConvertTo-Json | Set-Content -Path $Secrets -Encoding UTF8
    return $s
}
function Set-AppEnv($s) {
    $env:DEWAKO_ENV = "development"                                   # local single-machine paper run (SQLite)
    $env:DEWAKO_TRADING_DB = Join-Path $State "dewako_trading.db"
    $env:DEWAKO_DB_PATH = Join-Path $State "dewako_market.db"
    $env:DEWAKO_STRATEGY_LOCK = Join-Path $State "strategy_versions.lock.json"
    $env:DEWAKO_MARKET_DATA = "public"                                # Binance/Bybit/OKX public candles, no keys
    $env:DEWAKO_PAPER_TRADING = "1"
    $env:DEWAKO_PAPER_BALANCE = "10000"
    $env:DEWAKO_WORKERS = "1"
    $env:DEWAKO_ALLOW_CODE_PLUGINS = "0"
    $env:DEWAKO_BOOTSTRAP_TOKEN = $s.bootstrap_token
    # quote guard: without these three the execution engine refuses EVERY order ("quote guard configuration is missing").
    # Same values the CI paper soak trades with. ETH/USDT spread is normally ~0.01%, so 0.5% only stops a broken quote.
    $env:DEWAKO_MAX_SPREAD_PCT = "0.5"
    $env:DEWAKO_MAX_PRICE_DEVIATION_PCT = "1.0"
    $env:DEWAKO_MAX_QUOTE_AGE_SECONDS = "120"
    $env:PYTHONUTF8 = "1"
}
# D1 (Phase 5 remediation): under Windows PowerShell 5.1, Invoke-RestMethod / ConvertFrom-Json emit a JSON array as ONE object, so
# @(Invoke-RestMethod ...).Count was 1 for an empty list ("1 total" with nothing there). Enumerate the rows instead.
function Get-Rows($r) { return , @($r | ForEach-Object { $_ } | Where-Object { $null -ne $_ }) }
# The API lists at most $cap rows; compare it with the database count only where both can be complete.
function Compare-Counts([int]$api, [int]$db, [int]$cap) {
    $expect = [Math]::Min($db, $cap)
    if ($api -eq $expect) { return "" }
    return "MISMATCH: the API lists $api, the database has $db" + $(if ($db -gt $cap) { " (the API shows the latest $cap)" } else { "" })
}
# D2: what the watchdog does. It never stops an engine that is still making bot decisions (an order transition could be cut in half);
# it starts the task when no engine process is left. D4 (paper run, 27 Nov 2026): an engine whose workers had all died kept answering
# /health/live for 18 hours, so "answering" is not enough. With owner approval, an engine process with no bot decision for more than
# $StaleMinutes (one 4h candle + 15 min) is stopped and started again, and the watchdog log says so with ALERT.
$StaleMinutes = 255
function Watchdog-Decision([bool]$apiUp, [int]$engineProcs, [string]$taskState, [double]$decisionAgeMin = -1) {
    if ($engineProcs -gt 0 -and $decisionAgeMin -gt $StaleMinutes) { return "restart-stale" }
    if ($apiUp) { return "alive" }
    if ($engineProcs -gt 0) { return "wait" }              # starting up, or hung: logged, not touched
    if ($taskState -eq "Running") { return "restart-stuck" }  # the task's PowerShell host outlived the engine
    return "restart"
}
# Minutes since the bot's newest decision line ("... dewako.bots: bot ... bar ...") in the current engine log; an engine that has not
# logged one yet counts from its log's start. -1 = unknown (no log): never a reason to restart.
function Decision-Age([string[]]$lines, [datetime]$logStart, [datetime]$now) {
    if ($null -eq $logStart -or $logStart -eq [datetime]::MinValue) { return -1 }
    $ref = $logStart
    $last = @($lines | Where-Object { $_ -match "^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d.* dewako\.bots: " }) | Select-Object -Last 1
    if ($last) {
        $t = [datetime]::ParseExact($last.Substring(0, 19), "yyyy-MM-dd HH:mm:ss", [Globalization.CultureInfo]::InvariantCulture)
        if ($t -gt $ref) { $ref = $t }
    }
    return [Math]::Round(($now - $ref).TotalMinutes, 1)
}
function Current-Decision-Age {
    $f = Get-ChildItem (Join-Path $Logs "engine-*.log") -ErrorAction SilentlyContinue | Where-Object Name -notlike "*.out.log" |
         Sort-Object LastWriteTime | Select-Object -Last 1
    if (-not $f) { return -1 }
    return Decision-Age @(Get-Content $f.FullName -Tail 5000) $f.CreationTime (Get-Date)
}
function Stop-Engine {
    Stop-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue
    Start-Sleep 2
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*uvicorn dewako.api.main:app*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }   # the venv launcher may take its child with it
}
function Register-Watchdog([string]$name, [string]$self, [string]$root) {
    $a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$self`" -Action watchdog -Root `"$root`""
    $t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)   # no duration = indefinitely
    $o = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
         -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $name -Action $a -Trigger $t -Settings $o -Description "Starts the Dewako paper run again if it stopped" -Force | Out-Null
    Enable-ScheduledTask -TaskName $name | Out-Null
}
function Engine-Procs { @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*uvicorn dewako.api.main:app*" }) }
function Db-Counts {
    $db = Join-Path $State "dewako_trading.db"
    # no double quotes in the code: Windows PowerShell 5.1 mangles them in arguments to native programs
    $code = 'import sqlite3,sys; c=sqlite3.connect(''file:''+sys.argv[1].replace(chr(92),''/'')+''?mode=ro'',uri=True); ' +
            'print(*[c.execute(''SELECT COUNT(*) FROM ''+t).fetchone()[0] for t in (''positions'',''orders'')])'
    $out = Native { & $Py -c $code $db 2>&1 }
    if ($LASTEXITCODE -ne 0) { return $null }
    $p = ("" + ($out | Select-Object -Last 1)).Trim().Split(" ")
    return @{ positions = [int]$p[0]; orders = [int]$p[1] }
}
function Api-Up { try { (Invoke-RestMethod "$Api/health/live" -TimeoutSec 3).status -eq "alive" } catch { $false } }
function Login($s) {
    $body = @{ username = $s.admin_user; password = $s.admin_password } | ConvertTo-Json
    $r = Invoke-RestMethod "$Api/auth/login" -Method Post -ContentType "application/json" -Body $body
    $t = if ($r.token) { $r.token } elseif ($r.access_token) { $r.access_token } else { $r.session_token }
    if (-not $t) { Die "login answered without a token: $($r | ConvertTo-Json -Compress)" }
    return @{ Authorization = "Bearer $t" }
}


# ------------------------------------------------------------------------------------------------------------- preflight helpers
# Owner-approved 9 Dec 2026: READ-ONLY. Nothing here changes a Windows setting, the registry, the engine or its database; it only reads,
# and writes its own report under paper-state\logs. FAIL = a critical prerequisite (non-zero exit, no baseline); WARNING = not critical.
# Passing it does not guarantee uninterrupted operation.
function Pf([string]$name, [string]$status, [string]$detail, [string]$fix = "") {
    [pscustomobject][ordered]@{ check = $name; status = $status; detail = $detail; remediation = $fix }
}
# Seconds of a powercfg /q setting on AC power: the second-to-last hex value of its output ("Current AC Power Setting Index", then DC).
# Language-independent. -1 when it cannot be read.
function Powercfg-AcSeconds([string[]]$lines) {
    $hex = @($lines | ForEach-Object { [regex]::Matches($_, "0x[0-9a-fA-F]{8}") } | ForEach-Object { $_.Value })
    if ($hex.Count -lt 2) { return -1 }
    return [Convert]::ToInt64($hex[$hex.Count - 2], 16)
}
function Timeout-Verdict([string]$name, [long]$seconds, [string]$fix) {
    if ($seconds -lt 0) { return Pf $name "WARNING" "could not be read from powercfg" $fix }
    if ($seconds -eq 0) { return Pf $name "PASS" "never, on AC power" }
    return Pf $name "FAIL" "after $([math]::Round($seconds / 60)) minutes on AC power" $fix
}
# Win32_Battery.BatteryStatus: 1 discharging, 2 on AC, 3 full, 4 low, 5 critical, 6-9 charging, 10 undefined, 11 partially charged.
function Battery-Verdict($codes) {
    $c = @($codes | Where-Object { $null -ne $_ })
    if ($c.Count -eq 0) { return Pf "AC power" "PASS" "no battery found (a desktop runs on mains power)" }
    if (@($c | Where-Object { $_ -in 1, 4, 5 }).Count) { return Pf "AC power" "FAIL" "running on battery (status $($c -join ','))" "Plug the laptop into mains power and keep it plugged in for the 30 days." }
    if (@($c | Where-Object { $_ -in 2, 3, 6, 7, 8, 9 }).Count -eq $c.Count) { return Pf "AC power" "PASS" "on AC power (status $($c -join ','))" }
    return Pf "AC power" "WARNING" "battery status $($c -join ',') does not say whether AC power is connected" "Check that the charger is connected."
}
# Windows Update pause: PASS when paused for at least $days more days, WARNING otherwise (never critical: Windows caps a pause at 5 weeks).
function Pause-Verdict([string]$expiry, [datetime]$nowUtc, [int]$days = 30) {
    $fix = "Settings > Windows Update > Pause updates: choose the longest pause (up to 5 weeks), and set Active hours to the hours you use the PC. A pause cannot be guaranteed to hold for 30 days."
    if (-not $expiry) { return Pf "Windows Update paused" "WARNING" "updates are not paused" $fix }
    try { $t = [datetime]::Parse($expiry, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal) }
    catch { return Pf "Windows Update paused" "WARNING" "pause end '$expiry' could not be read" $fix }
    $left = ($t - $nowUtc).TotalDays
    if ($left -lt 0) { return Pf "Windows Update paused" "WARNING" "the pause ended $($t.ToString('yyyy-MM-dd HH:mm')) UTC" $fix }
    if ($left -lt $days) { return Pf "Windows Update paused" "WARNING" "paused until $($t.ToString('yyyy-MM-dd HH:mm')) UTC, $([math]::Floor($left)) days: shorter than $days" $fix }
    return Pf "Windows Update paused" "PASS" "paused until $($t.ToString('yyyy-MM-dd HH:mm')) UTC"
}
function Disk-Verdict([double]$freeGB) {
    $fix = "Free disk space on the drive that holds paper-state (empty the Recycle Bin, remove large downloads)."
    if ($freeGB -lt 1) { return Pf "disk space" "FAIL" ("{0:N1} GB free (needs at least 1 GB)" -f $freeGB) $fix }
    if ($freeGB -lt 5) { return Pf "disk space" "WARNING" ("{0:N1} GB free (below 5 GB)" -f $freeGB) $fix }
    return Pf "disk space" "PASS" ("{0:N1} GB free" -f $freeGB)
}
function Decision-Verdict([double]$age) {
    $fix = "The engine is not deciding: run -Action status, then restart it (Stop-ScheduledTask/Start-ScheduledTask -TaskName 'Dewako Paper')."
    if ($age -lt 0) { return Pf "bot deciding" "FAIL" "no engine log or no bot decision found" $fix }
    if ($age -gt $StaleMinutes) { return Pf "bot deciding" "FAIL" "last bot decision $age min ago (over $StaleMinutes)" $fix }
    return Pf "bot deciding" "PASS" "last bot decision $age min ago"
}
function Preflight-ExitCode($results) { if (@($results | Where-Object { $_.status -eq "FAIL" }).Count) { return 1 } else { return 0 } }

# The probes. Each reads only; any error becomes a WARNING or FAIL result, never an exception.
function Run-Preflight {
    $r = New-Object System.Collections.Generic.List[object]
    $nowUtc = (Get-Date).ToUniversalTime()
    try { $r.Add((Battery-Verdict (@(Get-CimInstance Win32_Battery -ErrorAction Stop) | ForEach-Object { [int]$_.BatteryStatus }))) }
    catch { $r.Add((Pf "AC power" "WARNING" "battery status unreadable: $($_.Exception.Message)" "Check that the charger is connected.")) }
    $r.Add((Timeout-Verdict "sleep on AC power" (Powercfg-AcSeconds @(powercfg /q SCHEME_CURRENT SUB_SLEEP STANDBYIDLE 2>$null)) "Run yourself: powercfg /change standby-timeout-ac 0"))
    $r.Add((Timeout-Verdict "hibernate on AC power" (Powercfg-AcSeconds @(powercfg /q SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE 2>$null)) "Run yourself: powercfg /change hibernate-timeout-ac 0"))
    $ux = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings" -ErrorAction SilentlyContinue
    $r.Add((Pause-Verdict ("" + $ux.PauseUpdatesExpiryTime) $nowUtc))
    if ($null -ne $ux -and $null -ne $ux.ActiveHoursStart) { $r.Add((Pf "Windows Update active hours" "PASS" "no automatic restart between $($ux.ActiveHoursStart):00 and $($ux.ActiveHoursEnd):00 (outside them Windows may restart)")) }
    else { $r.Add((Pf "Windows Update active hours" "WARNING" "active hours not readable" "Settings > Windows Update > Advanced options > Active hours.")) }
    $rebootFix = "Restart Windows now, before the baseline, then run -Action preflight again."
    $wu = Test-Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"
    $cbs = Test-Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"
    if ($wu -or $cbs) { $r.Add((Pf "pending restart" "FAIL" ("restart required by " + (@(@("Windows Update") * [int]$wu + @("component servicing") * [int]$cbs) -join " and ") + "; Windows may restart on its own (a scheduled restart time is not readable)") $rebootFix)) }
    else { $r.Add((Pf "pending restart" "PASS" "no restart required by Windows Update or component servicing (a scheduled restart is not detectable beyond this)")) }
    $pfro = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager" -Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations
    if ($pfro) { $r.Add((Pf "pending file operations" "WARNING" "files are waiting to be replaced at the next restart (often harmless)" $rebootFix)) }
    $procs = @(Engine-Procs)
    if ($procs.Count -eq 0) { $r.Add((Pf "engine process" "FAIL" "no engine process" "Start the 'Dewako Paper' task in Task Scheduler, then run -Action status.")) }
    else { $r.Add((Pf "engine process" "PASS" "$($procs.Count) process(es) (the venv launcher and the engine)")) }
    try { $h = Invoke-WebRequest "$Api/health" -UseBasicParsing -TimeoutSec 5; $r.Add((Pf "engine and workers healthy" "PASS" "/health: $($h.Content)")) }
    catch {
        $code = $_.Exception.Response.StatusCode.value__
        $r.Add((Pf "engine and workers healthy" "FAIL" ("/health: " + $(if ($code) { "HTTP $code (degraded)" } else { "no answer" })) "Run -Action status to see which worker is unhealthy; restart the engine if it does not recover."))
    }
    $r.Add((Decision-Verdict (Current-Decision-Age)))
    $db = Join-Path $State "dewako_trading.db"
    if (-not (Test-Path $db)) { $r.Add((Pf "database" "FAIL" "not found: $db" "Run -Action setup.")) }
    else {
        $out = ("" + (Native { & $Py -I -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1].replace(chr(92),'/')+'?mode=ro',uri=True,timeout=10); print(c.execute('PRAGMA quick_check').fetchone()[0], c.execute('SELECT MAX(version) FROM schema_version').fetchone()[0])" $db 2>&1 } | Select-Object -Last 1)).Trim()
        if ($out -match "^ok (\d+)$") { $r.Add((Pf "database" "PASS" "readable, integrity ok, schema version $($Matches[1])")) }
        else { $r.Add((Pf "database" "FAIL" "read-only check failed: $out" "Do not start the baseline; send this output.")) }
    }
    try { Invoke-WebRequest "https://api.binance.com/api/v3/ping" -UseBasicParsing -TimeoutSec 10 | Out-Null; $r.Add((Pf "network (Binance market data)" "PASS" "api.binance.com answers")) }
    catch { $r.Add((Pf "network (Binance market data)" "FAIL" "api.binance.com not reachable: $($_.Exception.Message)" "Check the internet connection; the bot needs Binance market data.")) }
    try { $drive = (Get-Item $State).PSDrive; $r.Add((Disk-Verdict ($drive.Free / 1GB))) }
    catch { $r.Add((Pf "disk space" "WARNING" "free space unreadable" "")) }

    $exit = Preflight-ExitCode $r
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
    $sha = ("" + (Native { git -C $Repo rev-parse HEAD } | Select-Object -Last 1)).Trim()
    $report = [ordered]@{
        recorded_at_utc = $nowUtc.ToString("yyyy-MM-ddTHH:mm:ssZ"); local_time = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss zzz")
        verdict = $(if ($exit) { "FAIL" } else { "PASS" }); exit_code = $exit
        note = "Read-only checks at one moment. Passing does not guarantee uninterrupted operation."
        system = [ordered]@{ computer = $env:COMPUTERNAME; os = "$($os.Caption) $($os.Version)"; last_boot = "$($os.LastBootUpTime)"
                             powershell = "$($PSVersionTable.PSVersion) $($PSVersionTable.PSEdition)"; engine_commit = $sha }
        results = $r
    }
    $path = Join-Path $Logs ("preflight-{0}.json" -f $nowUtc.ToString("yyyyMMddTHHmmssZ"))
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    $report | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 $path
    return [pscustomobject]@{ results = $r; exit = $exit; path = $path }
}
function Show-Preflight($pf) {
    foreach ($x in $pf.results) {
        $c = @{ PASS = "Green"; WARNING = "Yellow"; FAIL = "Red" }[$x.status]
        Write-Host ("{0,-8} {1}: {2}" -f $x.status, $x.check, $x.detail) -ForegroundColor $c
        if ($x.status -ne "PASS" -and $x.remediation) { Write-Host "         fix: $($x.remediation)" }
    }
    Write-Host "report: $($pf.path)"
    Write-Host "These are read-only checks at one moment: passing them does not guarantee uninterrupted operation."
}


# ------------------------------------------------------------------------------------------------------------- testbot helpers
# Pure functions (no API, no files): the selftest runs them in CI.
# The limits with the test bot's own streak/cooldown override set; every other field is kept exactly. $null if the engine does not know
# per-bot overrides (an engine without PR #44): the caller fails closed.
function Testbot-Limits($limits) {
    if ($null -eq $limits -or -not ($limits.PSObject.Properties.Name -contains "paper_bot_overrides")) { return $null }
    $copy = $limits | ConvertTo-Json -Depth 6 | ConvertFrom-Json
    if ($null -eq $copy.paper_bot_overrides) { $copy.paper_bot_overrides = New-Object psobject }
    $copy.paper_bot_overrides | Add-Member -NotePropertyName $TestBot -NotePropertyValue ([pscustomobject]$TestOverride) -Force
    return $copy
}
# The limits as JSON with paper_bot_overrides removed: two limits are "the same except overrides" when these strings are equal.
function Limits-WithoutOverrides($limits) {
    $copy = $limits | ConvertTo-Json -Depth 6 | ConvertFrom-Json
    $copy.PSObject.Properties.Remove("paper_bot_overrides")
    $names = @($copy.PSObject.Properties.Name | Sort-Object)
    return ($names | ForEach-Object { "$_=$($copy.$_ | ConvertTo-Json -Compress -Depth 4)" }) -join ";"
}
function Testbot-OverrideOk($limits) {
    $o = $limits.paper_bot_overrides.$TestBot
    return ($null -ne $o -and [int]$o.max_consecutive_losses -eq $TestOverride.max_consecutive_losses -and [int]$o.cooldown_minutes -eq $TestOverride.cooldown_minutes)
}
# "" when the bot row is exactly the test bot's configuration, else what differs.
function Testbot-RowProblem($row) {
    if ($null -eq $row) { return "the bot does not exist" }
    $want = [ordered]@{ strategy_id = "Plumbing Test"; strategy_version = "0.1"; symbol = "ETH/USDT"; timeframe = "1h"; environment = "PAPER" }
    $bad = @($want.Keys | Where-Object { "$($row.$_)" -ne $want[$_] } | ForEach-Object { "$_ is '$($row.$_)', expected '$($want[$_])'" })
    return ($bad -join "; ")
}
function Bot-Fingerprint($row) { if ($null -eq $row) { return "missing" }; return ($row | ConvertTo-Json -Compress -Depth 3) }
function Ledger { param([string[]]$More) Native { & $Py (Join-Path $Repo "scripts\paper_ledger.py") --db (Join-Path $State "dewako_trading.db") @More } }


# ------------------------------------------------------------------------------------------------------------- testbot
# -Step report (default, read-only) | start | stop | baseline. Never restarts the engine, never resets the database or a balance, never
# touches the Dewako ETH 1.0 bot (its row is compared before and after; any change stops with FAILED).
if ($Action -eq "testbot") {
    $s = Load-Secrets
    if (-not (Api-Up)) { Die "the app is not answering on ${Api}: start it first (-Action status shows why)" }
    $h = Login $s
    $bots = Get-Rows (Invoke-RestMethod "$Api/bots" -Headers $h)
    $eth0 = $bots | Where-Object { $_.bot_id -eq $BotId }
    if (-not $eth0) { Die "bot $BotId not found: run -Action setup first" }
    $tb = $bots | Where-Object { $_.bot_id -eq $TestBot }

    if ($Step -eq "report") {
        if ($tb) { Ok "test bot ${TestBot}: enabled=$($tb.enabled) $($tb.strategy_id) $($tb.strategy_version) $($tb.symbol) $($tb.timeframe) $($tb.environment)" }
        else { Warn "test bot $TestBot does not exist (create it with -Action testbot -Step start)" }
        $f = Get-ChildItem (Join-Path $Logs "engine-*.log") -ErrorAction SilentlyContinue | Where-Object Name -notlike "*.out.log" | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($f) { Write-Host "last test-bot decisions:"; Get-Content $f.FullName -Tail 5000 | Select-String "dewako\.bots: bot $TestBot " | Select-Object -Last 6 | ForEach-Object { Write-Host "  $_" } }
        Ledger; exit $LASTEXITCODE
    }
    if ($Step -eq "stop") {
        if (-not $tb) { Ok "test bot $TestBot does not exist; nothing to stop"; exit 0 }
        Invoke-RestMethod "$Api/bots/$TestBot/disable" -Method Post -Headers $h | Out-Null
        $tb = (Get-Rows (Invoke-RestMethod "$Api/bots" -Headers $h)) | Where-Object { $_.bot_id -eq $TestBot }
        if ("$($tb.enabled)" -notin @("0", "False", "false")) { Die "the test bot is still enabled after disable: $($tb | ConvertTo-Json -Compress)" }
        Ok "test bot $TestBot disabled (an open test position is still managed: its exit and stop keep running only if the bot is enabled; check the report)"
        Ledger; exit $LASTEXITCODE
    }
    if ($Step -eq "baseline") {
        Say "preflight (read-only) before the baseline"
        $pf = Run-Preflight
        Show-Preflight $pf
        if ($pf.exit) { Die "preflight failed: the qualification baseline was NOT written, and the 30-day count has NOT started. Fix the FAIL checks and run this again." }
        $sha = (Native { git -C $Repo rev-parse HEAD } | Select-Object -Last 1).Trim()
        if ($sha -notmatch "^[0-9a-f]{40}$") { Die "could not read the git commit of $Repo ($sha)" }
        $extra = [ordered]@{ bots = $bots; limits = (Invoke-RestMethod "$Api/risk/limits" -Headers $h); health = (Invoke-RestMethod "$Api/health/detailed" -Headers $h)
                             runs_log = @(Get-Content (Join-Path $Logs "runs.log") -Tail 5 -ErrorAction SilentlyContinue)
                             preflight = [ordered]@{ report = $pf.path; results = $pf.results } }
        $tmp = Join-Path $State "baseline-api.tmp.json"
        $extra | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 $tmp
        $out = Join-Path $State ("qualification-baseline-{0}.json" -f (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ"))
        Ledger -More @("--write-baseline", $out, "--sha", $sha, "--extra-json", $tmp); $rc = $LASTEXITCODE
        Remove-Item $tmp -ErrorAction SilentlyContinue
        if ($rc -eq 2) { Die "the baseline was not written" }
        Ok "baseline recorded at commit $sha"; exit $rc
    }

    # ---- start: verify, override, create, enable, verify again
    Say "1/5 safety checks"
    $d0 = Invoke-RestMethod "$Api/health/detailed" -Headers $h
    if ("$($d0.live_trading)" -eq "ENABLED") { Die "live trading is ENABLED; the test bot is paper-only and is not started next to live trading" }
    Ok "live trading: $($d0.live_trading)"
    $strat = (Get-Rows (Invoke-RestMethod "$Api/strategies" -Headers $h)) | Where-Object { $_.name -eq "Plumbing Test" -and $_.version -eq "0.1" }
    if (-not $strat) { Die "this engine has no Plumbing Test 0.1: merge PR #44 and run -Action setup first" }
    if ("$($strat.experimental)" -notin @("True", "true")) { Die "Plumbing Test 0.1 is not marked experimental; refusing" }
    Ok "Plumbing Test 0.1 is experimental (never live, never selected)"

    Say "2/5 the test bot's own loss streak and cooldown (set BEFORE it can trade, so its first loss does not pause it)"
    $r0 = Invoke-RestMethod "$Api/risk/limits" -Headers $h
    $want = Testbot-Limits $r0.limits
    if ($null -eq $want) { Die "the engine's risk limits have no paper_bot_overrides: merge PR #44 and run -Action setup first" }
    if (Testbot-OverrideOk $r0.limits) { Ok "override already set: $($TestOverride | ConvertTo-Json -Compress)" }
    else {
        $body = @{ limits = $want; reason = "paper test bot ${TestBot}: its own streak/cooldown (docs/PAPER_TEST_BOT.md)" } | ConvertTo-Json -Depth 8
        try { Invoke-RestMethod "$Api/risk/limits" -Method Put -ContentType "application/json" -Headers $h -Body $body | Out-Null }
        catch { Die "the limits change was refused: $($_.ErrorDetails.Message)" }
    }
    $r1 = Invoke-RestMethod "$Api/risk/limits" -Headers $h
    if (-not (Testbot-OverrideOk $r1.limits)) { Die "the override is not in force after the change: $($r1.limits.paper_bot_overrides | ConvertTo-Json -Compress)" }
    if ((Limits-WithoutOverrides $r1.limits) -ne (Limits-WithoutOverrides $r0.limits)) { Die "another risk limit changed; stop and check -Action status" }
    Ok "override in force for $TestBot only; every other limit unchanged (version $($r1.version), source $($r1.source))"

    Say "3/5 the test bot"
    if (-not $tb) {
        $botBody = @{ bot_id = $TestBot; strategy = "Plumbing Test"; version = "0.1"; symbol = "ETH/USDT"; timeframe = "1h"; exchange = "paper"; environment = "PAPER" } | ConvertTo-Json
        try { Invoke-RestMethod "$Api/bots" -Method Post -ContentType "application/json" -Headers $h -Body $botBody | Out-Null; Ok "bot $TestBot created" }
        catch { Die "bot creation failed: $($_.ErrorDetails.Message)" }
    } else { Ok "bot $TestBot already exists (kept as it is)" }
    $tb = (Get-Rows (Invoke-RestMethod "$Api/bots" -Headers $h)) | Where-Object { $_.bot_id -eq $TestBot }
    $why = Testbot-RowProblem $tb
    if ($why) { Die "the existing $TestBot is not the test bot's configuration ($why); nothing was enabled" }

    Say "4/5 enable"
    Invoke-RestMethod "$Api/bots/$TestBot/enable" -Method Post -Headers $h | Out-Null
    $all = Get-Rows (Invoke-RestMethod "$Api/bots" -Headers $h)
    $tb = $all | Where-Object { $_.bot_id -eq $TestBot }
    if ("$($tb.enabled)" -notin @("1", "True", "true")) { Die "the test bot is not enabled after enable" }
    Ok "bot ${TestBot}: enabled, $($tb.strategy_id) $($tb.strategy_version) $($tb.symbol) $($tb.timeframe) $($tb.environment)"

    Say "5/5 Dewako ETH 1.0 untouched, and the ledger"
    $eth1 = $all | Where-Object { $_.bot_id -eq $BotId }
    if ((Bot-Fingerprint $eth1) -ne (Bot-Fingerprint $eth0)) {
        Invoke-RestMethod "$Api/bots/$TestBot/disable" -Method Post -Headers $h | Out-Null
        Die "the $BotId bot row changed during testbot start; the test bot was disabled again. Before: $(Bot-Fingerprint $eth0) After: $(Bot-Fingerprint $eth1)"
    }
    Ok "$BotId unchanged"
    Ledger
    Write-Host "Expect a round trip about every 2 hours (entry on even UTC hours, exit an hour later). Run for 3-4 days at most, then:"
    Write-Host "  .\dewako_paper.ps1 -Action testbot -Step stop      (its fees count against the shared 10% drawdown limit)"
    exit 0
}

# ------------------------------------------------------------------------------------------------------------- run
# Decision matching (read-only): every logged bot decision against the backtest code on the same Binance candles.
# Read-only system and engine checks before the 30-day baseline (owner-approved 9 Dec 2026). Non-zero exit when a critical check fails.
if ($Action -eq "preflight") {
    $pf = Run-Preflight
    Show-Preflight $pf
    if ($pf.exit) { Write-Host "preflight: FAILED (critical checks above); fix them, then run it again" -ForegroundColor Red }
    else { Write-Host "preflight: passed (warnings, if any, are listed above)" -ForegroundColor Green }
    exit $pf.exit
}
if ($Action -eq "verify") {
    & $Py (Join-Path $Repo "scripts\verify_decisions.py") --logs $Logs --bot $BotId
    exit $LASTEXITCODE
}
if ($Action -eq "run") {
    $s = Load-Secrets; Set-AppEnv $s
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    # one log file per start (never overwritten, plain UTF-8, no PowerShell error wrapping); runs.log records every start and exit
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $log = Join-Path $Logs "engine-$stamp.log"
    Set-Location (Join-Path $Repo "backend")
    $p = Start-Process -FilePath $Py -ArgumentList @("-m", "uvicorn", "dewako.api.main:app", "--host", "127.0.0.1", "--port", "8000") `
         -NoNewWindow -PassThru -RedirectStandardError $log -RedirectStandardOutput (Join-Path $Logs "engine-$stamp.out.log")
    $null = $p.Handle                     # keep the handle, or ExitCode is empty after the process ends (.NET Process quirk)
    Add-Content (Join-Path $Logs "runs.log") "$(Get-Date -Format s) start pid $($p.Id) log engine-$stamp.log"
    $p.WaitForExit()
    Add-Content (Join-Path $Logs "runs.log") "$(Get-Date -Format s) exit pid $($p.Id) code $($p.ExitCode)"
    exit $p.ExitCode
}

# ------------------------------------------------------------------------------------------------------------- watchdog
if ($Action -eq "watchdog") {
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    $procs = Engine-Procs
    $state = "$((Get-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue).State)"
    $age = Current-Decision-Age
    $d = Watchdog-Decision (Api-Up) $procs.Count $state $age
    $line = "$(Get-Date -Format s) $d (engine processes: $($procs.Count), task: $state, last bot decision: $age min ago)"
    if ($d -eq "restart-stuck") { Stop-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue; Start-Sleep 2 }
    if ($d -eq "restart-stale") { $line = "ALERT $($line): no bot decision for over $StaleMinutes min, engine stopped"; Stop-Engine; Start-Sleep 3 }
    if ($d -like "restart*") { Start-ScheduledTask -TaskName $Task; $line += " -> task started" }
    Add-Content (Join-Path $Logs "watchdog.log") $line
    exit 0
}

# ------------------------------------------------------------------------------------------------------------- selftest
if ($Action -eq "selftest") {
    $fail = 0
    function Check($name, $got, $want) {
        if ("$got" -eq "$want") { Write-Host "ok    $name" } else { Write-Host "FAIL  $name : got '$got', expected '$want'"; $script:fail++ }
    }
    Write-Host "PowerShell $($PSVersionTable.PSVersion) ($($PSVersionTable.PSEdition))"
    foreach ($f in @($PSCommandPath, (Join-Path $PSScriptRoot "dewako_investigate.ps1"))) {
        $errs = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$null, [ref]$errs)
        Check "parses: $(Split-Path $f -Leaf)" @($errs).Count 0
    }
    foreach ($case in @(@('[]', 0), @('[{"id":1}]', 1), @('[{"id":1},{"id":2}]', 2))) {
        Check "Get-Rows of $($case[0])" (Get-Rows (ConvertFrom-Json $case[0])).Count $case[1]
        $v = ConvertFrom-Json $case[0]
        Check "Get-Rows of a stored $($case[0])" (Get-Rows $v).Count $case[1]
    }
    Check "Get-Rows of null" (Get-Rows $null).Count 0
    if ($PSVersionTable.PSVersion.Major -le 5) {    # the bug D1 fixed must reproduce here, or this test would prove nothing
        Check "Windows PowerShell 5.1 reproduces the old miscount" @(ConvertFrom-Json '[]').Count 1
    } else {
        Write-Host "info  PowerShell 7 enumerates arrays itself; the old expression counts $(@(ConvertFrom-Json '[]').Count) here"
    }
    if ($TestUrl) {                                   # the real cmdlet over HTTP, as status uses it
        foreach ($n in 0, 1, 2) { Check "Invoke-RestMethod rows$n.json" (Get-Rows (Invoke-RestMethod "$TestUrl/rows$n.json")).Count $n }
    } else { Write-Host "FAIL  -TestUrl not given: the Invoke-RestMethod checks did not run"; $fail++ }
    Check "counts agree" (Compare-Counts 0 0 500) ""
    Check "counts disagree" (Compare-Counts 1 0 500) "MISMATCH: the API lists 1, the database has 0"
    Check "count above the API cap" (Compare-Counts 500 731 500) ""
    Check "count above the API cap, short" (Compare-Counts 499 731 500) "MISMATCH: the API lists 499, the database has 731 (the API shows the latest 500)"
    Check "watchdog: answering" (Watchdog-Decision $true 1 "Running") "alive"
    Check "watchdog: process present, not answering" (Watchdog-Decision $false 1 "Running") "wait"
    Check "watchdog: no process, task ended" (Watchdog-Decision $false 0 "Ready") "restart"
    Check "watchdog: no process, task still running" (Watchdog-Decision $false 0 "Running") "restart-stuck"
    Check "watchdog: no process, task missing" (Watchdog-Decision $false 0 "") "restart"
    Check "watchdog: answering, decided 30 min ago" (Watchdog-Decision $true 2 "Running" 30) "alive"
    Check "watchdog: answering, no decision for 256 min (the 27 Nov freeze)" (Watchdog-Decision $true 2 "Running" 256) "restart-stale"
    Check "watchdog: hung, no decision for 300 min" (Watchdog-Decision $false 2 "Running" 300) "restart-stale"
    Check "watchdog: hung, decided 10 min ago" (Watchdog-Decision $false 2 "Running" 10) "wait"
    Check "watchdog: decision age unknown" (Watchdog-Decision $true 2 "Running" -1) "alive"
    Check "watchdog: no process, old decision" (Watchdog-Decision $false 0 "Ready" 999) "restart"
    $now = [datetime]"2026-11-28 15:00:00"; $start = [datetime]"2026-11-25 00:23:03"
    $sample = @("2026-11-27 20:00:18,259 INFO dewako.bots: bot dewako-eth-paper bar 2026-11-27T12:00:00+00:00: NO_SIGNAL (no setup)",
                "2026-11-27 21:53:55,428 ERROR dewako.workers: worker audit_integrity failed (OperationalError), consecutive failures 1")
    Check "decision age from the newest bot line" (Decision-Age $sample $start $now) 1139.7
    Check "decision age of a fresh engine with no bot line yet" (Decision-Age @("2026-11-28 14:50:00,000 INFO dewako.app: up") ([datetime]"2026-11-28 14:50:00") $now) 10
    Check "decision age with no log" (Decision-Age @() ([datetime]::MinValue) $now) -1
    $lim0 = '{"max_consecutive_losses":4,"cooldown_minutes":30,"risk_per_trade_pct":0.5,"paper_bot_overrides":{}}' | ConvertFrom-Json
    $lim1 = Testbot-Limits $lim0
    Check "testbot: override set" (Testbot-OverrideOk $lim1) $true
    Check "testbot: override absent before" (Testbot-OverrideOk $lim0) $false
    Check "testbot: other limits kept" (Limits-WithoutOverrides $lim1) (Limits-WithoutOverrides $lim0)
    Check "testbot: input not modified" ($lim0.paper_bot_overrides.PSObject.Properties.Name -join ",") ""
    $limO = '{"max_consecutive_losses":4,"paper_bot_overrides":{"other":{"max_consecutive_losses":9,"cooldown_minutes":5}}}' | ConvertFrom-Json
    Check "testbot: another bot's override kept" (Testbot-Limits $limO).paper_bot_overrides.other.max_consecutive_losses 9
    Check "testbot: engine without overrides fails closed" ($null -eq (Testbot-Limits ('{"max_consecutive_losses":4}' | ConvertFrom-Json))) $true
    $chg = '{"max_consecutive_losses":5,"cooldown_minutes":30,"risk_per_trade_pct":0.5,"paper_bot_overrides":{}}' | ConvertFrom-Json
    Check "testbot: a changed limit is detected" ((Limits-WithoutOverrides $chg) -eq (Limits-WithoutOverrides $lim0)) $false
    $row = '{"bot_id":"plumbing-test","strategy_id":"Plumbing Test","strategy_version":"0.1","symbol":"ETH/USDT","timeframe":"1h","environment":"PAPER","enabled":1}' | ConvertFrom-Json
    Check "testbot: correct row" (Testbot-RowProblem $row) ""
    $row.timeframe = "4h"
    Check "testbot: wrong timeframe found" (Testbot-RowProblem $row) "timeframe is '4h', expected '1h'"
    Check "testbot: missing bot" (Testbot-RowProblem $null) "the bot does not exist"
    $pc = @("Power Setting GUID: 29f6c1db (Sleep after)", "  Minimum Possible Setting: 0x00000000", "  Maximum Possible Setting: 0xffffffff",
            "  Possible Settings increment: 0x00000001", "Current AC Power Setting Index: 0x00000708", "Current DC Power Setting Index: 0x00000384")
    Check "preflight: powercfg AC value read" (Powercfg-AcSeconds $pc) 1800
    $pc[4] = "Aktueller Index der Wechselstromeinstellung: 0x00000000"
    Check "preflight: powercfg AC never, any language" (Powercfg-AcSeconds $pc) 0
    Check "preflight: powercfg unreadable" (Powercfg-AcSeconds @("nothing")) -1
    Check "preflight: sleep 30 min is FAIL" (Timeout-Verdict "sleep" 1800 "x").status "FAIL"
    Check "preflight: sleep never is PASS" (Timeout-Verdict "sleep" 0 "x").status "PASS"
    Check "preflight: sleep unreadable is WARNING" (Timeout-Verdict "sleep" -1 "x").status "WARNING"
    Check "preflight: on battery is FAIL" (Battery-Verdict @(1)).status "FAIL"
    Check "preflight: charging is PASS" (Battery-Verdict @(6)).status "PASS"
    Check "preflight: no battery is PASS" (Battery-Verdict @()).status "PASS"
    Check "preflight: two batteries, one discharging is FAIL" (Battery-Verdict @(2, 1)).status "FAIL"
    Check "preflight: unclear battery is WARNING" (Battery-Verdict @(11)).status "WARNING"
    $n = [datetime]"2026-12-09T14:00:00"
    Check "preflight: no update pause is WARNING" (Pause-Verdict "" $n).status "WARNING"
    Check "preflight: pause of 20 days is WARNING" (Pause-Verdict "2026-12-29T14:00:00Z" $n).status "WARNING"
    Check "preflight: pause of 34 days is PASS" (Pause-Verdict "2027-01-12T14:00:00Z" $n).status "PASS"
    Check "preflight: ended pause is WARNING" (Pause-Verdict "2026-12-01T00:00:00Z" $n).status "WARNING"
    Check "preflight: 0.5 GB disk is FAIL" (Disk-Verdict 0.5).status "FAIL"
    Check "preflight: 3 GB disk is WARNING" (Disk-Verdict 3).status "WARNING"
    Check "preflight: 50 GB disk is PASS" (Disk-Verdict 50).status "PASS"
    Check "preflight: stale decision is FAIL" (Decision-Verdict 300).status "FAIL"
    Check "preflight: no decision is FAIL" (Decision-Verdict -1).status "FAIL"
    Check "preflight: recent decision is PASS" (Decision-Verdict 30).status "PASS"
    Check "preflight: warnings alone exit 0" (Preflight-ExitCode @((Pf "a" "PASS" ""), (Pf "b" "WARNING" ""))) 0
    Check "preflight: one FAIL exits 1" (Preflight-ExitCode @((Pf "a" "PASS" ""), (Pf "b" "FAIL" ""))) 1
    $src = Get-Content $PSCommandPath -Raw
    # Read-only proof from the parsed code, not its text (remediation advice may name setting commands, the probes must not run them):
    # every command Run-Preflight runs is a reader, or one of the three it needs for its own report (New-Item, New-Object, Set-Content).
    $tree = [System.Management.Automation.Language.Parser]::ParseFile($PSCommandPath, [ref]$null, [ref]$null)
    $fn = $tree.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq "Run-Preflight" }, $true)
    $ran = @($fn.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true))
    $bad = @($ran | Where-Object {
        $nm = "" + $_.GetCommandName()
        (($nm -match '^(Set|New|Remove|Stop|Start|Restart|Rename|Move|Clear|Disable|Enable|Register|Unregister|Suspend|Resume)-') -and ($nm -notin @("New-Item", "New-Object", "Set-Content"))) -or
        ($nm -in @("reg", "reg.exe", "bcdedit", "sc", "sc.exe", "shutdown", "net")) -or
        (($nm -eq "powercfg") -and ($_.CommandElements[1].Extent.Text -ne "/q"))
    } | ForEach-Object { $_.Extent.Text })
    Check "preflight runs commands (found)" ($ran.Count -gt 5) $true
    Check "preflight is read-only: no setting-changing command run" ($bad -join " | ") ""
    $b0 = $src.IndexOf('if ($Step -eq "baseline")')
    $bl = $src.Substring($b0, $src.IndexOf('"--write-baseline"', $b0) - $b0)
    Check "baseline runs preflight first and stops on FAIL" ($bl.Contains("Run-Preflight") -and ($bl -match 'if \(\$pf\.exit\) \{ Die')) $true
    if ($TestTasks) {
        $tn = "Dewako Selftest Watchdog"
        try {
            Register-Watchdog $tn $PSCommandPath "C:\nowhere"
            $t = Get-ScheduledTask -TaskName $tn
            Check "watchdog task registered and enabled" "$($t.State)" "Ready"
            Check "watchdog repeats every 5 minutes" $t.Triggers[0].Repetition.Interval "PT5M"
            Check "watchdog repeats indefinitely" "$($t.Triggers[0].Repetition.Duration)" ""
            Check "watchdog runs this script's watchdog action" ($t.Actions[0].Arguments -like "*-Action watchdog*") $true
            Check "watchdog cannot pile up" "$($t.Settings.MultipleInstances)" "IgnoreNew"
        } catch { Write-Host "FAIL  watchdog task registration: $($_.Exception.Message)"; $fail++ }
        finally { Unregister-ScheduledTask -TaskName $tn -Confirm:$false -ErrorAction SilentlyContinue }
    }
    if ($fail) { Write-Host "selftest: $fail check(s) FAILED"; exit 1 }
    Write-Host "selftest: all checks passed"; exit 0
}

# ------------------------------------------------------------------------------------------------------------- stop
if ($Action -eq "stop") {
    Disable-ScheduledTask -TaskName $Watch -ErrorAction SilentlyContinue | Out-Null      # or it would start the app again within 5 minutes
    Stop-Engine
    Ok "stopped; the watchdog is disabled (both tasks stay registered; -Action setup starts and re-enables them)"
    exit 0
}

# ------------------------------------------------------------------------------------------------------------- status
if ($Action -eq "status") {
    $s = Load-Secrets
    if (-not (Api-Up)) {
        Write-Host "NOT RUNNING: the app is not answering on $Api" -ForegroundColor Red
        Write-Host "  engine processes: $((Engine-Procs).Count); task '$Task': $((Get-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue).State); watchdog: $((Get-ScheduledTask -TaskName $Watch -ErrorAction SilentlyContinue).State)"
        foreach ($f in "runs.log", "watchdog.log") {
            $fp = Join-Path $Logs $f
            if (Test-Path $fp) { Write-Host "  last lines of ${f}:"; Get-Content $fp -Tail 3 | ForEach-Object { Write-Host "    $_" } }
        }
        exit 1
    }
    $h = Login $s
    $ready = try { Invoke-RestMethod "$Api/health" } catch { $_.ErrorDetails.Message | ConvertFrom-Json }
    Ok "health: $($ready.status) ($($ready.state))"
    try {
        $d0 = Invoke-RestMethod "$Api/health/detailed" -Headers $h
        $bad = @($d0.startup.steps | Where-Object { -not $_.ok } | ForEach-Object { $_.name })
        if ($bad.Count -eq 0) { Ok "startup: $($d0.startup.status), every step ok; live trading: $($d0.live_trading)" }
        else { Warn "startup: $($d0.startup.status); not ok: $($bad -join ', ') (trading_configuration = no orders can be placed)" }
    } catch { Warn "could not read the startup report: $_" }
    $bot = (Invoke-RestMethod "$Api/bots" -Headers $h) | Where-Object { $_.bot_id -eq $BotId }
    if ($bot) { Ok "bot ${BotId}: enabled=$($bot.enabled) $($bot.strategy_id) $($bot.strategy_version) $($bot.symbol) $($bot.timeframe) $($bot.environment)" } else { Warn "bot $BotId not found" }
    $pos = Get-Rows (Invoke-RestMethod "$Api/positions" -Headers $h)
    $ord = Get-Rows (Invoke-RestMethod "$Api/orders?limit=500" -Headers $h)
    $dbc = Db-Counts
    $dbp = if ($dbc) { $dbc.positions } else { "?" }; $dbo = if ($dbc) { $dbc.orders } else { "?" }
    Write-Host ("positions: {0} (open {1}); database: {2}" -f $pos.Count, @($pos | Where-Object { $_.status -ne "CLOSED" }).Count, $dbp)
    if ($pos.Count) { $pos | Select-Object -First 5 id, symbol, side, quantity, average_price, status | Format-Table -AutoSize | Out-String | Write-Host }
    Write-Host ("orders: {0}; database: {1}" -f $ord.Count, $dbo)
    if ($dbc) {
        foreach ($m in @((Compare-Counts $pos.Count $dbc.positions 500), (Compare-Counts $ord.Count $dbc.orders 500))) { if ($m) { Warn $m } }
    } else { Warn "could not read the database counts (read-only query failed)" }
    $age = Current-Decision-Age
    if ($age -gt $StaleMinutes) { Warn "last bot decision $age min ago (over $StaleMinutes): the engine is not deciding; the watchdog will restart it" }
    elseif ($age -ge 0) { Ok "last bot decision $age min ago" }
    $w = Join-Path $Logs "watchdog.log"
    if (Test-Path $w) { Write-Host "watchdog: $(Get-Content $w -Tail 1)" } else { Warn "watchdog has not written anything yet" }
    try { $d = Invoke-RestMethod "$Api/health/detailed" -Headers $h; $d | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $State "last-health.json"); Write-Host "full health report: $State\last-health.json" } catch { Warn "detailed health not readable: $_" }
    exit 0
}

# ------------------------------------------------------------------------------------------------------------- setup
Say "1/8 checking git and Python"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Die "git is not installed. Install it from https://git-scm.com/download/win, reopen PowerShell, run this again." }
$base = $null
foreach ($v in @("3.13", "3.12")) {
    try { $p = Native { & py "-$v" -c "import sys; print(sys.executable)" 2>$null }; if ($LASTEXITCODE -eq 0 -and $p) { $base = "$p".Trim(); break } } catch {}
}
if (-not $base) {
    try { $ver = Native { & python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null }; if ("$ver".Trim() -in @("3.12", "3.13")) { $base = ("" + (Native { & python -c "import sys; print(sys.executable)" })).Trim() } } catch {}
}
if (-not $base) { Die "Python 3.13 (or 3.12) is needed. Install 3.13 from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH'), then run this again." }
Ok "git found; Python: $base"

Say "2/8 syncing the repo into $Repo"
New-Item -ItemType Directory -Force -Path $Root | Out-Null
if (Test-Path (Join-Path $Repo ".git")) {
    Push-Location $Repo
    $dirty = Native { git status --porcelain }
    if ($dirty) { Pop-Location; Die "the repo at $Repo has local changes; not touching it. Commit or remove them first:`n$dirty" }
    Native { git fetch --quiet origin; git checkout --quiet main; git merge --ff-only --quiet origin/main }
    if ($LASTEXITCODE -ne 0) { Pop-Location; Die "could not fast-forward main" }
    Pop-Location
} elseif (Test-Path $Repo) {
    Die "$Repo exists but is not a git clone; move it away and run this again"
} else {
    Native { git clone --quiet https://github.com/dewako/dewako-ai-trading-engine2.git $Repo }
    if ($LASTEXITCODE -ne 0) { Die "git clone failed" }
}
$sha = ("" + (Native { git -C $Repo rev-parse --short HEAD })).Trim()
Ok "repo at main $sha"

Say "3/8 Python environment (the versions CI tests)"
$wasRunning = Api-Up
if ($wasRunning) { & $PSCommandPath -Action stop -Root $Root | Out-Null; Start-Sleep 3 }
if (-not (Test-Path $Py)) { Native { & $base -m venv $Venv }; if ($LASTEXITCODE -ne 0) { Die "could not create the virtualenv" } }
Native { & $Py -m pip install --quiet --disable-pip-version-check -r (Join-Path $Repo "backend\requirements.txt") -c (Join-Path $Repo "backend\constraints-test.txt") }
if ($LASTEXITCODE -ne 0) { Die "pip install failed (see above)" }
Ok "dependencies installed"

Say "4/8 state folder (outside the repo): $State"
$s = Load-Secrets
New-Item -ItemType Directory -Force -Path (Join-Path $State "logs") | Out-Null
Ok "secrets in $Secrets (bootstrap token and the admin password; keep this file private)"

Say "5/8 verifying live market data on this PC (ETH/USDT 4h, 1,210 candles needed)"
Set-AppEnv $s
Push-Location (Join-Path $Repo "backend")
$feed = Native { & $Py -c @"
import asyncio
from dewako.market_data.hub import MarketDataHub
from dewako.market_data.binance_public import BinancePublicProvider
from dewako.market_data.bybit_public import BybitPublicProvider
from dewako.market_data.okx_public import OKXPublicProvider
from dewako.runtime.market_feed import make_state_provider, FEED_HISTORY
async def main():
    st = await make_state_provider(MarketDataHub([BinancePublicProvider(), BybitPublicProvider(), OKXPublicProvider()]))('ETH/USDT', '4h')
    print(len(st.candles), FEED_HISTORY, st.candles[0].t, st.candles[-1].t, st.candles[-1].c)
asyncio.run(main())
"@ 2>&1 }
Pop-Location
if ($LASTEXITCODE -ne 0) { Die "could not load live candles (is the internet reachable? Binance blocked here?):`n$feed" }
$parts = ("" + ($feed | Select-Object -Last 1)).Trim().Split(" ")
if ([int]$parts[0] -lt 1200) { Die "only $($parts[0]) candles came back; the strategy needs 1,200" }
Ok "live feed: $($parts[0]) candles of ETH/USDT 4h, last close $($parts[-1])"

Say "6/8 scheduled tasks '$Task' (starts at logon) and '$Watch' (every 5 minutes)"
$Self = Join-Path $Root "dewako_paper.ps1"                          # the task runs this copy, so deleting the download breaks nothing
if ($PSCommandPath -ne $Self) { Copy-Item -Path $PSCommandPath -Destination $Self -Force }
$taskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Self`" -Action run -Root `"$Root`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set     = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
           -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $Task -Action $taskAction -Trigger $trigger -Settings $set -Description "Dewako ETH 1.0 paper run (paper money only)" -Force | Out-Null
Start-ScheduledTask -TaskName $Task
Register-Watchdog $Watch $Self $Root
$deadline = (Get-Date).AddSeconds(90)
while (-not (Api-Up) -and (Get-Date) -lt $deadline) { Start-Sleep 2 }
if (-not (Api-Up)) { Die "the app did not start within 90 s. Logs: $Logs (runs.log names the engine log)" }
Ok "app running on $Api; watchdog registered"

Say "7/8 admin user and the paper bot"
$bb = @{ username = $s.admin_user; password = $s.admin_password } | ConvertTo-Json
try { Invoke-RestMethod "$Api/auth/bootstrap" -Method Post -ContentType "application/json" -Headers @{ "X-Bootstrap-Token" = $s.bootstrap_token } -Body $bb | Out-Null; Ok "admin '$($s.admin_user)' created" }
catch { if ($_.Exception.Response.StatusCode.value__ -eq 409) { Ok "admin already exists" } else { Die "bootstrap failed: $($_.ErrorDetails.Message)" } }
$h = Login $s
$botBody = @{ bot_id = $BotId; strategy = "Dewako ETH"; version = "1.0"; symbol = "ETH/USDT"; timeframe = "4h"; exchange = "paper"; environment = "PAPER" } | ConvertTo-Json
try { Invoke-RestMethod "$Api/bots" -Method Post -ContentType "application/json" -Headers $h -Body $botBody | Out-Null; Ok "bot $BotId created" }
catch { if ($_.Exception.Response.StatusCode.value__ -eq 409 -and "$($_.ErrorDetails.Message)" -like "*already exists*") { Ok "bot $BotId already exists" } else { Die "bot creation failed: $($_.ErrorDetails.Message)" } }
Invoke-RestMethod "$Api/bots/$BotId/enable" -Method Post -Headers $h | Out-Null
Ok "bot $BotId enabled"

Say "8/8 power settings and final check"
Native { powercfg /change standby-timeout-ac 0 | Out-Null; powercfg /change hibernate-timeout-ac 0 | Out-Null }
if ($LASTEXITCODE -eq 0) { Ok "sleep and hibernate disabled on AC power (the screen may still turn off; that is fine)" }
else { Warn "could not change the power settings; set Settings > System > Power > 'When plugged in, put my device to sleep after' = Never" }
Start-Sleep 20
& $Self -Action status -Root $Root
Write-Host ""
Ok "Dewako ETH 1.0 is paper trading on this PC from main $sha. Paper money only; live trading is locked."
Write-Host "Check any time:  powershell -ExecutionPolicy Bypass -File `"$Self`" -Action status"
