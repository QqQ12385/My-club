@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

echo ============================================
echo   1/2  运行自动化测试（全程离网，不会发消息）
echo ============================================
".venv\Scripts\python.exe" -m pytest -p no:cacheprovider --junitxml="_test_report.xml" -q
if errorlevel 1 (
  echo.
  echo [警告] 有测试未通过，请查看上方输出
) else (
  echo [OK] 全部测试通过
)

echo.
echo ============================================
echo   2/2  生成接口清单（Markdown + HTML）
echo ============================================
".venv\Scripts\python.exe" "tools\gen_api_report.py"

echo.
echo 产物位置：  ..\文档\接口清单.md   ..\文档\接口清单.html
echo 双击 HTML 即可当答辩展板。
pause
