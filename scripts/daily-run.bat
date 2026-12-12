@echo off
REM Pilgrim Intel - Unified Daily Runner
REM 合并日报：abstract-culture / trendradar / gamehub / horizon（只发一封邮件）
REM 独立频道 申论 / 广西 / 每日一练：2026-11-23 起在 feeds.yaml 里 enabled:false 停用
REM Logs: ..\logs\all.log

set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

REM 用脚本自身位置定位项目根，避免换目录后路径失效
cd /d "%~dp0.."

REM DeepSeek key 只存在用户环境变量里；计划任务或裸 shell 继承不到时从这里补
if "%DEEPSEEK_API_KEY%"=="" (
  for /f "usebackq delims=" %%v in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY','User')"`) do set "DEEPSEEK_API_KEY=%%v"
)

echo [%date% %time%] Pilgrim Intel daily run started >> logs\all.log
python run.py >> logs\all.log 2>&1
set DAILY_RC=%errorlevel%
echo [%date% %time%] Pilgrim Intel daily run completed >> logs\all.log

REM 日报跑完接着生成 30 分钟语音播报（失败不影响日报的退出码）
echo [%date% %time%] Podcast build started >> logs\podcast.log
python -m pilgrim.podcast >> logs\podcast.log 2>&1
echo [%date% %time%] Podcast build finished >> logs\podcast.log

exit /b %DAILY_RC%