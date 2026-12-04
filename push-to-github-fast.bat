@echo off
echo ========================================
echo SuperAgent - Quick Push to GitHub
echo (Skips large unnecessary files)
echo ========================================
echo.

REM Check if git is installed
git --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Git is not installed!
    pause
    exit /b 1
)

echo Cleaning up old git config...
if exist ".git" (
    rmdir /s /q .git
)

echo Initializing fresh Git repository...
git init
echo.

echo Adding essential files only (skipping dist/, logs/, etc.)...
git add .gitignore
git add *.py
git add *.md
git add *.txt
git add *.json
git add *.bat
git add Procfile
git add runtime.txt
git add render.yaml
git add .env.example
git add auth.py
git add config.py
git add github_storage.py
git add MasterDashboard.py
git add ui/master_dashboard.html
git add core/*.py
git add banks/*.py
git add assets/*.js
git add assets/*.css
echo.

echo Creating commit...
git commit -m "Master Dashboard - Deployment ready"
echo.

echo ========================================
echo NOW CREATE YOUR GITHUB REPOSITORY
echo ========================================
echo.
echo 1. Open: https://github.com/new
echo 2. Repository name: superagent-master-app
echo 3. Make it Public
echo 4. DON'T check Add README
echo 5. Click Create repository
echo.
echo 6. After creating, copy the URL that looks like:
echo    https://github.com/Russ00028/superagent-master-app.git
echo.
pause

set /p REPO_URL="Paste repository URL here: "

echo.
echo Connecting to GitHub...
git remote add origin %REPO_URL%
git branch -M main

echo.
echo Pushing to GitHub (may take 1-2 minutes)...
git push -u origin main

echo.
echo ========================================
echo SUCCESS! Code is on GitHub!
echo ========================================
echo.
echo Next: Deploy to Render.com!
echo.
pause
