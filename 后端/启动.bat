@echo off
chcp 936 >nul
cd /d %~dp0
set PYTHONIOENCODING=utf-8
echo ================================
echo  统一消息管理后端 - 启动中...
echo  页面: http://localhost:8080
echo  API : http://localhost:8080/api
echo  WS  : ws://localhost:8080/ws
echo ================================

if not exist .venv (
  echo 首次运行：创建虚拟环境并安装依赖，约 1-3 分钟，请勿关闭窗口...
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)

rem 旧实例没关干净时，新实例会因端口被占直接失败，这里先提醒
netstat -ano | findstr ":8080" | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo.
  echo [提示] 8080 端口已被占用，说明已有一个后端在运行。
  echo        可直接打开 http://localhost:8080
  echo        要重启：先双击 停止.bat，再双击本文件。
  echo.
  timeout /t 8 >nul
)

echo 正在启动，看到 "Application startup complete" 后再刷新浏览器...
echo 本窗口关闭 = 后端停止，演示期间请不要关。
echo.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8080
echo.
echo [已退出] 后端进程结束。若上方有红字报错，把报错内容截图发给开发者。
pause
