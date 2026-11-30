@echo off
title PEMS ACADEMY SERVER
cd /d "C:\Users\bb\.gemini\antigravity\scratch\pems-academy"
echo ========================================================
echo             STARTING PEMS ACADEMY SYSTEM
echo ========================================================
echo.
echo Opening Web Admin in your browser...
start "" http://localhost:5000
echo Server is running. Do not close this black window while using the app!
echo.
python app.py
pause
