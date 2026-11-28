@echo off
setlocal

REM ============================================================================
REM GitHub Pages Overwrite-Only Upload Batch
REM Target: https://tamago1101.github.io/race_analyzer
REM Adds/updates files in this folder WITHOUT deleting remote files not present
REM in this folder.
REM ============================================================================

cd /d "%~dp0"

echo ========================================================
echo  Uploading / Updating files to GitHub Pages (no-delete)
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

REM 2. Create .gitignore to exclude .py and temporary files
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

REM 3. Initialize Git repository if not yet initialized
set "NEED_RESET_TO_REMOTE=0"
if not exist ".git" (
echo [SETUP] Initializing Git repository...
git init
git branch -M main
git remote add origin https://github.com/tamago1101/race_analyzer.git
set "NEED_RESET_TO_REMOTE=1"
)

REM 4. Fetch remote history and sync without deleting remote-only files
echo.
echo [1/4] Fetching remote history from GitHub...
git fetch origin main >nul 2>nul
if %errorlevel% equ 0 (
if "%NEED_RESET_TO_REMOTE%"=="1" (
git reset --soft origin/main >nul 2>nul
) else (
git pull --rebase --autostash origin main
if %errorlevel% neq 0 (
echo [WARN] Rebase conflict or history mismatch. Attempting safe merge...
git rebase --abort >nul 2>nul
git merge --no-edit --allow-unrelated-histories origin/main
)
)
)

REM 5. Stage added/modified files ONLY (--ignore-removal prevents deleting files)
echo [2/4] Staging added and updated files only (no deletions)...
git add --ignore-removal .

git diff --cached --quiet
if %errorlevel% equ 0 (
echo [INFO] No file additions or updates detected. Nothing to push.
echo.
pause
endlocal
exit /b 0
)

set "COMMIT_MSG=Update race analyzer files (%date% %time:~0,8%)"
echo [3/4] Creating commit: %COMMIT_MSG%
git commit -m "%COMMIT_MSG%"

REM 6. Push updates to GitHub main branch (normal push without --force)
echo [4/4] Pushing updates to GitHub (tamago1101/race_analyzer)...
git push -u origin main

if %errorlevel% equ 0 (
echo.
echo ========================================================
echo  UPLOAD COMPLETE (Existing files preserved)!
echo  Changes will be live in 1-2 minutes at:
echo  https://tamago1101.github.io/race_analyzer/oracle_race_analyzer.html
echo  https://tamago1101.github.io/race_analyzer/race_name_pedigree_analyzer.html
echo ========================================================
) else (
echo.
echo [ERROR] Push failed.
echo If this is your first run, check your GitHub login/token,
echo or resolve any merge message above and run again.
)

echo.
pause
endlocal