[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Backup', 'Restore')][string]$Action,
    [Parameter(Mandatory)][string]$BackupDir,
    [string]$StateDir = (Join-Path $env:LOCALAPPDATA 'ColorReality\Telegram')
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$state = [IO.Path]::GetFullPath($StateDir).TrimEnd('\', '/')
$backup = [IO.Path]::GetFullPath($BackupDir).TrimEnd('\', '/')
function Test-Within ([string]$Path, [string]$Parent) {
    return $Path.Equals($Parent, [StringComparison]::OrdinalIgnoreCase) -or
        $Path.StartsWith($Parent + '\', [StringComparison]::OrdinalIgnoreCase)
}
if ((Test-Within $state $root) -or (Test-Within $backup $root) -or
    (Test-Within $state $backup) -or (Test-Within $backup $state)) {
    throw 'Use distinct private directories outside the repository.'
}

$source, $target = if ($Action -eq 'Backup') { $state, $backup } else { $backup, $state }
$cluster = Join-Path $source 'postgres'
$parts = @('postgres', 'blobs', 'database-password.xml')
if (-not (Test-Path -LiteralPath (Join-Path $cluster 'PG_VERSION') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $source 'blobs') -PathType Container) -or
    -not (Test-Path -LiteralPath (Join-Path $source 'database-password.xml') -PathType Leaf)) {
    throw 'The source does not contain a complete local Telegram installation.'
}
if (Test-Path -LiteralPath $target) { throw 'The destination already exists; choose a new directory.' }
$parent = [IO.Path]::GetDirectoryName($target)
if (-not (Test-Path -LiteralPath $parent -PathType Container)) { throw 'Create the private destination parent first.' }

$lock = [IO.File]::Open((Join-Path $source 'launcher.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
$stage = Join-Path $parent ('.colorreality-staging-' + [Guid]::NewGuid().ToString('N'))
try {
    if (Test-Path -LiteralPath (Join-Path $cluster 'postmaster.pid')) {
        throw 'Stop PostgreSQL normally before copying its data directory.'
    }
    foreach ($part in $parts) {
        $path = Join-Path $source $part
        $item = Get-Item -LiteralPath $path -Force
        $links = @($item) + @(Get-ChildItem -LiteralPath $path -Recurse -Force | Where-Object {
            $_.Attributes -band [IO.FileAttributes]::ReparsePoint
        })
        if (($links.Count -gt 1) -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'This local copy tool does not support linked storage or custom tablespaces.'
        }
    }
    $null = [IO.Directory]::CreateDirectory($stage)
    foreach ($part in $parts) {
        Copy-Item -LiteralPath (Join-Path $source $part) -Destination (Join-Path $stage $part) -Recurse -Force
    }
    [IO.Directory]::Move($stage, $target)
    "${Action} complete: $target"
} finally {
    try {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    } finally {
        $lock.Dispose()
    }
}
