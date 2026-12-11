@echo off
rem Double-click to open the Commit queue page in your browser.
cd /d "%~dp0.."
python -I scripts\commit_queue_ui.py
