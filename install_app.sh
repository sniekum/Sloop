#!/bin/sh
# Installs the Sloop app. Run it once from a terminal (and again after you update or move this folder):
#   sh install_app.sh
# It sets up:
#   - a private Python environment with pywebview (the app's own window), in ~/.local/share/herdr-loop/venv
#   - a `sloop` command in ~/.local/bin
#   - on a Mac, "Sloop.app" in ~/Applications, so it opens from Spotlight, Launchpad or the Dock
#   - if herdr isn't installed, and you say yes: the version Sloop is tested with, in ~/.local/bin (install_herdr.sh)
# Nothing else on your system changes. To remove it, delete those things.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="${HERDR_LOOP_VENV:-$HOME/.local/share/herdr-loop/venv}"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-loop"
mkdir -p "$STATE"

PY=""
for cand in "$HERDR_LOOP_PYTHON" python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  [ -n "$cand" ] || continue
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    PY="$(command -v "$cand")"; break
  fi
done
if [ -z "$PY" ]; then
  echo "No Python 3.9 or newer found. Install one (for example: brew install python), then run this again."
  exit 1
fi
echo "Using $PY ($("$PY" -V 2>&1))"

if [ ! -x "$VENV/bin/python" ]; then
  echo "Creating the app's Python environment in $VENV"
  "$PY" -m venv "$VENV"
fi
echo "Installing pywebview (the window) into it; this takes a minute the first time"
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet --upgrade pywebview
"$VENV/bin/python" -c "import webview" || { echo "pywebview didn't install; the app will open in your browser instead."; }

if [ ! -f "$DIR/herdr_loop_config.py" ]; then
  echo "Note: there's no herdr_loop_config.py yet. Copy herdr_loop_config.example.py to it and edit it;"
  echo "      without it the defaults apply, and the agents ask you for approvals."
fi
if command -v herdr >/dev/null 2>&1; then
  HAVE="$(herdr --version 2>/dev/null | awk '{print $NF}')"
  WANT="$("$PY" -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$DIR/herdr-tested.json" 2>/dev/null || true)"
  if [ -n "$WANT" ] && [ "$HAVE" != "$WANT" ]; then
    echo "Note: you have herdr $HAVE; Sloop was tested with $WANT. To check yours: python3 \"$DIR/dev/test_herdr.py\""
  fi
elif PY="$PY" sh "$DIR/install_herdr.sh"; then
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) PATH="$HOME/.local/bin:$PATH" ;; esac   # so the app finds it
else
  echo "Note: herdr isn't installed. Install it (sh $DIR/install_herdr.sh, or herdr.dev) before starting runs."
fi

mkdir -p "$HOME/.local/bin"
LAUNCH="$HOME/.local/bin/sloop"
cat > "$LAUNCH" <<EOF
#!/bin/sh
# Opens the Sloop app (installed by $DIR/install_app.sh)
exec "$VENV/bin/python" "$DIR/herdr_loop.py" app "\$@"
EOF
chmod +x "$LAUNCH"
echo "Installed the command: sloop"
for OLD in "$HOME/.local/bin/research-loop" "$HOME/.local/bin/resloop"; do   # from before the project was renamed
  if [ -f "$OLD" ] && grep -q -e "Research Loop app" -e "ResLoop app" "$OLD"; then rm -f "$OLD"; echo "Removed the old ${OLD##*/} command"; fi
done

if [ "$(uname)" = "Darwin" ]; then
  for OLDAPP in "$HOME/Applications/Research Loop.app" "$HOME/Applications/ResLoop.app"; do   # from before the renames
    if [ -d "$OLDAPP" ] && grep -q -e "dev.herdr-loop.research-loop" -e "dev.resloop.app" "$OLDAPP/Contents/Info.plist" 2>/dev/null; then
      rm -rf "$OLDAPP"; echo "Removed the old ${OLDAPP##*/}"
    fi
  done
  APP="$HOME/Applications/Sloop.app"
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  cp "$DIR/icon.icns" "$APP/Contents/Resources/AppIcon.icns"
  cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Sloop</string>
  <key>CFBundleDisplayName</key><string>Sloop</string>
  <key>CFBundleIdentifier</key><string>dev.sloop.app</string>
  <key>CFBundleExecutable</key><string>sloop</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>4.0</string>
  <key>CFBundleVersion</key><string>4.0</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppleEventsUsageDescription</key><string>Sloop's phone remote keeps a Reminders list in step with your runs, so you can answer from your phone.</string>
</dict></plist>
EOF
  # Apps opened from the Dock get a bare PATH; keep this terminal's, so herdr and the agent CLIs are found.
  ESCAPED_PATH=$(printf '%s' "$PATH" | sed 's/"/\\"/g')
  cat > "$APP/Contents/MacOS/sloop" <<EOF
#!/bin/sh
export PATH="$ESCAPED_PATH"
exec "$VENV/bin/python" "$DIR/herdr_loop.py" app >>"$STATE/app-launch.log" 2>&1
EOF
  chmod +x "$APP/Contents/MacOS/sloop"
  touch "$APP"
  echo "Installed $APP"
  echo "Open it from Spotlight (Sloop), or drag it from ~/Applications to your Dock."
else
  echo "Open it with: sloop"
fi
