@echo off
rem Start "Invasive Plants" VK bot (Windows).
rem The bot runs while this window is open. Stop: Ctrl+C or close the window.
chcp 65001 >nul
cd /d "%~dp0"

uv --version >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv not found. Install it: powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
    pause
    exit /b 1
)

if not exist .env (
    echo [ERROR] .env file not found. Copy .env.example to .env and fill VK_GROUP_TOKEN and VK_GROUP_ID.
    pause
    exit /b 1
)

echo Starting bot "Invasive Plants" ...
echo Logs are also written to logs\bot.log
echo.

uv run python -m invasive_bot

echo.
echo Bot stopped (exit code %errorlevel%).
pause
