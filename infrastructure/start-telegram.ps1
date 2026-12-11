[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$PgBin = '',
    [string]$StateDir = (Join-Path $env:LOCALAPPDATA 'ColorReality\Telegram'),
    [ValidateRange(1024, 65535)][int]$Port = 55435,
    [switch]$Check,
    [switch]$Diagnostics,
    [string]$SmartMaskDir = '',
    [string]$MiniAppUrl = ''
)

$ErrorActionPreference = 'Stop'
$backend = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\backend'))
$repo = [IO.Path]::GetDirectoryName($backend) + [IO.Path]::DirectorySeparatorChar
$StateDir = [IO.Path]::GetFullPath($StateDir)
if (($StateDir + [IO.Path]::DirectorySeparatorChar).StartsWith($repo, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Choose a private state directory outside the repository.'
}
$initdb = if ($PgBin) { Join-Path $PgBin 'initdb.exe' } else { 'initdb.exe' }
$pgctl = if ($PgBin) { Join-Path $PgBin 'pg_ctl.exe' } else { 'pg_ctl.exe' }
$null = Get-Command $Python, $initdb, $pgctl -CommandType Application
$version = & $pgctl --version
if ($LASTEXITCODE -ne 0 -or $version -notmatch '\b17\.\d+\b') {
    throw 'This launcher requires PostgreSQL 17 binaries.'
}
# Check the interpreter and dependencies without creating or changing the database.
& $Python -c 'import alembic, cv2, numpy, PIL, pillow_heif, psycopg, pydantic_settings'
if ($LASTEXITCODE -ne 0) { throw 'Install backend/requirements.txt into the selected Python environment.' }

$null = [IO.Directory]::CreateDirectory($StateDir)
$lock = [IO.File]::Open((Join-Path $StateDir 'launcher.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
$cluster = Join-Path $StateDir 'postgres'
$blobRoot = Join-Path $StateDir 'blobs'
$secretFile = Join-Path $StateDir 'database-password.xml'
$started = $false
$entered = $false
$exitCode = 0
$previous = @{}
$envKeys = @('POSTGRES_HOST', 'POSTGRES_PORT', 'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PASSWORD', 'BLOB_ROOT', 'SMART_MASK_DIR', 'MINI_APP_PUBLIC_URL')
foreach ($key in $envKeys) { $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }

try {
    $null = [IO.Directory]::CreateDirectory($blobRoot)
    $initialized = Test-Path -LiteralPath (Join-Path $cluster 'PG_VERSION') -PathType Leaf
    if ($initialized -and -not (Test-Path -LiteralPath $secretFile -PathType Leaf)) {
        throw 'The existing database is missing its local credential. Restore it before continuing.'
    }
    if (-not (Test-Path -LiteralPath $secretFile -PathType Leaf)) {
        $random = [byte[]]::new(48)
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($random) } finally { $rng.Dispose() }
        $password = [Convert]::ToBase64String($random)
        ConvertTo-SecureString $password -AsPlainText -Force | Export-Clixml -LiteralPath $secretFile
    } else {
        $secret = Import-Clixml -LiteralPath $secretFile
        $password = [Net.NetworkCredential]::new('', $secret).Password
    }

    if (-not $initialized) {
        $passwordFile = Join-Path $StateDir ('init-' + [Guid]::NewGuid().ToString('N'))
        try {
            [IO.File]::WriteAllText($passwordFile, $password + "`n", [Text.Encoding]::ASCII)
            & $initdb '-D' $cluster '-U' 'colorreality' '--auth=scram-sha-256' '--no-locale' '-E' 'UTF8' '--pwfile' $passwordFile
            if ($LASTEXITCODE -ne 0) { throw 'Could not initialize the local PostgreSQL directory.' }
        } finally {
            [IO.File]::Delete($passwordFile)
        }
    }

    & $pgctl '-D' $cluster 'status' | Out-Null
    if ($LASTEXITCODE -eq 0) { throw 'This PostgreSQL cluster is already running. Stop the existing instance before relaunching.' }
    & $pgctl '-D' $cluster '-l' (Join-Path $StateDir 'postgres.log') '-w' '-t' '20' '-o' "-h 127.0.0.1 -p $Port" 'start'
    if ($LASTEXITCODE -ne 0) { throw 'Could not start PostgreSQL. Check the local postgres.log and port.' }
    $started = $true

    $env:POSTGRES_HOST = '127.0.0.1'
    $env:POSTGRES_PORT = [string]$Port
    $env:POSTGRES_DB = 'postgres'
    $env:POSTGRES_USER = 'colorreality'
    $env:POSTGRES_PASSWORD = $password
    $env:BLOB_ROOT = $blobRoot
    if ($MiniAppUrl) { $env:MINI_APP_PUBLIC_URL = $MiniAppUrl }
    if ($SmartMaskDir) {
        $env:SMART_MASK_DIR = [IO.Path]::GetFullPath($SmartMaskDir)
    } elseif (-not $env:SMART_MASK_DIR) {
        $models = Join-Path $StateDir 'smart-mask'
        if (Test-Path -LiteralPath $models -PathType Container) { $env:SMART_MASK_DIR = $models }
    }
    Push-Location -LiteralPath $backend
    $entered = $true
    & $Python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw 'Could not apply migrations to the local PostgreSQL database.' }
    if ($Check) {
        & $Python -m app.telegram_bot --check
    } elseif ($Diagnostics) {
        & $Python -m app.telegram_bot --diagnostics
    } else {
        & $Python -m app.telegram_bot
    }
    $exitCode = $LASTEXITCODE
} finally {
    if ($entered) { Pop-Location }
    try {
        if ($started) {
            & $pgctl '-D' $cluster '-w' '-t' '20' '-m' 'fast' 'stop'
            if ($LASTEXITCODE -ne 0) { throw 'Could not stop the local PostgreSQL cluster.' }
        }
    } finally {
        foreach ($key in $envKeys) { [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process') }
        $lock.Dispose()
    }
}
exit $exitCode
