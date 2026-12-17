@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "ENV_DIR=env"
set "FORCE_SETUP=0"
if /i "%~1"=="--setup" set "FORCE_SETUP=1"

if not exist "%ENV_DIR%\vocabgo_bot.py" (
    echo [错误] 当前目录缺少 %ENV_DIR%\vocabgo_bot.py，请解压整个压缩包后再运行。
    if /i not "%~1"=="--offline" pause
    exit /b 1
)

if "%FORCE_SETUP%"=="0" (
    if exist "%ENV_DIR%\.venv\Scripts\python.exe" (
        "%ENV_DIR%\.venv\Scripts\python.exe" -c "import uiautomation, pyaudiowpatch, numpy" >nul 2>&1
        if not errorlevel 1 goto :env_ready
    )
)

echo.
if "%FORCE_SETUP%"=="1" (
    echo ========================================
    echo   正在重新配置 / 修复词达人运行环境...
    echo ========================================
) else (
    echo ========================================
    echo   首次运行或环境缺失，正在一键自动配置...
    echo ========================================
)
echo   全程全自动完成，无需任何手动 pip 命令：
echo   检测 Python -^> 创建独立环境 %ENV_DIR%\.venv -^> 多源自动装好依赖与听音识别
echo   首次约需 1~3 分钟，期间请保持联网、不要关闭窗口。
echo.

echo [1/3] 检测 Python 3.10+ 环境...
call :find_python
if errorlevel 1 (
    call :auto_install_python
    if not errorlevel 1 call :find_python
)
if errorlevel 1 (
    where winget >nul 2>&1
    if not errorlevel 1 (
        echo       尝试通过 winget 安装 Python 3.12（请耐心等待）...
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent
        call :find_python
    )
)

if errorlevel 1 (
    echo.
    echo [错误] 未能自动安装 Python 3.10+。
    echo 请按以下 3 步操作后再重新双击 运行.bat（无需输入任何命令行）：
    echo   1. 打开 https://www.python.org/downloads/ 下载并运行安装包
    echo   2. 安装首页务必勾选底部 "Add python.exe to PATH"
    echo   3. 安装完成后重新双击 运行.bat 即可
    echo.
    if /i not "%~1"=="--offline" pause
    exit /b 1
)

echo       已检测到 Python：%SYS_PY%

echo [2/3] 创建/复用独立运行环境 ^(%ENV_DIR%\.venv^)...
if not exist "%ENV_DIR%\.venv\Scripts\python.exe" (
    %SYS_PY% -m venv "%ENV_DIR%\.venv"
    if errorlevel 1 (
        echo [错误] 创建虚拟环境 %ENV_DIR%\.venv 失败。
        if /i not "%~1"=="--offline" pause
        exit /b 1
    )
    echo       已创建 %ENV_DIR%\.venv 独立环境。
) else (
    echo       已存在 %ENV_DIR%\.venv，直接复用。
)

"%ENV_DIR%\.venv\Scripts\python.exe" -m pip --version >nul 2>&1
if errorlevel 1 (
    echo       正在补装 pip 模块...
    "%ENV_DIR%\.venv\Scripts\python.exe" -m ensurepip --upgrade >nul 2>&1
)

echo [3/3] 一键安装核心依赖与本地听音识别模块（自动切换国内镜像）...
if not exist "%ENV_DIR%\data" mkdir "%ENV_DIR%\data"
call :pip_install_req
if errorlevel 1 (
    echo.
    echo [错误] 全部镜像源与默认 PyPI 均安装失败，请检查网络连接（或关闭代理冲突）后重新双击 运行.bat。
    if /i not "%~1"=="--offline" pause
    exit /b 1
)

