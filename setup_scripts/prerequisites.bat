@echo off
rem Sets up and verifies everything needed before the pipeline can run (Windows).
rem Same steps as prerequisites.sh. Each step first tries what is already available
rem and only prompts when something is missing or a check fails:
rem   1. Docker engine running and Docker Compose v2 available.
rem   2. ghcr.io login with the classic token in .\ghcr.token (the GitHub user is looked up from the token).
rem      Without the file, a working token already stored by Docker is saved there; prompts only if none works.
rem   3. .env: keeps every existing value; prompts only for keys from .env.example that are missing or empty.
rem   4. Snowflake: authenticates with .\snowflake.token and the .env settings (SQL API query);
rem      prompts for a new token / account / role / warehouse only for what fails.
rem   5. Creates the logs\ and reports\ folders.
rem Safe to re-run at any time: with everything in place, it asks nothing and just verifies.
rem Exit code 0 = all steps passed, 1 = at least one failed.
rem
rem The logic is PowerShell (ships with Windows) embedded below this batch header:
rem it handles hidden input and values with characters cmd treats as special.

setlocal
set "SELF=%~f0"
for %%I in ("%~dp0..") do set "REFUELS_ROOT=%%~fI"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$c = [IO.File]::ReadAllText($env:SELF); $m = '#' + '__POWERSHELL__'; Invoke-Expression $c.Substring($c.IndexOf($m)); exit $LASTEXITCODE"
set "RC=%errorlevel%"
endlocal & exit /b %RC%

#__POWERSHELL__
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root        = $env:REFUELS_ROOT
$EnvFile     = Join-Path $Root '.env'
$ExampleFile = Join-Path $Root '.env.example'
$TokenFile   = Join-Path $Root 'snowflake.token'
$GhcrTokenFile = Join-Path $Root 'ghcr.token'
$Image       = if ($env:REFUELS_IMAGE) { $env:REFUELS_IMAGE } else { 'ghcr.io/leoukannen/refuelstask:latest' }
$MaxAttempts = 3
$script:Failures = 0
$TmpOut = Join-Path $env:TEMP ("refuels_prereq_{0}.txt" -f [guid]::NewGuid())

function Pass([string]$m) { Write-Host "  [PASS] $m" }
function Warn([string]$m) { Write-Host "  [WARN] $m" }
function Fail([string]$m) { Write-Host "  [FAIL] $m"; $script:Failures++ }
function Abort([string]$m) { Write-Host "  [FAIL] $m Aborting."; Remove-Item -LiteralPath $TmpOut -ErrorAction SilentlyContinue; exit 1 }

