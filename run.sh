#!/usr/bin/env bash
# One-click launcher for Trackify on macOS/Linux: run `bash run.sh`
set -e
cd "$(dirname "$0")"

PY=$(command -v python3 || command -v python || true)
if [ -z "$PY" ]; then
  echo "Python is not installed. Install Python 3.11+ from https://www.python.org/downloads/"
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment..."
  "$PY" -m venv .venv
fi

echo "Installing dependencies (first run takes a minute)..."
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt

[ -f .env ] || cp .env.example .env

echo "Preparing database..."
.venv/bin/python manage.py migrate --noinput

echo
echo "============ DEMO LOGINS (new passwords each launch) ============"
.venv/bin/python manage.py seed_demo
echo "================================================================="
echo
echo "Opening http://127.0.0.1:8000/  (refresh the page if it is blank)"
echo "Press Ctrl+C to stop the server."
( sleep 2; (open http://127.0.0.1:8000/ || xdg-open http://127.0.0.1:8000/) >/dev/null 2>&1 ) &
.venv/bin/python manage.py runserver 127.0.0.1:8000
