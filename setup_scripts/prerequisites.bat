@echo off
rem Sets up everything needed before the pipeline can run (Windows).
rem Same steps as prerequisites.sh:
rem   1. Check Docker and Docker Compose are installed and running.
rem   2. Optionally log in to GHCR.
rem   3. Create or complete .env from .env.example, prompting for values.
rem   4. Store the Snowflake programmatic access token in .\snowflake.token.
rem   5. Create the logs\ and reports\ folders.
rem Safe to re-run: existing .env values and the token are kept unless you choose to replace them.
rem Hidden input and file writes go through PowerShell, which ships with Windows,
rem so passwords containing characters that cmd treats as special are handled safely.

setlocal DisableDelayedExpansion

for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "ENVFILE=%ROOT%\.env"
set "EXAMPLE=%ROOT%\.env.example"
set "TOKENFILE=%ROOT%\snowflake.token"

echo == ReFuels prerequisites ==
echo Project root: %ROOT%
echo.

rem --- 1. Docker ---------------------------------------------------------------
echo [1/5] Checking Docker...
where docker >nul 2>&1
if errorlevel 1 (
    echo Docker is not installed. Install Docker Desktop from https://docs.docker.com/get-docker/ and re-run this script.
    exit /b 1
)
set /a DOCKER_ATTEMPT=0
:wait_docker
docker info >nul 2>&1
if not errorlevel 1 goto docker_running
set /a DOCKER_ATTEMPT+=1
if %DOCKER_ATTEMPT% GTR 3 (
    echo Docker is still not running after 3 retries. Aborting.
    exit /b 1
)
set /p "_=Docker is installed but not running. Start Docker Desktop, then press Enter to retry (Ctrl+C to abort)..."
goto wait_docker
:docker_running
docker compose version >nul 2>&1
if errorlevel 1 (
    echo Docker Compose v2 ^('docker compose'^) is not available. Update Docker Desktop and re-run.
    exit /b 1
)
echo Docker and Docker Compose are ready.
echo.

rem --- 2. GHCR login -----------------------------------------------------------
echo [2/5] GitHub Container Registry (ghcr.io)
choice /c YN /m "Log in to ghcr.io now? (needed once per machine to pull the runtime image)"
if errorlevel 2 goto after_login
set /p "GHU=GitHub username: "
powershell -NoProfile -Command "if ([Console]::IsInputRedirected) { $s = [Console]::In.ReadLine(); if ($null -eq $s) { Write-Host '  No input available. Aborting.'; exit 1 } } else { $s = Read-Host -AsSecureString 'GitHub token with read:packages (hidden)' }; if ($s -is [Security.SecureString]) { $t = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) } else { $t = [string]$s }; $t | docker login ghcr.io -u $env:GHU --password-stdin; exit $LASTEXITCODE"
if errorlevel 1 (
    echo GHCR login failed. Re-run this script to try again.
    exit /b 1
)
:after_login
echo.

rem --- 3. .env -----------------------------------------------------------------
echo [3/5] Environment file (.env)
if not exist "%EXAMPLE%" (
    echo Missing %EXAMPLE%
    exit /b 1
)
if not exist "%ENVFILE%" (
    type nul > "%ENVFILE%"
    goto fill_env
)
choice /c YN /m ".env already exists. Recreate it from scratch? (N = keep values, only fill in missing ones)"
if errorlevel 2 goto fill_env
copy /y "%ENVFILE%" "%ENVFILE%.bak" >nul
echo Old file backed up to .env.bak
type nul > "%ENVFILE%"

:fill_env
set "FAILED="
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%EXAMPLE%") do call :prompt_key "%%A" "%%B"
if defined FAILED (
    echo Failed to write .env
    exit /b 1
)
echo .env is complete.
findstr /b /c:"SNOWFLAKE_PASSWORD=" "%ENVFILE%" >nul 2>&1
if not errorlevel 1 echo   Warning: .env still contains SNOWFLAKE_PASSWORD. It is no longer used; remove it.
echo.

