@echo off
rem Sets Diagnoser up on Windows 11, or updates it. Double-click this file.
rem docs/setup-windows.md says what it does. The lines after the marker are PowerShell, run from this same file.
title Setting up Diagnoser
setlocal DisableDelayedExpansion
set "DIAGNOSER_SETUP_FILE=%~f0"
set "PSModulePath="
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if exist "%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe" set "PS=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
"%PS%" -NoProfile -ExecutionPolicy Bypass -STA -Command "$t = [IO.File]::ReadAllText($env:DIAGNOSER_SETUP_FILE); & ([scriptblock]::Create($t.Substring($t.IndexOf('#>>' + '> PowerShell'))))"
exit /b %ERRORLEVEL%
#>>> PowerShell

# Everything goes in one folder, %LOCALAPPDATA%\Programs\Diagnoser:
#   uv\      the tool that fetches Python and the packages, pinned and checked below
#   python\  Diagnoser's own Python; nothing else on the computer sees it
#   cache\   the downloaded packages, kept so an update is quick
#   app\     Diagnoser itself, with this computer's settings in app\.local
# Run again, it updates app\ and keeps app\.local. An update that fails puts the old app\ back.
#
# For tests only, never asked of a person: DIAGNOSER_SETUP_RECORDS (the papers folder; no windows are shown),
# DIAGNOSER_SETUP_REF (the branch or commit to install) and DIAGNOSER_SETUP_ICONS (a folder for the icons).

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # its progress bar makes Invoke-WebRequest many times slower
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Repo = 'https://github.com/astevegreen/diagnoser'
$Ref = if ($env:DIAGNOSER_SETUP_REF) { $env:DIAGNOSER_SETUP_REF } else { 'main' }
$UvUrl = 'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip'
$UvSha256 = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
$VcUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe'

$Quiet = [bool]$env:DIAGNOSER_SETUP_RECORDS
$Base = Join-Path $env:LOCALAPPDATA 'Programs\Diagnoser'
$App = Join-Path $Base 'app'
$Old = Join-Path $Base 'app-before-update'
$Trash = Join-Path $Base 'to-delete'
$New = Join-Path $Base 'download'
$Uv = Join-Path $Base 'uv\uv.exe'
$Python = Join-Path $App '.venv\Scripts\python.exe'
$Data = Join-Path $env:USERPROFILE 'Diagnoser data'
$Log = Join-Path $Base 'setup-log.txt'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.IO.Compression.FileSystem

# An error whose words are meant for the person. Anything else gets a general message, with the details in the log.
class PlainError : System.Exception { PlainError([string]$m) : base($m) {} }

function Show-Box([string]$Text, [string]$Buttons = 'OK', [string]$Icon = 'Information', [string]$Default = 'Button1') {
    Write-Host $Text
    if ($Quiet) { return 'OK' }
    # An owner that is always on top, so the box can't open behind the other windows.
    $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }
    try { return [string][System.Windows.Forms.MessageBox]::Show($owner, $Text, 'Diagnoser setup', $Buttons, $Icon, $Default) }
    finally { $owner.Dispose() }
}

function Write-Step([string]$Text) { Write-Host ''; Write-Host "  $Text" -ForegroundColor Cyan }

function Get-Download([string]$Url, [string]$To) {
    for ($try = 1; ; $try++) {
        try { Invoke-WebRequest -Uri $Url -OutFile $To -UseBasicParsing; return }
        catch {
            Write-Host "  $($_.Exception.Message)"
            if ($try -ge 3) { throw [PlainError]::new("A download didn't work. Check that this computer is online, then double-click the setup file again.") }
            Start-Sleep -Seconds (3 * $try)
        }
    }
}

function Remove-Folder([string]$Path) { if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force } }

