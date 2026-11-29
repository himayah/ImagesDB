@echo off
rem Launches imgdb-gui, activating the project's virtual environment first.
rem Works regardless of the current directory (even when double-clicked),
rem since it always resolves paths relative to this file's own location.
cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" goto :activate

echo [imgdb-gui] Virtual environment not found: .venv\Scripts\activate.bat
echo [imgdb-gui] Set it up first, following CLI_Manual chapter 2.
pause
exit /b 1

:activate
echo [imgdb-gui] Activating virtual environment...
call .venv\Scripts\activate.bat
rem Works around a known WebView2/Chromium issue where GPU-accelerated rendering
rem conflicts with the NVIDIA overlay (GeForce Experience) and other GPU hooks,
rem causing the window to flicker and never settle. The app's UI is simple
rem enough that software rendering has no noticeable downside.
set WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-gpu
echo [imgdb-gui] Starting imgdb-gui. A separate window should open shortly.
echo [imgdb-gui] This console window stays open while imgdb-gui is running.
rem Call the venv's own executable by its explicit path, never by the bare
rem command name: a bare "imgdb-gui" here would match THIS batch file's own
rem name first (cmd.exe searches the current directory before PATH when
rem running a line from inside a batch file), causing infinite self-recursion.
call "%~dp0.venv\Scripts\imgdb-gui.exe"

echo.
echo [imgdb-gui] imgdb-gui has exited (code %errorlevel%). See any messages above.
pause