# Reads one line; hidden input when interactive. Never blocks forever on redirected input.
function Read-Line([string]$Prompt, [bool]$Hidden) {
    if ([Console]::IsInputRedirected) {
        Write-Host -NoNewline "$($Prompt): "
        $line = [Console]::In.ReadLine()
        if ($null -eq $line) { Abort 'No input available.' }
        Write-Host ''
        return $line
    }
    if ($Hidden) {
        $s = Read-Host -AsSecureString $Prompt
        return [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
    }
    return Read-Host $Prompt
}

# Prompts until non-empty, at most $MaxAttempts times. Enter accepts the default.
function Prompt-Value([string]$Label, [string]$Default = '', [bool]$Hidden = $false) {
    for ($i = 1; $i -le $MaxAttempts; $i++) {
        if ($Hidden)      { $v = Read-Line "  $Label (hidden)" $true }
        elseif ($Default) { $v = Read-Line "  $Label [$Default]" $false; if (-not $v) { $v = $Default } }
        else              { $v = Read-Line "  $Label" $false }
        if ($v) { return $v }
        Write-Host '  A value is required.'
    }
    Abort "No value for $Label after $MaxAttempts attempts."
}

function Is-SecretKey([string]$k) { return $k -match 'PASSWORD|TOKEN|SECRET' }

function Read-Lines([string]$path) {
    if (Test-Path -LiteralPath $path -PathType Leaf) { return @([IO.File]::ReadAllLines($path)) }
    return @()
}

function Env-Get([string]$Key, [string]$Path = $EnvFile) {
    foreach ($line in (Read-Lines $Path)) {
        if ($line.StartsWith("$Key=")) { return $line.Substring($Key.Length + 1).Trim() }
    }
    return ''
}

# Replaces the key's line in .env (or appends it). Writes UTF-8 without BOM, LF endings.
function Env-Set([string]$Key, [string]$Value) {
    $out = New-Object System.Collections.Generic.List[string]
    $found = $false
    foreach ($line in (Read-Lines $EnvFile)) {
        if ($line.StartsWith("$Key=")) {
            if (-not $found) { $out.Add("$Key=$Value") }
            $found = $true
        } else { $out.Add($line) }
    }
    if (-not $found) { $out.Add("$Key=$Value") }
    [IO.File]::WriteAllText($EnvFile, (($out -join "`n") + "`n"))
    if ($Value.Contains('$')) { Warn "$Key contains a dollar sign, which Docker Compose may interpolate." }
}

function Prompt-Env([string]$Key) {
    $default = Env-Get $Key
    if (-not $default) { $default = Env-Get $Key $ExampleFile }
    $hidden = Is-SecretKey $Key
    if ($hidden) { $default = '' }
    Env-Set $Key (Prompt-Value $Key $default $hidden)
}

function Save-Token {
    Write-Host '  Generate one in Snowsight: your profile > Settings > Authentication > Programmatic access tokens.'
    $t = Prompt-Value 'Snowflake programmatic access token' '' $true
    [IO.File]::WriteAllText($TokenFile, $t)
    Write-Host '  Token saved to snowflake.token (gitignored).'
}

# Runs a command through cmd so stdin can be closed (<nul) and output captured to $TmpOut.
function Run-Cmd([string]$CommandLine) {
    cmd /c "$CommandLine >`"$TmpOut`" 2>&1 <nul"
    return $LASTEXITCODE
}

Write-Host '== ReFuels prerequisites =='
Write-Host "Project root: $Root"
Write-Host ''

# --- 1. Docker ---------------------------------------------------------------
Write-Host '[1/5] Docker'
$DockerOk = $false
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail 'Docker is not installed. Install Docker Desktop from https://docs.docker.com/get-docker/ and re-run.'
} else {
    $running = (Run-Cmd 'docker info') -eq 0
    for ($i = 1; -not $running -and $i -le $MaxAttempts; $i++) {
        [void](Read-Line '  Docker is installed but not running. Start Docker Desktop, then press Enter to retry' $false)
        $running = (Run-Cmd 'docker info') -eq 0
    }
    if (-not $running) {
        Fail "Docker is still not running after $MaxAttempts retries."
    } else {
        Pass 'Docker engine is running.'
        if ((Run-Cmd 'docker compose version') -eq 0) { Pass 'Docker Compose v2 is available.'; $DockerOk = $true }
        else { Fail "Docker Compose v2 ('docker compose') is not available. Update Docker Desktop." }
    }
}
Write-Host ''

# --- 2. GHCR -----------------------------------------------------------------
Write-Host '[2/5] GitHub Container Registry (ghcr.io)'
if (-not $DockerOk) {
    Fail 'Skipped: Docker is not available.'
} else {
    # A login can be accepted and still be unable to pull: GHCR only honours classic tokens
    # (ghp_...) with read:packages. So "working" means: login accepted AND pulls not denied.
    function Get-PullState {   # ok | missing (not published yet) | denied | error
        if ((Run-Cmd "docker manifest inspect $Image") -eq 0) { return 'ok' }
        $err = [IO.File]::ReadAllText($TmpOut)
        if ($err -match 'denied|unauthorized|forbidden') { return 'denied' }
        if ($err -match 'manifest unknown|not found') { return 'missing' }
        return 'error'
    }
    $hint = 'GHCR needs a classic GitHub token (ghp_...) with read:packages; fine-grained tokens (github_pat_...) are not supported.'
    $script:ghcrUser = ''; $script:ghcrErr = ''; $pullState = 'error'

    # Token -> $true if it logs in and can pull. The GitHub user is looked up from the token.
    function Test-GhcrToken([string]$Token) {
        if ($Token.StartsWith('github_pat_')) { $script:ghcrErr = "it is a fine-grained token. $hint"; return $false }
        try {
            $me = Invoke-RestMethod -Uri 'https://api.github.com/user' -TimeoutSec 30 `
                -Headers @{ 'Authorization' = "Bearer $Token"; 'Accept' = 'application/vnd.github+json' }
            $script:ghcrUser = [string]$me.login
        } catch { $script:ghcrUser = '' }
        if (-not $script:ghcrUser) { $script:ghcrErr = 'GitHub did not accept the token (wrong or expired).'; return $false }
        # Not a PowerShell pipe: with a UTF-8 console it prepends a byte-order mark, which corrupts
        # the password. The process stdin writer takes the console input encoding, so that is set to
        # BOM-less UTF-8 while the process starts.
        $psi = New-Object Diagnostics.ProcessStartInfo 'docker', "login ghcr.io -u $($script:ghcrUser) --password-stdin"
        $psi.UseShellExecute = $false
        $psi.RedirectStandardInput = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
        $prevEnc = [Console]::InputEncoding
        try { [Console]::InputEncoding = New-Object Text.UTF8Encoding $false; $p = [Diagnostics.Process]::Start($psi) }
        finally { [Console]::InputEncoding = $prevEnc }
        $p.StandardInput.Write($Token); $p.StandardInput.Close()
        $errTask = $p.StandardError.ReadToEndAsync()
        $out = $p.StandardOutput.ReadToEnd() + $errTask.Result
        $p.WaitForExit()
        if ($p.ExitCode -ne 0) {
            $script:ghcrErr = 'docker login failed: ' + (($out.Trim() -split "`n") | Select-Object -Last 1); return $false
        }
        $script:pullState = Get-PullState
        if ($script:pullState -eq 'denied') {
            $script:ghcrErr = "logged in as $($script:ghcrUser), but pulling $Image is denied. The token needs read:packages and access to the repository."
            return $false
        }
        return $true
    }

    # The ghcr.io secret Docker's credential helper holds, if any.
    function Get-DockerStoredToken {
        $cfgDir = if ($env:DOCKER_CONFIG) { $env:DOCKER_CONFIG } else { Join-Path $env:USERPROFILE '.docker' }
        $cfg = Join-Path $cfgDir 'config.json'
        if (-not (Test-Path -LiteralPath $cfg -PathType Leaf)) { return '' }
        try { $store = [string](Get-Content -Raw -LiteralPath $cfg | ConvertFrom-Json).credsStore } catch { return '' }
        if (-not $store -or -not (Get-Command "docker-credential-$store" -ErrorAction SilentlyContinue)) { return '' }
        # The helper reads the server name from stdin and must get it without a newline,
        # which a PowerShell pipe would append, so it is fed from a file through cmd.
        $in = "$TmpOut.in"
        try {
            [IO.File]::WriteAllText($in, 'ghcr.io')
            cmd /c "docker-credential-$store get <`"$in`" >`"$TmpOut`" 2>nul"
            if ($LASTEXITCODE -ne 0) { return '' }
            return [string]([IO.File]::ReadAllText($TmpOut) | ConvertFrom-Json).Secret
        } catch { return '' }
        finally { Remove-Item -LiteralPath $in -ErrorAction SilentlyContinue; [IO.File]::WriteAllText($TmpOut, '') }
    }

    function Save-GhcrToken([string]$Token) { [IO.File]::WriteAllText($GhcrTokenFile, $Token) }

    $ghcrOk = $false
    if ((Test-Path -LiteralPath $GhcrTokenFile -PathType Leaf) -and ([IO.File]::ReadAllText($GhcrTokenFile)).Trim()) {
        if (Test-GhcrToken ([IO.File]::ReadAllText($GhcrTokenFile)).Trim()) {
            Pass "ghcr.token works (logged in to ghcr.io as $($script:ghcrUser))."
            $ghcrOk = $true
        } else {
            Write-Host "  ghcr.token does not work: $($script:ghcrErr)"
        }
    } else {
        $stored = Get-DockerStoredToken
        if ($stored -and (Test-GhcrToken $stored)) {
            Save-GhcrToken $stored
            Pass "Saved the working ghcr.io token from Docker's credential store to ghcr.token (user $($script:ghcrUser))."
            $ghcrOk = $true
        } elseif ($stored) {
            Write-Host "  No ghcr.token found, and the token Docker has stored does not work: $($script:ghcrErr)"
        } else {
            Write-Host "  No ghcr.token found. $hint"
        }
        $stored = $null
    }
    if (-not $ghcrOk) {
        for ($i = 1; $i -le $MaxAttempts; $i++) {
            $token = Prompt-Value 'GitHub classic token with read:packages' '' $true
            if (Test-GhcrToken $token) {
                Save-GhcrToken $token
                Pass "Token saved to ghcr.token (gitignored); logged in to ghcr.io as $($script:ghcrUser)."
                $ghcrOk = $true
                break
            }
            Write-Host "  That token does not work: $($script:ghcrErr)"
        }
        $token = $null
        if (-not $ghcrOk) { Fail "Could not get a working ghcr.io token after $MaxAttempts attempts." }
    }
    $pullState = $script:pullState
    if ($ghcrOk) {
        switch ($pullState) {
            'ok'      { Pass "Runtime image $Image is reachable." }
            'missing' { Warn "Runtime image $Image is not published yet (no release tag pushed)." }
            default   { Warn "Could not check runtime image $Image." }
        }
    }
}
Write-Host ''

