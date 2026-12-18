; Instalador da Biblioteca Duranki (Inno Setup 6)
[Setup]
AppName=Biblioteca Duranki
AppVersion=1.0
AppPublisher=Francisco Anderson Ferreira Mendes
AppContact=andersonthot@gmail.com
AppComments=Criado por Francisco Anderson Ferreira Mendes - (85) 98962-5841
DefaultDirName={localappdata}\Programs\BibliotecaDuranki
DefaultGroupName=Biblioteca Duranki
PrivilegesRequired=lowest
OutputDir=instalador
OutputBaseFilename=Instalar_BibliotecaDuranki
SetupIconFile=icone.ico
UninstallDisplayIcon={app}\BibliotecaDuranki.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"

[Files]
Source: "dist\BibliotecaDuranki.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Biblioteca Duranki"; Filename: "{app}\BibliotecaDuranki.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Biblioteca Duranki"; Filename: "{app}\BibliotecaDuranki.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\BibliotecaDuranki.exe"; Description: "Abrir a Biblioteca Duranki agora"; Flags: nowait postinstall skipifsilent
