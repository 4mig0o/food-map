@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 设置 B 站更新
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0设置B站更新.ps1"
if errorlevel 1 (
  echo 启动失败，请检查 PowerShell 环境。
  pause
)
