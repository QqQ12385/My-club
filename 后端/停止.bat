@echo off
chcp 936 >nul
echo ================================
echo  统一消息管理后端 - 停止
echo ================================
set FOUND=0
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8080" ^| findstr "LISTENING"') do (
  echo 结束进程 PID=%%p ...
  taskkill /F /PID %%p >nul 2>&1
  set FOUND=1
)
if "%FOUND%"=="0" (
  echo 没有发现占用 8080 的后端进程。
) else (
  echo 已停止。端口 8080 已释放。
)
echo.
pause
