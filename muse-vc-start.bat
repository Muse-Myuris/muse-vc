@echo off
rem muse-vc startup sample. Editing required before first use:
rem   1. Create muse-vc.local.bat next to this file with:
rem        set MUSE_VC_BIND=(this PC's Tailscale IP)
rem        set MUSE_VC_TOKEN=(generated token)
rem      muse-vc.local.bat is gitignored; never commit it.
rem      (Old MYURIS_VC_BIND / MYURIS_VC_TOKEN names are also accepted.)
rem   2. For headphone monitoring, add: --monitor (device name or index)
rem      to the python line below.
cd /d %~dp0
if exist muse-vc.local.bat call muse-vc.local.bat
if "%MUSE_VC_BIND%"=="" set MUSE_VC_BIND=%MYURIS_VC_BIND%
if "%MUSE_VC_TOKEN%"=="" set MUSE_VC_TOKEN=%MYURIS_VC_TOKEN%
if "%MUSE_VC_BIND%"=="" (
  echo MUSE_VC_BIND is not set. Create muse-vc.local.bat first.
  pause
  exit /b 1
)
if "%MUSE_VC_TOKEN%"=="" (
  echo MUSE_VC_TOKEN is not set. Create muse-vc.local.bat first.
  pause
  exit /b 1
)
title Muse VC
echo Muse VC starting. Ctrl+C to stop.
.venv\Scripts\python.exe stage3b_pc.py
pause
