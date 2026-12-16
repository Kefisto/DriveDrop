# Windows PowerShell 5.1+ or PowerShell 7. Install for the current user only.
[CmdletBinding()]
param([string]$Rclone, [switch]$CheckOnly)
$ErrorActionPreference='Stop'
$dest=Join-Path $env:LOCALAPPDATA 'DriveDrop'
$python=(Get-Command python.exe).Source
$pythonw=Join-Path (Split-Path $python) 'pythonw.exe'
if(!(Test-Path -LiteralPath $pythonw)){throw 'Install Windows Python including pythonw and tkinter.'}
& $python -c 'import tkinter,sys; assert sys.version_info >= (3,11)'
if($LASTEXITCODE){throw 'Python 3.11 or newer with tkinter required.'}
if(!$Rclone){$Rclone=(Get-Command rclone.exe).Source}
$Rclone=(Resolve-Path -LiteralPath $Rclone).Path
if(!(Test-Path -LiteralPath "${env:ProgramFiles(x86)}\WinFsp\bin\winfsp-x64.dll")){throw 'Install WinFsp x64 first.'}
& $Rclone version
if($LASTEXITCODE){throw 'Cannot run rclone.'}
$files='drive_ui.py','mount_drive.py','transfer.py','menu.py','test_local.py'
foreach($name in $files){if(!(Test-Path -LiteralPath (Join-Path $PSScriptRoot $name))){throw "Missing $name"}}
if($CheckOnly){Write-Output 'Prerequisites OK';return}
if(Test-Path -LiteralPath $dest){throw "Existing install at $dest. No changes made."}
if([IO.DriveInfo]::GetDrives().Name -contains 'H:\'){throw 'Drive letter H is occupied.'}
New-Item -ItemType Directory -Path $dest | Out-Null
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $dest /inheritance:r /grant:r "*${sid}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
if($LASTEXITCODE){throw 'Cannot restrict access to the install folder.'}
New-Item -ItemType Directory -Path (Join-Path $dest 'private') | Out-Null
foreach($name in $files){Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $dest}
Copy-Item -LiteralPath $Rclone -Destination (Join-Path $dest 'rclone.exe')
& $python -m pip install --target (Join-Path $dest 'packages') 'Send2Trash==2.2.0'
if($LASTEXITCODE){throw 'Send2Trash installation failed.'}
& $python (Join-Path $dest 'menu.py')
if($LASTEXITCODE){throw 'Explorer registration failed.'}
$shell=New-Object -ComObject WScript.Shell
function New-DriveDropShortcut($location,$name,$scriptName,$mode){
    $path=Join-Path ([Environment]::GetFolderPath($location)) ($name+'.lnk')
    $link=$shell.CreateShortcut($path)
    $link.TargetPath=$pythonw
    $link.Arguments='"'+(Join-Path $dest $scriptName)+'" '+$mode
    $link.IconLocation=(Join-Path $dest 'rclone.exe')+',0'
    $link.WorkingDirectory=$dest
    $link.Save()
}
New-DriveDropShortcut Desktop 'DriveDrop' 'drive_ui.py' show
New-DriveDropShortcut Desktop 'Open DriveDrop (H)' 'mount_drive.py' open
New-DriveDropShortcut Desktop 'DriveDrop - read only' 'mount_drive.py' view
New-DriveDropShortcut Startup 'DriveDrop H' 'mount_drive.py' startup
New-DriveDropShortcut SendTo 'DriveDrop' 'drive_ui.py' copy
Start-Process -FilePath $pythonw -ArgumentList 'drive_ui.py setup' -WorkingDirectory $dest
