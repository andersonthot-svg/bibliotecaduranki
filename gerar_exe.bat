@echo off
chcp 65001 >nul
echo === Gerando Biblioteca Duranki.exe ===
where python >nul 2>nul
if errorlevel 1 (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add Python to PATH".
  pause
  exit /b 1
)
python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconfirm --onefile --name "BibliotecaDuranki" --icon icone.ico --add-data "web;web" app.py
if errorlevel 1 (
  echo Falha ao gerar o executavel.
  pause
  exit /b 1
)
echo.
echo Pronto! O executavel esta em: dist\BibliotecaDuranki.exe
echo Dica: copie o .exe para uma pasta propria. Ele cria ali o banco (biblioteca.db), a pasta "livro" e o config.json.
pause
