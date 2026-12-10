@echo off
rem Astro Copy Trading : relance le bot s'il s'arrete, journal dans bot.log
cd /d "%~dp0.."
:boucle
python -u -m copy_trading.bot >> "%~dp0bot.log" 2>&1
if errorlevel 1 (findstr /c:"tourne deja" "%~dp0bot.log" >nul && exit /b 0)
timeout /t 15 /nobreak >nul
goto boucle
