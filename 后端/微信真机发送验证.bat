@echo off
chcp 936 >nul
cd /d "%~dp0"
echo ============================================================
echo   微信真机 RPA 发送验证
echo ============================================================
echo.
echo   【准备】先手动点一下微信窗口，让它在最前面。
echo   【注意】下面开始后 10 秒内不要动鼠标键盘，
echo           一动焦点就会被别的窗口抢走，RPA 会截错图。
echo.
pause
echo.
.venv\Scripts\python.exe tools_wx_send_real.py %*
echo.
echo ------------------------------------------------------------
echo 日志已写入 _wx_send_real.txt
pause