# --- 3. .env -----------------------------------------------------------------
Write-Host '[3/5] Environment file (.env)'
if (-not (Test-Path -LiteralPath $ExampleFile -PathType Leaf)) {
    Fail "Missing $ExampleFile"
} else {
    if (-not (Test-Path -LiteralPath $EnvFile)) { [IO.File]::WriteAllText($EnvFile, '') }
    $kept = 0; $entered = 0
    foreach ($line in (Read-Lines $ExampleFile)) {
        $line = $line.Trim()
        if (-not $line -or $line.StartsWith('#') -or -not $line.Contains('=')) { continue }
        $key = $line.Substring(0, $line.IndexOf('='))
        if (Env-Get $key) { $kept++ } else { Prompt-Env $key; $entered++ }
    }
    Pass ".env is complete ($kept kept, $entered entered)."
    if ((Read-Lines $EnvFile) | Where-Object { $_.StartsWith('SNOWFLAKE_PASSWORD=') }) {
        Warn '.env still contains SNOWFLAKE_PASSWORD. It is no longer used; remove it.'
    }
}
Write-Host ''

# --- 4. Snowflake --------------------------------------------------------------
Write-Host '[4/5] Snowflake (programmatic access token)'

# Runs one statement through the SQL API. Returns @{ Status; Message; Row; Data; Host }. Status 0 = host unreachable.
function Invoke-SnowflakeCheck([string]$Statement = 'SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_WAREHOUSE()') {
    $account   = Env-Get 'SNOWFLAKE_ACCOUNT'
    $role      = Env-Get 'SNOWFLAKE_ROLE'
    $warehouse = Env-Get 'SNOWFLAKE_WAREHOUSE'
    # Account identifiers may use '_', which is not valid in hostnames.
    $sfHost = $account.ToLower().Replace('_', '-') + '.snowflakecomputing.com'
    $body = @{ statement = $Statement; timeout = 60 }
    if ($role)      { $body.role = $role }
    if ($warehouse) { $body.warehouse = $warehouse }
    $headers = @{
        'Authorization'                        = 'Bearer ' + ([IO.File]::ReadAllText($TokenFile)).Trim()
        'X-Snowflake-Authorization-Token-Type' = 'PROGRAMMATIC_ACCESS_TOKEN'
        'Accept'                               = 'application/json'
    }
    $result = @{ Status = 0; Message = ''; Row = ''; Data = @(); Host = $sfHost }
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Method Post -Uri "https://$sfHost/api/v2/statements" `
            -Headers $headers -ContentType 'application/json' -UserAgent 'refuels-prerequisites/1.0' `
            -Body ($body | ConvertTo-Json -Compress) -TimeoutSec 60 -ErrorAction Stop
        $result.Status = [int]$resp.StatusCode
        try { $result.Data = @(($resp.Content | ConvertFrom-Json).data); $result.Row = ($result.Data[0]) -join ', ' } catch { }
    } catch [System.Net.WebException] {
        $r = $_.Exception.Response
        if (-not $r) { $result.Message = $_.Exception.Message; return $result }
        $result.Status = [int]$r.StatusCode
        # Windows PowerShell 5.1 has already read the error body into ErrorDetails.
        try {
            $raw = if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $_.ErrorDetails.Message } else { (New-Object IO.StreamReader($r.GetResponseStream())).ReadToEnd() }
            $result.Message = ($raw | ConvertFrom-Json).message
        } catch { }
    } catch {
        $result.Message = $_.Exception.Message
    }
    return $result
}

