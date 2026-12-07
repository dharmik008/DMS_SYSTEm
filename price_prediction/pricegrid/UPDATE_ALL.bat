@echo off
cd /d "%~dp0"
python -m pip install -q openpyxl pymongo
python update_all.py
pause
