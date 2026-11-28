@echo off
setlocal

REM ============================================================================
REM GitHub Pages Auto Upload Batch (https://tamago1101.github.io/race_analyzer)
REM Place this .bat file in the folder with your HTML/JSON files and double-click.
REM ============================================================================

cd /d "%~dp0"

echo ========================================================
echo  Uploading latest files to GitHub Pages
echo  Target folder: %CD%
echo ========================================================

REM 1. Check if Git is installed
where git >nul 2>nul
if %errorlevel% neq 0 (
  echo [ERROR] Git is not installed.
  echo Please install Git for Windows from: https://git-scm.com/download/win
  pause
  exit /b 1
)

REM 2. Initialize Git repository if not yet initialized
if not exist ".git" (
  echo [SETUP] Initializing Git repository...
  git init
  git branch -M main
  git remote add origin https://github.com/tamago1101/race_analyzer.git
  echo [SETUP] Fetching remote history...
  git fetch origin main 2>nul
)

REM 3. Create .gitignore to exclude .py and temporary files
if not exist ".gitignore" (
  (
    echo *.py
    echo *.bak
    echo *.tmp
    echo __pycache__/
    echo .DS_Store
    echo Thumbs.db
  ) > .gitignore
)

REM 4. Stage and commit all changes
echo.
echo [1/3] Staging files...
git add -A

set "COMMIT_MSG=Update race analyzer data (%date% %time:~0,8%)"
echo [2/3] Creating commit: %COMMIT_MSG%
git commit -m "%COMMIT_MSG%"

REM 5. Force push to GitHub main branch
echo [3/3] Pushing to GitHub (tamago1101/race_analyzer)...
git push -u origin main --force

if %errorlevel% equ 0 (
  echo.
  echo ========================================================
  echo  UPLOAD COMPLETE!
  echo  Changes will be live in 1-2 minutes at:
  echo  https://tamago1101.github.io/race_analyzer/oracle_race_analyzer.html
  echo  https://tamago1101.github.io/race_analyzer/race_name_pedigree_analyzer.html
  echo ========================================================
) else (
  echo.
  echo [ERROR] Upload failed.
  echo If this is your first run, complete the GitHub login popup in your browser,
  echo then double-click this .bat file again.
)

echo.
pause
endlocal