@echo off
rem Launches imgdb-gui in English mode, then closes this console window immediately.
rem Works regardless of the current directory (even when double-clicked),
rem since it always resolves paths relative to this file's own location.
rem Equivalent to run_imgdb_gui.bat (English is the default when --lang is omitted);
rem this file exists to make the language choice explicit alongside run_imgdb_gui_ja.bat.
cd /d "%~dp0"

if exist ".venv\Scripts\imgdb-gui.exe" goto :launch

echo [imgdb-gui] Virtual environment not found: .venv\Scripts\imgdb-gui.exe
echo [imgdb-gui] Set it up first, following CLI_Manual_EN chapter 2.
pause
exit /b 1

:launch
rem Works around a known WebView2/Chromium issue where GPU-accelerated rendering
rem conflicts with the NVIDIA overlay (GeForce Experience) and other GPU hooks,
rem causing the window to flicker and never settle. The app's UI is simple
rem enough that software rendering has no noticeable downside.
set WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-gpu
rem imgdb-gui.exe is a GUI-subsystem executable (pyproject.toml's gui-scripts,
rem not scripts): it never opens its own console window, by design. START
rem launches it as a separate, independent process and returns immediately
rem instead of waiting for it to exit, so THIS console window (the one that
rem opened when this batch file itself was double-clicked) can close right
rem away rather than staying open for imgdb-gui's whole lifetime. The first
rem "" is START's own (empty) window-title argument, required whenever the
rem target path itself is quoted.
rem Call the venv's own executable by its explicit path, never by the bare
rem command name: a bare "imgdb-gui" here would match THIS batch file's own
rem name first (cmd.exe searches the current directory before PATH when
rem running a line from inside a batch file), causing infinite self-recursion.
start "" "%~dp0.venv\Scripts\imgdb-gui.exe" --lang en
