# Runs Setup-Diagnoser.cmd and answers its windows as a person would, for the `Setup guide` workflow. It installs for the
# Windows user that runs it, so run it only on a throwaway machine.
#
#   setup_file_clicks.ps1 -Setup <the .cmd> -Answers 'sets up:OK', 'already have a folder:No', 'is ready:No' [-Pictures <folder>]
#
# Each answer is "<words the window must show>:<the button to press>". It fails when a window shows other words, when one
# doesn't come, or when the setup's exit code isn't -ExitCode.
param([Parameter(Mandatory)][string]$Setup, [Parameter(Mandatory)][string[]]$Answers, [string]$Pictures, [int]$Seconds = 600, [int]$ExitCode = 0)
$ErrorActionPreference = 'Stop'
if (-not $env:CI) { throw 'This installs Diagnoser for the current Windows user. It runs only on a CI machine.' }

Add-Type -Namespace Setup -Name Win -MemberDefinition @'
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindow(string cls, string title);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetDlgItemText(IntPtr dlg, int id, System.Text.StringBuilder text, int max);
[DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr dlg, int id);
[DllImport("user32.dll")] public static extern bool PostMessage(IntPtr w, uint msg, IntPtr wp, IntPtr lp);
[DllImport("user32.dll")] public static extern bool IsWindow(IntPtr w);
'@
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
$buttons = @{ OK = 1; Cancel = 2; Yes = 6; No = 7 }

$process = Start-Process -FilePath $env:ComSpec -ArgumentList '/c', "`"`"$Setup`"`"" -PassThru
$null = $process.Handle  # without it ExitCode stays empty
$deadline = (Get-Date).AddSeconds($Seconds)
$n = 0
foreach ($answer in $Answers) {
    $n++
    $words, $button = $answer -split ':', 2
    while (($window = [Setup.Win]::FindWindow('#32770', 'Diagnoser setup')) -eq [IntPtr]::Zero) {
        if ($process.HasExited) { throw "the setup ended (exit $($process.ExitCode)) before the window '$words'" }
        if ((Get-Date) -gt $deadline) { throw "no window '$words' in time" }
        Start-Sleep -Milliseconds 200
    }
    Start-Sleep -Milliseconds 500  # let it draw
    $text = [Text.StringBuilder]::new(4096)
    $null = [Setup.Win]::GetDlgItemText($window, 0xFFFF, $text, 4096)
    Write-Host "--- window $n, pressing $button`n$text"
    if ($Pictures) {
        $null = New-Item -ItemType Directory -Force $Pictures
        $size = [Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bitmap = [Drawing.Bitmap]::new($size.Width, $size.Height)
        [Drawing.Graphics]::FromImage($bitmap).CopyFromScreen(0, 0, 0, 0, $bitmap.Size)
        $bitmap.Save((Join-Path $Pictures "$n-$($words -replace '\W', '-').png"))
    }
    if (-not $text.ToString().Contains($words)) { throw "expected a window that says '$words'" }
    $id = $buttons[$button]
    # Windows numbers a lone OK button as Cancel, so that Escape presses it.
    if ($button -eq 'OK' -and [Setup.Win]::GetDlgItem($window, 1) -eq [IntPtr]::Zero) { $id = 2 }
    if ([Setup.Win]::GetDlgItem($window, $id) -eq [IntPtr]::Zero) { throw "that window has no $button button" }
    $null = [Setup.Win]::PostMessage($window, 0x0111, [IntPtr]$id, [IntPtr]::Zero)  # WM_COMMAND
    while ([Setup.Win]::IsWindow($window)) {
        if ((Get-Date) -gt $deadline) { throw "the window '$words' didn't close" }
        Start-Sleep -Milliseconds 100
    }
}
if (-not $process.WaitForExit(60000)) { throw 'the setup was still running a minute after its last window' }
if ($process.ExitCode -ne $ExitCode) { throw "the setup exited with $($process.ExitCode), not $ExitCode" }
