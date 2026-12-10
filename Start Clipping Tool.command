#!/bin/bash
# Double-click to start the Clipping Tool. The first run installs everything it needs (10-20 minutes),
# later runs start in seconds. Leave this window open while you use the tool; close it to stop.
cd "$(dirname "$0")" || exit 1
PORT=5050
URL="http://localhost:$PORT"

fail() { echo; echo "❌ $1"; echo; read -r -p "Press Return to close this window."; exit 1; }

echo "=== Clipping Tool ==="

# Already running? Just open it.
if curl -s -o /dev/null "$URL"; then
  echo "Already running. Opening $URL"
  open "$URL"; exit 0
fi

# 1. Homebrew (installs Python, ffmpeg and deno)
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [ -x "$b" ] && eval "$("$b" shellenv)" && break
done
if ! command -v brew >/dev/null 2>&1; then
  echo
  echo "Installing Homebrew. It will ask for your Mac password (typing won't show; press Return after)."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" \
    || fail "Homebrew didn't install. Check your internet connection and try again."
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [ -x "$b" ] && eval "$("$b" shellenv)" && break
  done
fi

# 2. Tools: Python 3.12, ffmpeg with caption support, deno (lets YouTube downloads work)
for pkg in python@3.12 ffmpeg-full deno; do
  if ! brew list --versions "$pkg" >/dev/null 2>&1; then
    echo; echo "Installing $pkg…"
    brew install "$pkg" || fail "Couldn't install $pkg."
  fi
done
export PATH="$(brew --prefix ffmpeg-full)/bin:$(brew --prefix)/bin:$PATH"

# 3. Python packages (re-installed automatically when an update changes them)
PY="$(brew --prefix python@3.12)/bin/python3.12"
if [ ! -x .venv/bin/python ]; then
  echo; echo "Setting up Python…"
  "$PY" -m venv .venv || fail "Couldn't create the Python environment."
fi
SUM="$(shasum requirements.txt | cut -d' ' -f1)"
if [ "$(cat .venv/.requirements 2>/dev/null)" != "$SUM" ]; then
  echo; echo "Installing Python packages…"
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt || fail "Couldn't install the Python packages."
  echo "$SUM" > .venv/.requirements
fi

# 4. Start and open the browser
echo
echo "✅ Starting. Your browser will open at $URL"
echo "   Keep this window open while you use the tool. Close it to stop."
( for _ in $(seq 1 60); do sleep 1; curl -s -o /dev/null "$URL" && open "$URL" && break; done ) &
exec .venv/bin/python app.py
