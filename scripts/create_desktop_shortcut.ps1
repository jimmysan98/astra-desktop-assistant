$WshShell = New-Object -ComObject WScript.Shell
$DesktopPath = [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::Desktop)
$ShortcutPath = Join-Path $DesktopPath "Astra Assistant.lnk"
$TargetPath = (Resolve-Path "$PSScriptRoot\..\Astra.exe").Path
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $TargetPath
$Shortcut.WorkingDirectory = (Resolve-Path "$PSScriptRoot\..").Path
$Shortcut.Description = "Astra Virtual Assistant"
$iconPath = (Resolve-Path "$PSScriptRoot\..\resources\icons\astra.ico").Path
if (Test-Path $iconPath) {
    $Shortcut.IconLocation = $iconPath
}
$Shortcut.Save()
Write-Host "Desktop shortcut created: $ShortcutPath"