echo       尝试安装本地 Whisper 语音兜底（首次听音可自动离线识别）...
call :pip_install_whisper
if errorlevel 1 (
    echo [提示] Whisper 选装包未能安装（日志见 %ENV_DIR%\data\pip_whisper.log），将使用 Windows 内置语音 + 人工兜底（不影响其他题型）。
) else (
    echo       正在预下载本地离线语音模型 tiny.en（约 75MB，走国内镜像，仅首次需要）...
    "%ENV_DIR%\.venv\Scripts\python.exe" "%ENV_DIR%\audio_asr.py" --prepare-whisper
    if errorlevel 1 (
        echo [提示] 离线语音模型暂未下载成功，可稍后在菜单选 3 一键补装（不影响其他题型）。
    )
)

echo       正在核验核心模块是否可正常导入...
"%ENV_DIR%\.venv\Scripts\python.exe" -c "import uiautomation, pyaudiowpatch, numpy" >nul 2>&1
if errorlevel 1 (
    echo [错误] 依赖导入校验未通过，请检查网络或重新运行 运行.bat --setup。
    if /i not "%~1"=="--offline" pause
    exit /b 1
)

if "%FORCE_SETUP%"=="1" (
    "%ENV_DIR%\.venv\Scripts\python.exe" "%ENV_DIR%\vocabgo_bot.py" --check-env
    echo.
    echo 环境配置完成！以后直接双击 运行.bat 即可启动。
    pause
    exit /b 0
)
echo.
echo 环境准备完成，正在做启动前检测并启动主程序...
echo.

:env_ready
set "PY_EXE=%ENV_DIR%\.venv\Scripts\python.exe"
if /i "%~1"=="--check" (
    "%PY_EXE%" "%ENV_DIR%\vocabgo_bot.py" --check-env
    set "CHK_CODE=%errorlevel%"
    echo.
    pause
    exit /b %CHK_CODE%
)
echo [环境检测] Python 与核心依赖正常，正在做启动自检...
if not exist "%ENV_DIR%\data" mkdir "%ENV_DIR%\data"
"%PY_EXE%" -B -m unittest discover -s "%ENV_DIR%" -p "test_*.py" -q >"%ENV_DIR%\data\offline_check.txt" 2>&1
if errorlevel 1 (
    echo [停止] 启动自检未通过，详情见 %ENV_DIR%\data\offline_check.txt
    type "%ENV_DIR%\data\offline_check.txt"
    if /i not "%~1"=="--offline" pause
    exit /b 1
)
if /i "%~1"=="--offline" (
    type "%ENV_DIR%\data\offline_check.txt"
    exit /b 0
)
if /i "%~1"=="--resume" (
    "%PY_EXE%" "%ENV_DIR%\vocabgo_bot.py" --menu --auto-start
    set "EXIT_CODE=%errorlevel%"
    if not "%EXIT_CODE%"=="0" (
        echo.
        echo [错误] 程序退出，返回码 %EXIT_CODE%。
        pause
        exit /b %EXIT_CODE%
    )
    exit /b 0
)
"%PY_EXE%" "%ENV_DIR%\vocabgo_bot.py" --menu %*
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [错误] 程序退出，返回码 %EXIT_CODE%。
    pause
    exit /b %EXIT_CODE%
)
exit /b 0

:pip_install_req
echo       尝试清华镜像安装核心依赖...
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input -r "%ENV_DIR%\requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
if not errorlevel 1 exit /b 0
echo [提示] 清华源失败，切换阿里云镜像...
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input -r "%ENV_DIR%\requirements.txt" -i https://mirrors.aliyun.com/pypi/simple --trusted-host mirrors.aliyun.com
if not errorlevel 1 exit /b 0
echo [提示] 阿里云源失败，切换腾讯云镜像...
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input -r "%ENV_DIR%\requirements.txt" -i https://mirrors.cloud.tencent.com/pypi/simple --trusted-host mirrors.cloud.tencent.com
if not errorlevel 1 exit /b 0
echo [提示] 国内镜像均失败，尝试默认 PyPI 源...
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input -r "%ENV_DIR%\requirements.txt"
exit /b %errorlevel%

