@echo off
taskkill /IM gift_ledger.exe /F
if errorlevel 1 echo 程序未在运行，或进程名不匹配。
pause
