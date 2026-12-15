@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "CSC=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%SystemRoot%\Microsoft.NET\Framework\v2.0.50727\csc.exe"
if not exist "%CSC%" (
  echo Compilateur .NET Framework introuvable.
  pause
  exit /b 1
)
if not exist "destination.txt" copy /-y "destination.exemple.txt" "destination.txt" >nul
"%CSC%" /nologo /target:exe /reference:System.ServiceProcess.dll /platform:x86 /out:"Envoi.exe" "Envoi.cs"
if errorlevel 1 (
  echo Compilation impossible. Verifiez que le programme est ferme.
  pause
  exit /b 1
)
"Envoi.exe" --menu
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