:pip_install_whisper
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input "faster-whisper>=1.1.0" -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn >"%ENV_DIR%\data\pip_whisper.log" 2>&1
if not errorlevel 1 exit /b 0
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input "faster-whisper>=1.1.0" -i https://mirrors.aliyun.com/pypi/simple --trusted-host mirrors.aliyun.com >>"%ENV_DIR%\data\pip_whisper.log" 2>&1
if not errorlevel 1 exit /b 0
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input "faster-whisper>=1.1.0" -i https://mirrors.cloud.tencent.com/pypi/simple --trusted-host mirrors.cloud.tencent.com >>"%ENV_DIR%\data\pip_whisper.log" 2>&1
if not errorlevel 1 exit /b 0
"%ENV_DIR%\.venv\Scripts\python.exe" -m pip install --prefer-binary --disable-pip-version-check --no-input "faster-whisper>=1.1.0" >>"%ENV_DIR%\data\pip_whisper.log" 2>&1
exit /b %errorlevel%

:auto_install_python
set "PY_INSTALLER=%TEMP%\vocabgo_py312.exe"
if exist "%PY_INSTALLER%" del /f /q "%PY_INSTALLER%" >nul 2>&1
echo       未检测到 Python，正在自动下载 Python 3.12 安装包（约 25MB，多源自动切换）...
where curl >nul 2>&1
if not errorlevel 1 (
    for %%U in (
        "https://mirrors.huaweicloud.com/python/3.12.8/python-3.12.8-amd64.exe"
        "https://mirrors.aliyun.com/python-release/windows/python-3.12.8-amd64.exe"
        "https://registry.npmmirror.com/-/binary/python/3.12.8/python-3.12.8-amd64.exe"
        "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
    ) do (
        if not exist "%PY_INSTALLER%" (
            curl.exe -fL --ssl-no-revoke --connect-timeout 15 --max-time 180 %%U -o "%PY_INSTALLER%"
            if errorlevel 1 if exist "%PY_INSTALLER%" del /f /q "%PY_INSTALLER%" >nul 2>&1
            if exist "%PY_INSTALLER%" for %%S in ("%PY_INSTALLER%") do if %%~zS LSS 10000000 del /f /q "%PY_INSTALLER%" >nul 2>&1
        )
    )
)
if not exist "%PY_INSTALLER%" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; foreach ($u in @('https://mirrors.huaweicloud.com/python/3.12.8/python-3.12.8-amd64.exe','https://mirrors.aliyun.com/python-release/windows/python-3.12.8-amd64.exe','https://registry.npmmirror.com/-/binary/python/3.12.8/python-3.12.8-amd64.exe','https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe')) { try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -Uri $u -OutFile '%PY_INSTALLER%'; if ((Get-Item '%PY_INSTALLER%').Length -gt 10000000) { exit 0 }; Remove-Item '%PY_INSTALLER%' -Force -ErrorAction SilentlyContinue } catch {} }; exit 1" >nul 2>&1
)
if not exist "%PY_INSTALLER%" exit /b 1
echo       正在静默安装 Python 3.12（约 30 秒，请勿关闭窗口）...
start /wait "" "%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0
del /f /q "%PY_INSTALLER%" >nul 2>&1
exit /b 0

:find_python
set "SYS_PY="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3"
    exit /b 0
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=python"
    exit /b 0
)
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    set SYS_PY="%LocalAppData%\Programs\Python\Python312\python.exe"
    exit /b 0
)
for /d %%d in ("%LocalAppData%\Programs\Python\Python3*" "C:\Program Files\Python3*" "C:\Python3*" "%UserProfile%\miniconda3" "%UserProfile%\anaconda3") do (
    if exist "%%~d\python.exe" (
        "%%~d\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 (
            set SYS_PY="%%~d\python.exe"
            exit /b 0
        )
    )
)
exit /b 1
