@echo off
chcp 65001 >nul
setlocal
set "APP=%USERPROFILE%\.clipsync"
echo == Установка ClipSync ==

set "PY="
py -3.13 -c "import sys" >nul 2>nul && set "PY=py -3.13"
if not defined PY py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if not defined PY py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul && set "PY=python"
if not defined PY (
  echo.
  echo Сначала поставь Python 3.13: https://www.python.org/downloads/
  echo При установке обязательно поставь галочку "Add python.exe to PATH".
  echo Потом запусти этот установщик ещё раз.
  start "" "https://www.python.org/downloads/"
  pause
  exit /b 1
)

if not exist "%APP%" mkdir "%APP%"
copy /Y "%~dp0clipsync.py" "%APP%\clipsync.py" >nul
for %%F in (layout_switch.wav layout_to_en.wav layout_to_ru.wav layout_tools.py layout_macos.py layout_windows.py) do copy /Y "%~dp0%%F" "%APP%\%%F" >nul
copy /Y "%~dp0ui.html" "%APP%\ui.html" >nul
echo Ставлю компоненты (минута-две)...
%PY% -m venv "%APP%\venv"
"%APP%\venv\Scripts\python.exe" -m pip install -q --upgrade pip
"%APP%\venv\Scripts\python.exe" -m pip install -q pystray pillow cryptography pynput ifaddr send2trash pywin32 pywebview comtypes==1.5.1
if errorlevel 1 (
  echo Не получилось поставить компоненты. Проверь интернет и запусти ещё раз.
  pause
  exit /b 1
)

echo.
set "CODE="
set /p "CODE=Код пары с Mac (если ставишь первый раз - просто нажми Enter): "
"%APP%\venv\Scripts\python.exe" "%APP%\clipsync.py" --setup "%CODE%"

echo Готово! Значок ClipSync в трее справа внизу (может прятаться под стрелочкой ^).
echo Окно истории: Ctrl+Shift+V. Настройки - шестерёнка в окне или значок в трее.
echo Если Windows спросит про доступ к сети - разреши для частных сетей.
pause