rem --- 4. Snowflake programmatic access token ----------------------------------
echo [4/5] Snowflake programmatic access token
if exist "%TOKENFILE%\" (
    echo snowflake.token is a directory ^(Docker creates one when the file is missing at mount time^). Delete it and re-run.
    exit /b 1
)
set "HAVE_TOKEN="
if exist "%TOKENFILE%" for %%F in ("%TOKENFILE%") do if %%~zF GTR 0 set "HAVE_TOKEN=1"
if not defined HAVE_TOKEN goto ask_token
choice /c YN /m "snowflake.token already exists. Replace it? (e.g. the token expired)"
if errorlevel 2 (
    echo Keeping the existing token.
    goto after_token
)
:ask_token
echo Generate a token in Snowsight: your profile ^> Settings ^> Authentication ^> Programmatic access tokens.
powershell -NoProfile -Command "$n = 0; $t = ''; while (-not $t) { $n++; if ($n -gt 3) { Write-Host '  No token after 3 attempts. Aborting.'; exit 1 }; if ([Console]::IsInputRedirected) { $s = [Console]::In.ReadLine(); if ($null -eq $s) { Write-Host '  No input available. Aborting.'; exit 1 } } else { $s = Read-Host -AsSecureString '  Snowflake programmatic access token (hidden)' }; if ($s -is [Security.SecureString]) { $t = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) } else { $t = [string]$s }; if (-not $t) { Write-Host '  A token is required.' } }; [IO.File]::WriteAllText($env:TOKENFILE, $t); exit 0"
if errorlevel 1 exit /b 1
echo Token saved to snowflake.token (gitignored).
:after_token
echo.

rem --- 5. Host folders ---------------------------------------------------------
echo [5/5] Creating logs\ and reports\...
if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
if not exist "%ROOT%\reports" mkdir "%ROOT%\reports"
echo.

echo All prerequisites are in place.
echo Next: run the pipeline (see README, 'Usage').
endlocal
exit /b 0

rem ---------------------------------------------------------------------------
rem :prompt_key KEY DEFAULT
rem Keeps KEY if .env already has a value for it. Otherwise prompts (hidden for
rem PASSWORD/TOKEN/SECRET keys), drops any empty "KEY=" line and writes KEY=value
rem with LF line endings.
:prompt_key
if defined FAILED exit /b 0
set "PK=%~1"
set "PD=%~2"
powershell -NoProfile -Command "$f = $env:ENVFILE; $k = $env:PK; $d = $env:PD; $lines = @(Get-Content -LiteralPath $f -ErrorAction SilentlyContinue); if ($lines -match ('^' + $k + '=.+')) { Write-Host ('  ' + $k + ': already set, keeping it'); exit 0 }; $v = ''; $n = 0; while (-not $v) { $n++; if ($n -gt 3) { Write-Host ('  No value for ' + $k + ' after 3 attempts. Aborting.'); exit 1 }; if ($k -match 'PASSWORD|TOKEN|SECRET') { if ([Console]::IsInputRedirected) { $s = [Console]::In.ReadLine(); if ($null -eq $s) { Write-Host '  No input available. Aborting.'; exit 1 } } else { $s = Read-Host -AsSecureString ('  ' + $k + ' (hidden)') }; if ($s -is [Security.SecureString]) { $v = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) } else { $v = [string]$s } } elseif ($d) { $v = Read-Host ('  ' + $k + ' [' + $d + ']') } else { $v = Read-Host ('  ' + $k) }; if (-not $v) { $v = $d }; if (-not $v) { Write-Host '  A value is required.' } }; if ($v.Contains([string][char]36)) { Write-Host '  Warning: the value contains a dollar sign, which Docker Compose may interpolate.' }; $keep = @($lines | Where-Object { $_ -ne ($k + '=') }); $keep += ($k + '=' + $v); [IO.File]::WriteAllText($f, (($keep -join [string][char]10) + [string][char]10)); exit 0"
if errorlevel 1 set "FAILED=1"
exit /b 0
