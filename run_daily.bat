@echo off
rem law-watch : Windows Task Scheduler (company PC / shared folder option)
rem Change OUT_DIR to a shared folder if the team should open it, e.g. \\server\share\law-watch
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set LAW_OC=samwooehs
set LAWMAKING_OC=
set OUT_DIR=docs
if not exist logs mkdir logs
python law_watch.py --no-mail --out "%OUT_DIR%" >> logs\run.log 2>&1
