@echo off
setlocal
set "SRC=%~dp0"
set "OUT=%SRC%build"
if not exist "%OUT%" mkdir "%OUT%"
if /i "%VSCMD_ARG_TGT_ARCH%"=="x64" goto compile
set "VS_ROOT="
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%VSWHERE%" for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS_ROOT=%%i"
if defined VS_ROOT (
    call "%VS_ROOT%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
    goto compile
)
rem Standalone local toolchain without a registered Visual Studio installation.
set "MSVC=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Tools\MSVC\14.42.34433"
set "SDK=C:\Program Files (x86)\Windows Kits\10"
for /f "delims=" %%i in ('dir /b /on "%SDK%\Include" 2^>nul') do set "SDKVER=%%i"
set "INCLUDE=%MSVC%\include;%SDK%\Include\%SDKVER%\um;%SDK%\Include\%SDKVER%\shared;%SDK%\Include\%SDKVER%\ucrt"
set "LIB=%MSVC%\lib\x64;%SDK%\Lib\%SDKVER%\um\x64;%SDK%\Lib\%SDKVER%\ucrt\x64"
set "PATH=%MSVC%\bin\Hostx64\x64;%PATH%"
:compile
echo Compiling...
if exist "%OUT%\mag_filter.exe" del "%OUT%\mag_filter.exe"
cl.exe /nologo /utf-8 /std:c++17 /O2 /EHsc /MT /W3 /Fo"%OUT%\main.obj" /Fe:"%OUT%\mag_filter.exe" "%SRC%main.cpp" user32.lib /link /SUBSYSTEM:WINDOWS /MACHINE:X64 2>&1
if errorlevel 1 exit /b 1
if exist "%OUT%\mag_filter.exe" (echo BUILD SUCCESS: %OUT%\mag_filter.exe) else (echo BUILD FAILED & exit /b 1)
