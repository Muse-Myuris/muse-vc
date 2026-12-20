@echo off
cd /d %USERPROFILE%\myuris-vc-test
title Myuris VC
echo Myuris VC starting. Ctrl+C to stop.
.venv\Scripts\python.exe stage3b_pc.py
pause
