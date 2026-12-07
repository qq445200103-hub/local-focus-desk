@echo off
cd /d "%~dp0"
echo Starting local preview: http://localhost:8765/
echo Keep this window open. Press Ctrl+C to stop.
python server.py
echo Preview stopped. See the message above for details.
pause
