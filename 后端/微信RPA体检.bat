@echo off
chcp 936 >nul
cd /d %~dp0
echo ============================================================
echo   微信 RPA 一键体检（微信已登录时运行，无需关闭任何系统开关）
echo ============================================================
echo.

echo [1/2] 补齐依赖（已装的会跳过）...
.venv\Scripts\python.exe -m pip install -U wechatauto-replica -i https://mirrors.aliyun.com/pypi/simple --quiet
echo.

echo [2/2] 运行体检...
.venv\Scripts\python.exe tools_wx_rpa_check.py
echo.
echo 体检日志同时写入：_wx_rpa_check.txt
pause
