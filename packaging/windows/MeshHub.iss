[Setup]
AppId=rherman91.MeshHub
AppName=Mesh Hub
AppVersion={#MeshHubVersion}
VersionInfoVersion={#MeshHubVersion}
VersionInfoProductName=Mesh Hub
VersionInfoDescription=Mesh Hub Windows installer
AppPublisher=Mesh Hub
AppPublisherURL=https://github.com/rherman91/Mesh-Hub
DefaultDirName={localappdata}\Programs\Mesh Hub
DefaultGroupName=Mesh Hub
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=Mesh-Hub-{#MeshHubVersion}-Windows-x64-Setup
UninstallDisplayIcon={app}\Mesh Hub.exe
Compression=lzma2
SolidCompression=yes

[Files]
Source: "{#Payload}\Mesh Hub.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\Runtime\*"; DestDir: "{app}\Runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Payload}\LICENSE.txt"; DestDir: "{app}"
Source: "{#Payload}\GO-LICENSE.txt"; DestDir: "{app}"
Source: "{#Payload}\README.md"; DestDir: "{app}"

[Icons]
Name: "{group}\Mesh Hub"; Filename: "{app}\Mesh Hub.exe"; WorkingDir: "{app}"
