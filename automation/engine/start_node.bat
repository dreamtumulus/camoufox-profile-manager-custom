@echo off
rem 成员机程序（多机）。第一次：start_node.bat --server http://面板那台的局域网IP:8766 --name pc2 --token 令牌
rem 参数会存进 node.json，以后直接双击。成员机程序自己的代码更新后会退出（返回码 3），这里自动重新拉起。
chcp 65001 >nul
cd /d %~dp0
set PY=python
if exist .venv\Scripts\python.exe set PY=.venv\Scripts\python.exe
:loop
%PY% node_worker.py %*
if %errorlevel%==3 goto loop
echo 成员机程序退出了（返回码 %errorlevel%）
pause