if (-not (Env-Get 'SNOWFLAKE_ACCOUNT') -or -not (Env-Get 'SNOWFLAKE_USER')) {
    Fail 'SNOWFLAKE_ACCOUNT and SNOWFLAKE_USER must be set in .env (step 3).'
} else {
    if (Test-Path -LiteralPath $TokenFile -PathType Container) {
        # Docker creates a directory when the file is missing at mount time.
        if (@(Get-ChildItem -LiteralPath $TokenFile -Force).Count -eq 0) {
            Remove-Item -LiteralPath $TokenFile
            Write-Host '  Removed an empty snowflake.token directory left by a Docker mount.'
        } else {
            Abort 'snowflake.token is a non-empty directory. Delete it and re-run.'
        }
    }
    if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf) -or -not ([IO.File]::ReadAllText($TokenFile)).Trim()) {
        Write-Host '  No token found in snowflake.token.'
        Save-Token
    }

    $sfOk = $false
    for ($i = 1; $i -le $MaxAttempts; $i++) {
        $r = Invoke-SnowflakeCheck
        $suffix = if ($r.Message) { ": $($r.Message)" } else { '' }
        if ($r.Status -eq 200 -or $r.Status -eq 202) {
            $detail = if ($r.Row) { " (user, role, warehouse: $($r.Row))" } else { '' }
            Pass "Token authenticated against $($r.Host)$detail."
            $sfOk = $true
            break
        } elseif ($r.Status -eq 401 -or $r.Status -eq 403) {
            Write-Host "  Snowflake rejected the token (HTTP $($r.Status)$suffix)."
            Write-Host '  It may be wrong or expired, or the user may need a network policy.'
            if ($i -lt $MaxAttempts) { Save-Token }
        } elseif ($r.Status -eq 422) {
            Write-Host "  The token works, but the session settings were rejected (HTTP 422$suffix)."
            if ($i -lt $MaxAttempts) { Prompt-Env 'SNOWFLAKE_ROLE'; Prompt-Env 'SNOWFLAKE_WAREHOUSE' }
        } elseif ($r.Status -eq 0) {
            Write-Host "  Could not reach $($r.Host)$suffix"
            Write-Host '  Check the account identifier (orgname-accountname) and your network.'
            if ($i -lt $MaxAttempts) { Prompt-Env 'SNOWFLAKE_ACCOUNT' }
        } else {
            Write-Host "  Unexpected response from Snowflake (HTTP $($r.Status)$suffix)."
            break
        }
    }

    if ($sfOk) {
        # Drivers log in with the user's LOGIN_NAME, which can differ from its name (e.g. an
        # email address). Keep SNOWFLAKE_USER in sync with the token owner's login name.
        $actualUser = ''
        try { $actualUser = [string]$r.Data[0][0] } catch { }
        $configuredUser = Env-Get 'SNOWFLAKE_USER'
        $loginName = ''
        if ($actualUser -and -not $actualUser.Contains('"')) {
            $d = Invoke-SnowflakeCheck ('DESCRIBE USER "' + $actualUser + '"')
            if ($d.Status -eq 200) { foreach ($row in $d.Data) { if ($row[0] -eq 'LOGIN_NAME') { $loginName = [string]$row[1] } } }
        }
        if (-not $loginName) {
            Warn "Could not read the token owner's login name; SNOWFLAKE_USER left unchanged. It must be the LOGIN_NAME."
        } elseif ($loginName -ne $configuredUser) {   # -ne is case-insensitive
            Env-Set 'SNOWFLAKE_USER' $loginName
            Warn "SNOWFLAKE_USER did not match the token owner's login name. Updated .env."
        } else {
            Pass "SNOWFLAKE_USER matches the token owner's login name."
        }
    } else {
        Fail 'Could not authenticate to Snowflake. Fix the issue above and re-run.'
    }
}
Write-Host ''

# --- 5. Host folders ---------------------------------------------------------
Write-Host '[5/5] Host folders'
foreach ($d in 'logs', 'reports') { [void](New-Item -ItemType Directory -Force -Path (Join-Path $Root $d)) }
Pass 'logs\ and reports\ exist.'
Write-Host ''

# --- Summary -----------------------------------------------------------------
Remove-Item -LiteralPath $TmpOut -ErrorAction SilentlyContinue
if ($script:Failures -eq 0) {
    Write-Host 'All prerequisites are in place.'
    Write-Host "Next: run the pipeline (see README, 'Usage')."
    exit 0
}
Write-Host "$($script:Failures) step(s) failed (see above). Fix them and re-run setup_scripts\prerequisites.bat."
pause
exit 1
