@echo off
REM Double-click launcher for NextLeg. Runs run.ps1 with an execution policy
REM bypass so no manual PowerShell configuration is required.
powershell -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
