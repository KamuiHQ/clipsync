#!/bin/bash
# CI: ClipSync запущен из «Программ», а новую версию открыли прямо из образа.
# Она должна сама закрыть старую, заменить её и запуститься. Второй проход — старая версия просьбу закрыться не понимает.
set -u
APP=/Applications/ClipSync.app; LOG=~/.clipsync/clipsync.log
run() {
  rm -rf "$APP" ~/.clipsync; ditto dist/ClipSync.app "$APP"; touch "$APP/Contents/Resources/OLD"
  open -n "$APP"; sleep 12
  before=$(pgrep -f "$APP/Contents/MacOS/ClipSync" | sort | tr '\n' ' '); echo "до: $before"
  [ "$1" = frozen ] && kill -STOP $before          # не отвечает на просьбу, как старые версии
  hdiutil attach -nobrowse -readonly "$DMG" >/dev/null; open -n /Volumes/ClipSync/ClipSync.app
  for _ in $(seq 40); do sleep 1; [ -d "$APP" ] && [ ! -e "$APP/Contents/Resources/OLD" ] && break; done
  sleep 12
  after=$(pgrep -f "$APP/Contents/MacOS/ClipSync" | sort | tr '\n' ' '); echo "после: $after"
  grep -E "установк|quit|ERROR|Error" "$LOG"; pkill osascript
  ok=1; [ -e "$APP/Contents/Resources/OLD" ] && ok=0
  [ "$(echo $before | wc -w)" -ge 2 ] && [ "$(echo $after | wc -w)" -eq 2 ] || ok=0
  for p in $before; do echo " $after" | grep -q " $p " && ok=0; done
  pkill -9 -f ClipSync.app/Contents/MacOS; sleep 1; hdiutil detach -force /Volumes/ClipSync >/dev/null
  [ $ok = 1 ] && echo "OK: установка из образа ($1)" || { echo "УСТАНОВКА ИЗ ОБРАЗА НЕ СРАБОТАЛА ($1)"; exit 1; }
}
DMG=$1
run normal
run frozen
rm -rf "$APP" ~/.clipsync
