@echo off
setlocal DisableDelayedExpansion
set "DAFEIYU_VS="
for /f "usebackq delims=" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "DAFEIYU_VS=%%i"
if not defined DAFEIYU_VS exit /b 1
call "%DAFEIYU_VS%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
cmake -P "%~dp0openjpeg.cmake" || exit /b 1
cl /nologo /std:c++17 /DOPJ_STATIC /Iopenjpeg-2.5.4/src/lib/openjp2 /Iopj/src/lib/openjp2 /O2 /MT /EHsc /W4 /D_WIN32_WINNT=0x0A00 /Fe:decode.exe "%~dp0media.cpp" /link opj\bin\openjp2.lib ole32.lib windowscodecs.lib shlwapi.lib mfplat.lib mfreadwrite.lib mfuuid.lib delayimp.lib /DELAYLOAD:mfplat.dll /DELAYLOAD:mfreadwrite.dll
if errorlevel 1 exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /D_WIN32_WINNT=0x0A00 /Fe:pdf.exe "%~dp0pdf.cpp" /link windowsapp.lib
exit /b %errorlevel%
