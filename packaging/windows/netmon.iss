; Inno Setup script for the NetMon installer (NetMon-Setup-<version>.exe).
;   iscc /DAppVersion=0.2.0 packaging\windows\netmon.iss      (after PyInstaller built dist\NetMon)
; Installs for the current Windows user only: no administrator rights needed.
; Settings, SNMP credentials and history stay in %LOCALAPPDATA%\NetMon (kept on uninstall/upgrade).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F1E2C1A-4B57-4C1E-9E1D-2A7C4E0B5A10}
AppName=NetMon
AppVersion={#AppVersion}
AppVerName=NetMon {#AppVersion}
AppPublisher=IT Network team
DefaultDirName={localappdata}\Programs\NetMon
DefaultGroupName=NetMon
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=NetMon-Setup-{#AppVersion}
SetupIconFile=netmon.ico
UninstallDisplayIcon={app}\NetMon.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start NetMon when I sign in to Windows"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "..\..\dist\NetMon\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\NetMon"; Filename: "{app}\NetMon.exe"; Comment: "Start NetMon and open the dashboard"
Name: "{group}\NetMon demo"; Filename: "{app}\NetMon.exe"; Parameters: "--demo"; Comment: "Simulated building, no switches needed"
Name: "{group}\NetMon setup"; Filename: "{app}\NetMon.exe"; Parameters: "setup"; Comment: "Switches, SNMP credentials and your login"
Name: "{group}\NetMon settings (config.yaml)"; Filename: "{app}\NetMon.exe"; Parameters: "settings"
Name: "{group}\NetMon SNMP credentials"; Filename: "{app}\NetMon.exe"; Parameters: "snmp-credentials"
Name: "{group}\NetMon SSH account"; Filename: "{app}\NetMon.exe"; Parameters: "ssh-credentials"; Comment: "NetMon's read-only switch account for SSH collection"
Name: "{group}\NetMon settings folder"; Filename: "{app}\NetMon.exe"; Parameters: "folder"
Name: "{group}\Uninstall NetMon"; Filename: "{uninstallexe}"
Name: "{autodesktop}\NetMon"; Filename: "{app}\NetMon.exe"; Tasks: desktopicon
Name: "{userstartup}\NetMon"; Filename: "{app}\NetMon.exe"; Parameters: "--no-browser"; Tasks: startup

[Run]
Filename: "{app}\NetMon.exe"; Description: "Start NetMon now"; Flags: postinstall nowait skipifsilent
