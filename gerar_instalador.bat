@echo off
chcp 65001 >nul
echo === Gerando o instalador da Biblioteca Duranki ===
where python >nul 2>nul
if errorlevel 1 (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add Python to PATH".
  pause & exit /b 1
)
set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (
  echo Inno Setup nao encontrado. Instale (gratis) em https://jrsoftware.org/isdl.php e rode este arquivo de novo.
  pause & exit /b 1
)
python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconfirm --onefile --name "BibliotecaDuranki" --icon icone.ico --add-data "web;web" app.py
if errorlevel 1 ( echo Falha ao gerar o executavel. & pause & exit /b 1 )
"%ISCC%" duranki.iss
if errorlevel 1 ( echo Falha ao gerar o instalador. & pause & exit /b 1 )
echo.
echo Pronto! Instalador em: instalador\Instalar_BibliotecaDuranki.exe
pause
