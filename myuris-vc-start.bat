@echo off
cd /d %USERPROFILE%\muse-vc-test
title Muse VC
echo Muse VC starting. Ctrl+C to stop.
.venv\Scripts\python.exe stage3b_pc.py
pause
