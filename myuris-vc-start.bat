@echo off
rem muse-vc startup sample. Editing required before first use:
rem   1. Create muse-vc.local.bat next to this file with:
rem        set MYURIS_VC_BIND=(this PC's Tailscale IP)
rem        set MYURIS_VC_TOKEN=(generated token)
rem      muse-vc.local.bat is gitignored; never commit it.
rem   2. For headphone monitoring, add: --monitor (device name or index)
rem      to the python line below.
cd /d %~dp0
if exist muse-vc.local.bat call muse-vc.local.bat
if "%MYURIS_VC_BIND%"=="" (
  echo MYURIS_VC_BIND is not set. Create muse-vc.local.bat first.
  pause
  exit /b 1
)
if "%MYURIS_VC_TOKEN%"=="" (
  echo MYURIS_VC_TOKEN is not set. Create muse-vc.local.bat first.
  pause
  exit /b 1
)
title Muse VC
echo Muse VC starting. Ctrl+C to stop.
.venv\Scripts\python.exe stage3b_pc.py
pause
