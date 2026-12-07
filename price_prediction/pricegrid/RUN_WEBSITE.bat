@echo off
cd /d "%~dp0"
python -m pip install -q flask pymongo
python website\price_api.py
pause
