@echo off
taskkill /IM 人情帐.exe /F
if errorlevel 1 echo 程序未在运行，或进程名不匹配。
pause