# Runs a program, prints its lines and returns them; $script:Code is its exit code.
function Invoke-Program([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'  # 5.1 makes an error of every line a program writes to stderr
    $lines = @(& $Exe @Arguments 2>&1 | ForEach-Object { $line = "$_"; Write-Host "    $line"; $line })
    $script:Code = $LASTEXITCODE
    return $lines
}

function Invoke-Diagnoser([string[]]$Arguments) { return Invoke-Program $Python (@('-I', '-m', 'diagnoser') + $Arguments) }

function Read-PapersFolder {
    if ($Quiet) { return $env:DIAGNOSER_SETUP_RECORDS }
    while ($true) {
        $answer = Show-Box ("Do you already have a folder with your medical papers, such as PDFs, scans or photos?`n`n" +
            "Yes: choose that folder next. Diagnoser reads it and never changes it.`n`n" +
            "No: Diagnoser makes an empty folder called `"Medical papers`" in your Documents, for you to fill.") 'YesNoCancel' 'Question'
        if ($answer -eq 'Cancel') { throw [OperationCanceledException]::new() }
        if ($answer -eq 'No') {
            $folder = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Medical papers'
            New-Item -ItemType Directory -Force -Path $folder | Out-Null
            return $folder
        }
        $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }
        $dialog = New-Object System.Windows.Forms.FolderBrowserDialog -Property @{
            Description = 'Choose the folder that holds your medical papers.'; ShowNewFolderButton = $false
        }
        try { if ($dialog.ShowDialog($owner) -eq 'OK') { return $dialog.SelectedPath } }
        finally { $dialog.Dispose(); $owner.Dispose() }
    }
}

function Install-Runtime {
    $system = Join-Path $env:SystemRoot 'System32'
    $missing = @('vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll' | Where-Object { -not (Test-Path (Join-Path $system $_)) })
    if ($missing.Count -eq 0) { return }
    Write-Step "Adding a Microsoft component that reads PDFs need. Windows will ask if you allow it: choose Yes."
    $exe = Join-Path $New 'vc_redist.x64.exe'
    Get-Download $VcUrl $exe
    $signature = Get-AuthenticodeSignature -LiteralPath $exe
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        throw [PlainError]::new("The Microsoft component that arrived isn't signed by Microsoft, so it wasn't used. Nothing was installed.")
    }
    try { $process = Start-Process -FilePath $exe -ArgumentList '/install', '/passive', '/norestart' -Verb RunAs -Wait -PassThru }
    catch { throw [PlainError]::new("Diagnoser needs that Microsoft component to read PDFs. Double-click the setup file again and choose Yes when Windows asks.") }
    if ($process.ExitCode -notin 0, 1638, 3010) {  # 1638: a newer one is there; 3010: fine after the next restart
        throw [PlainError]::new("The Microsoft component couldn't be installed (code $($process.ExitCode)). Restart the computer and double-click the setup file again.")
    }
}

function Install-Uv {
    $mark = Join-Path $Base 'uv\version.txt'
    if ((Test-Path -LiteralPath $Uv) -and (Test-Path -LiteralPath $mark) -and ((Get-Content -LiteralPath $mark -Raw).Trim() -eq $UvSha256)) { return }
    $zip = Join-Path $New 'uv.zip'
    Get-Download $UvUrl $zip
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $UvSha256) {
        throw [PlainError]::new("A download arrived damaged or changed, so it wasn't used. Double-click the setup file to try again.")
    }
    Remove-Folder (Join-Path $Base 'uv')
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Join-Path $Base 'uv'))
    Set-Content -LiteralPath $mark -Value $UvSha256 -Encoding ascii
}

# Downloads Diagnoser and returns the folder it unpacked to.
function Get-App {
    $zip = Join-Path $New 'app.zip'
    Get-Download "$Repo/archive/$Ref.zip" $zip
    $unpacked = Join-Path $New 'app'
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $unpacked)
    $top = @(Get-ChildItem -LiteralPath $unpacked -Directory)
    if ($top.Count -ne 1 -or -not (Test-Path -LiteralPath (Join-Path $top[0].FullName 'uv.lock'))) {
        throw [PlainError]::new("Diagnoser's download wasn't complete. Double-click the setup file to try again.")
    }
    return $top[0].FullName
}

# Puts the new app\ in place of the old one, carrying this computer's settings over.
function Switch-App([string]$From) {
    if (Test-Path -LiteralPath $App) {
        try { [IO.Directory]::Move($App, $Old) }
        catch { throw [PlainError]::new("Diagnoser is still open. Press Stop Diagnoser at the bottom of its page, then double-click the setup file again. Nothing was changed.") }
    }
    [IO.Directory]::Move($From, $App)
    foreach ($kept in '.local', '.claude\settings.local.json', '.agents\hooks.json') {
        $source = Join-Path $Old $kept
        if (-not (Test-Path -LiteralPath $source)) { continue }
        $target = Join-Path $App $kept
        New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target -Recurse -Force
    }
}

function Restore-App {
    if (-not (Test-Path -LiteralPath $Old)) { return }
    Remove-Folder $App
    [IO.Directory]::Move($Old, $App)
}

function Install-Packages {
    $null = Invoke-Program $Uv @('sync', '--frozen', '--no-dev', '--directory', $App)
    if ($script:Code -ne 0) {
        throw [PlainError]::new("Diagnoser's parts couldn't all be downloaded. Check that this computer is online, then double-click the setup file again.")
    }
}

# Makes Diagnoser's own data folder and points it at the papers; asks again when the folder can't be used.
function Set-Folders([string]$Papers) {
    while ($true) {
        $lines = @(Invoke-Diagnoser @('init', $Data, '--records', $Papers))
        if ($script:Code -eq 0) { return $Papers }
        $reason = ($lines | Where-Object { $_ -like 'diagnoser init: *' } | Select-Object -First 1) -replace '^diagnoser init: ', ''
        if ($Quiet -or -not $reason -or $reason -like 'internal error*') { throw "init failed: $reason" }
        $null = Show-Box "That folder can't be used: $reason." 'OK' 'Warning'
        $Papers = Read-PapersFolder
    }
}

function Add-Icons {
    # The desktop and the Start menu, so searching for "Diagnoser" finds it too.
    $places = if ($env:DIAGNOSER_SETUP_ICONS) { @($env:DIAGNOSER_SETUP_ICONS) }
              else { @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) }
    foreach ($place in $places) {
        $null = Invoke-Diagnoser @('shortcut', '--dest', $place)
        if ($script:Code -ne 0) { throw "no icon in $place" }
    }
    # A few rare jobs, such as making a backup key, still need a typed command. This opens a window where they work.
    Set-Content -LiteralPath (Join-Path $Base 'Diagnoser commands.cmd') -Encoding ascii -Value @(
        '@echo off'
        'title Diagnoser commands'
        'set "UV_PYTHON_INSTALL_DIR=%~dp0python"'
        'set "UV_CACHE_DIR=%~dp0cache"'
        'set "UV_MANAGED_PYTHON=1"'
        'set "UV_NO_DEV=1"'
        'set "UV_FROZEN=1"'
        'set "PATH=%~dp0uv;%PATH%"'
        'cd /d "%~dp0app"'
        'echo Type a command here, such as: uv run diagnoser doctor'
        'powershell.exe -NoLogo -NoExit'
    )
    return (Join-Path $places[0] 'Diagnoser.lnk')
}

function Install-Diagnoser {
    # An update that was cut off half-way left the old copy here: put it back first.
    Restore-App
    $update = Test-Path -LiteralPath (Join-Path $App '.local\machine.toml')

    if ($update) {
        if ((Show-Box "Diagnoser is already on this computer. Update it to the newest version?`n`nYour papers, your records and your settings stay as they are." 'OKCancel') -ne 'OK') { return }
    } else {
        $welcome = "This sets up Diagnoser on this computer.`n`n" +
            "It downloads several hundred MB and takes a few minutes. It asks one question: where your medical papers are. " +
            "Nothing from your papers is read or sent while it runs.`n`n" +
            "For personal use, not medical advice."
        if ((Show-Box $welcome 'OKCancel') -ne 'OK') { return }
        if (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Diagnoser')) {
            $other = "Diagnoser seems to have been set up on this computer before, in another way.`n`n" +
                "If that copy is still in use, press Cancel: two copies would get in each other's way.`n`n" +
                "If it was removed, press OK to go on."
            if ((Show-Box $other 'OKCancel' 'Warning' 'Button2') -ne 'OK') { return }
        }
        $papers = Read-PapersFolder
    }
    if ((New-Object IO.DriveInfo $Base.Substring(0, 1)).AvailableFreeSpace -lt 3GB) {
        throw [PlainError]::new("This computer needs about 3 GB of free space for Diagnoser. Free some up, then double-click the setup file again.")
    }

    foreach ($folder in $New, $Trash) { Remove-Folder $folder }
    New-Item -ItemType Directory -Force -Path $New | Out-Null
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Base 'python'
    $env:UV_CACHE_DIR = Join-Path $Base 'cache'
    $env:UV_MANAGED_PYTHON = '1'
    $env:UV_NO_CONFIG = '1'
    $env:UV_PYTHON_INSTALL_BIN = '0'
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'

    Install-Runtime
    Write-Step 'Step 1 of 3: downloading Diagnoser'
    Install-Uv
    $from = Get-App
    try {
        Switch-App $from
        Write-Step 'Step 2 of 3: downloading the parts it needs. This is the long one; leave this window open.'
        Install-Packages
        Write-Step 'Step 3 of 3: finishing'
        if (-not $update) { $papers = Set-Folders $papers }
        # The rules that keep AI coding tools out of the records, for anyone who opens this folder with one.
        $null = Invoke-Diagnoser @('guard', '--apply')
        if ($script:Code -ne 0) { throw 'guard failed' }
        $icon = Add-Icons
    } catch {
        Restore-App
        throw
    }
    # Renamed before it is deleted: a copy still called app-before-update means an update that didn't finish.
    if (Test-Path -LiteralPath $Old) { [IO.Directory]::Move($Old, $Trash) }
    foreach ($folder in $New, $Trash) { try { Remove-Folder $folder } catch { Write-Host '  Some old files will be cleared next time.' } }

    $done = if ($update) { "Diagnoser is up to date.`n`n" } else {
        "Diagnoser is ready, with an icon on your desktop.`n`nYour papers: $papers`nWhat Diagnoser writes: $Data`n`n"
    }
    if ((Show-Box ($done + 'Open it now?') 'YesNo') -eq 'Yes') { Start-Process -FilePath $icon }
}

$exit = 0
$mutex = New-Object Threading.Mutex($false, 'Local\DiagnoserSetup')
$mine = $false
try {
    try { $mine = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $mine = $true }
    if (-not $mine) { throw [PlainError]::new('The setup is already running in another window.') }
    New-Item -ItemType Directory -Force -Path $Base | Out-Null
    $null = Start-Transcript -LiteralPath $Log -Force
    Install-Diagnoser
} catch [OperationCanceledException] {
    Write-Host 'Stopped. Nothing was installed.'
} catch {
    $exit = 1
    Write-Host ($_ | Out-String)
    $text = if ($_.Exception -is [PlainError]) { $_.Exception.Message }
            else { "Something went wrong and Diagnoser wasn't set up. Your papers weren't touched.`n`nThe details are in this file:`n$Log" }
    $null = Show-Box $text 'OK' 'Error'
} finally {
    try { $null = Stop-Transcript } catch { }
    if ($mine) { $mutex.ReleaseMutex() }
}
exit $exit
