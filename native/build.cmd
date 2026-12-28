@echo off
setlocal
cd /d "%~dp0"
if not defined FML_BUILD_DIR set "FML_BUILD_DIR=%~dp0build\release"
cmake -S . -B "%FML_BUILD_DIR%" -DCMAKE_TRY_COMPILE_CONFIGURATION=Release -G "Visual Studio 17 2022" -A x64 %* || exit /b 1
cmake --build "%FML_BUILD_DIR%" --config Release || exit /b 1
cmake --install "%FML_BUILD_DIR%" --config Release --prefix .
