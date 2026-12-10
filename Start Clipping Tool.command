#!/bin/bash
# Double-click this file to start the Clipping Tool on a Mac.
# The first start installs everything it needs (about 5 minutes, once). Nothing is installed outside this folder.

cd "$(dirname "$0")" || exit 1
APP="$PWD"
TOOLS="$APP/.tools"
UV_VERSION="0.13.9"
export PYTHONUTF8=1 UV_PYTHON_INSTALL_DIR="$TOOLS/python" UV_CACHE_DIR="$TOOLS/cache" UV_NO_CONFIG=1 \
       UV_PYTHON_PREFERENCE=only-managed UV_LINK_MODE=copy

fail() {
  echo
  echo "  ✖ $1"
  echo "  Check that you're connected to the internet, then double-click \"Start Clipping Tool\" again."
  echo "  (If it keeps happening, see \"START HERE.html\" → Problems.)"
  echo
  read -r -p "  Press Enter to close this window. " _
  exit 1
}

clear
echo
echo "  ▶ Clipping Tool"
echo

# 1. A small helper (uv) that installs Python and the tool's parts. Downloaded from its official release and
#    checked against its published fingerprint, so a damaged or altered download is never used.
if [ ! -x "$TOOLS/uv" ]; then
  echo "  First start: getting everything ready. This happens only once and takes about 5 minutes."
  echo
  case "$(uname -m)" in
    arm64)  TARGET="aarch64-apple-darwin"; SUM="5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca" ;;
    x86_64) TARGET="x86_64-apple-darwin";  SUM="617a3211261b0fc739562f0071aa34e9739797c510208ede8e2977c30903d041" ;;
    *) fail "This Mac's processor isn't supported." ;;
  esac
  mkdir -p "$TOOLS"
  ARCHIVE="$TOOLS/uv.tar.gz"
  curl -fL --progress-bar -o "$ARCHIVE" \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$TARGET.tar.gz" || fail "Couldn't download the setup helper."
  if ! echo "$SUM  $ARCHIVE" | shasum -a 256 -c - >/dev/null 2>&1; then
    rm -f "$ARCHIVE"; fail "The download was damaged. Please try again."
  fi
  tar xzf "$ARCHIVE" -C "$TOOLS" --strip-components 1 || fail "Couldn't unpack the setup helper."
  rm -f "$ARCHIVE"
fi
UV="$TOOLS/uv"

# 2. Python, just for this tool (re-created if the folder was moved).
if [ ! -x .venv/bin/python ] || [ "$(cat .venv/location.txt 2>/dev/null)" != "$APP" ] || ! .venv/bin/python -c "" 2>/dev/null; then
  echo "  Installing Python for the tool…"
  "$UV" venv --clear --python 3.12 .venv -q || fail "Couldn't set up Python."
  printf '%s' "$APP" > .venv/location.txt
fi

# 3. The tool's parts (quick when they're already installed).
echo "  Checking the tool's parts…"
"$UV" pip install -q --python .venv/bin/python -r requirements.txt || fail "Couldn't install the tool's parts."
# YouTube changes often, and older downloaders stop working: always get the newest one (skipped if offline).
"$UV" pip install -q --python .venv/bin/python --upgrade yt-dlp yt-dlp-ejs >/dev/null 2>&1 || true

# 4. Start. The browser opens by itself.
.venv/bin/python app.py --open
CODE=$?
if [ $CODE -ne 0 ]; then
  echo
  echo "  The tool stopped with an error (shown above)."
  read -r -p "  Press Enter to close this window. " _
fi
