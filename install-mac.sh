#!/bin/bash
# Установка ClipSync на Mac
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/.clipsync"

echo "== Установка ClipSync =="

# Нужен Python 3.10+ (лучше 3.13 с python.org)
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/3.1[0-9]/bin/python3 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3; do
  if [ -x "$c" ] && "$c" -c "import sys; assert sys.version_info >= (3, 10)" 2>/dev/null; then
    PY="$c"
  fi
done
if [ -z "$PY" ]; then
  echo
  echo "Сначала поставь Python: https://www.python.org/downloads/  → кнопка Download Python → установи как обычную программу."
  echo "Потом запусти этот установщик ещё раз."
  open "https://www.python.org/downloads/" 2>/dev/null || true
  exit 1
fi
echo "Python: $PY"

# старую версию останавливаем
launchctl unload "$HOME/Library/LaunchAgents/com.clipsync.agent.plist" 2>/dev/null || true

mkdir -p "$APP"
cp "$DIR/clipsync.py" "$DIR"/layout_{tools,macos,windows}.py "$DIR"/layout_*.wav "$DIR/ui.html" "$APP/"
echo "Ставлю компоненты (минута-две)…"
"$PY" -m venv "$APP/venv"
"$APP/venv/bin/python" -m pip install -q --upgrade pip
"$APP/venv/bin/python" -m pip install -q pystray pillow cryptography pynput ifaddr send2trash pyobjc-framework-Cocoa pyobjc-framework-Quartz pywebview

echo
read -r -p "Код пары со второго компьютера (если ставишь первый раз — просто нажми Enter): " CODE
"$APP/venv/bin/python" "$APP/clipsync.py" --setup "$CODE"

echo "Готово! Значок ClipSync появился в строке меню сверху."
echo "Окно истории: ⇧⌘V. Настройки — шестерёнка в окне или значок сверху → Настройки."
echo "Если Mac попросит доступ — разреши (инструкция в файле ИНСТРУКЦИЯ)."
