; SixCoder 安装器自定义逻辑（electron-builder NSIS include）
;
; 2026-11-20 用户口径："变成一个 exe，双击安装需要的所有必要启动软件；工具链用户自己调用
; 就不强制安装；整个程序可以通过控制面板卸载，而且不要有残留；可选要不要保留仓库的历史
; 给个勾选框。"
;
; 对应实现：
;   1) 安装可选页：Ollama / 默认模型 —— **默认都不勾**（工具链交给用户自己调）。
;      内置 Python + 运行时依赖随安装包一起落盘，用户零操作，不需要装 Python。
;   2) 卸载可选页：一个「保留本地运行数据」勾选框，**默认勾选**。
;      勾选 = 只删程序本体与缓存，夜班日志/任务历史/密钥原样留着（重装接着用）；
;      不勾   = 连本地数据一起清掉，做到彻底无残留。
;      无论勾不勾，**用户的项目仓库（源码 + .git 历史 + .sixcoder）都不在安装目录里，
;      永远不删** —— 这里连路径都不碰。
;   3) 卸载顺序：停程序 → 停本安装目录下的内置 Python 进程（夜班可能还在跑）→
;      删快捷方式/注册表/开机自启 → 按勾选决定是否删数据目录。
;
; 注意：electron-builder 把本文件插在模板最前面（早于 MUI2 / multiUserUi），
; 所以不能用 ${MUI_*} 宏，也不能假设 nsDialogs 已引入；自己引入是安全的（有 include guard）。
; 安装期代码必须包在 !ifndef BUILD_UNINSTALLER 里，否则卸载器编译时会报
; "变量/函数未使用"（makensis -WX 把警告当错误）。

; 许可全文页直接带「我已阅读并同意」勾选框：两页合一，不勾就点不了下一步。
; 必须在 MUI2 的许可页宏展开之前 define，所以放在本文件最顶部（安装器构建期）。
!ifndef BUILD_UNINSTALLER
  !define MUI_LICENSEPAGE_CHECKBOX
  !define MUI_LICENSEPAGE_CHECKBOX_TEXT "我已完整阅读并同意上述《SixCoder 软件许可与免责声明》全部条款（含第四条 AI 生成内容免责、第八条无担保、第九条责任限制、第十条赔偿义务）。不勾选将无法继续安装。"
!endif

!include "nsDialogs.nsh"
!include "LogicLib.nsh"

; ================================================================ 安装期
!ifndef BUILD_UNINSTALLER

Var SC_OllamaFound
Var SC_OllamaHwnd
Var SC_ModelHwnd
Var SC_WantOllama
Var SC_WantModel
Var SC_TitleFont
Var SC_IsUpgrade
Var SC_PyHwnd
Var SC_JavaHwnd
Var SC_GoHwnd
Var SC_MingwHwnd
Var SC_GitHwnd
Var SC_WantPy
Var SC_WantJava
Var SC_WantGo
Var SC_WantMingw
Var SC_WantGit

; 覆盖安装（更新）检测：.$INSTDIR 里已经有程序 → 这是更新，不是首次安装。
; 为什么必须在 .onInit 里判：后面的页面文案、快捷方式创建、清理策略都要看它，
; 而 NSIS 的页面在 Section 之前就画出来了。
!macro customInit
  StrCpy $SC_IsUpgrade "0"
  IfFileExists "$INSTDIR\SixCoder.exe" 0 +2
    StrCpy $SC_IsUpgrade "1"
!macroend

; 许可页的「我已阅读并同意」勾选框由 MUI 原生许可页提供（见 customHeader 里的
; MUI_LICENSEPAGE_CHECKBOX）——许可全文 + 同意勾选**同一页**，不另起一页。
; 用户口径（2026-11-20）："同意的页面和同意许可的勾选框合成一页就行"。
!macro customPageAfterChangeDir
  ; 自定义页只剩一页：自带运行时 + 本地模型（都可选，默认不勾）
  Page custom SixCoderOptCreate SixCoderOptLeave
!macroend

; 单用户安装（perMachine:false）不需要「为谁安装」这一页——跳过它，
; 否则它会插在许可页和目录页之间，显得许可流程被无关页面打断。
!macro customInstallMode
  StrCpy $isForceCurrentInstall "1"
!macroend

; ---------------------------------------------------------------- 可选组件页
Function SixCoderOptCreate
  ; 已装过 Ollama 就标成"已安装"，默认不勾（不重复下载 1.1 GB）
  StrCpy $SC_OllamaFound "0"
  IfFileExists "$LOCALAPPDATA\Programs\Ollama\ollama.exe" 0 +2
    StrCpy $SC_OllamaFound "1"
  IfFileExists "$PROGRAMFILES64\Ollama\ollama.exe" 0 +2
    StrCpy $SC_OllamaFound "1"
  IfFileExists "$PROGRAMFILES\Ollama\ollama.exe" 0 +2
    StrCpy $SC_OllamaFound "1"

  nsDialogs::Create 1018
  Pop $0
  StrCmp $0 "error" 0 +2
    Abort

  CreateFont $SC_TitleFont "Segoe UI" 12 700
  StrCmp $SC_IsUpgrade "1" 0 sc_title_fresh
    ${NSD_CreateLabel} 0 0u 100% 16u "覆盖更新 — 可选组件（本地数据会保留）"
    Pop $1
    Goto sc_title_done
sc_title_fresh:
    ${NSD_CreateLabel} 0 0u 100% 16u "可选组件"
    Pop $1
sc_title_done:
  SendMessage $1 ${WM_SETFONT} $SC_TitleFont 1

  ; 用户口径（2026-11-20）：描述就一句话——勾选=安装，不勾=不安装。
  ; 不再写"不勾=用你自己装好的环境""不装照样跑"这类绕弯话术。
  ${NSD_CreateLabel} 0 18u 100% 22u "下面每一项：勾选 = 装到本机，不勾 = 不装。程序本身要用的 Python 和依赖已随安装包装好，这些只是额外补强；装没装都不影响主程序运行。"
  Pop $0

  ${NSD_CreateLabel} 0 42u 100% 12u "开发运行时（勾选 = 安装，不勾 = 不装；装到 %LOCALAPPDATA%\SixCoder\runtimes，引擎自动识别）"
  Pop $0

  ${NSD_CreateCheckbox} 0 56u 100% 11u "安装 Python 3.13（完整解释器，可建 venv / pip，约 28 MB）"
  Pop $SC_PyHwnd
  ${NSD_Uncheck} $SC_PyHwnd

  ${NSD_CreateCheckbox} 0 70u 100% 11u "安装 JDK 21 LTS（Temurin，带 javac，约 190 MB）"
  Pop $SC_JavaHwnd
  ${NSD_Uncheck} $SC_JavaHwnd

  ${NSD_CreateCheckbox} 0 84u 100% 11u "安装 Go 1.27（官方发行版，自带编译器，约 75 MB）"
  Pop $SC_GoHwnd
  ${NSD_Uncheck} $SC_GoHwnd

  ${NSD_CreateCheckbox} 0 98u 100% 11u "安装 C/C++ 编译器 MinGW-w64 GCC 16（含 gdb，约 120 MB；微软 MSVC 需自行安装）"
  Pop $SC_MingwHwnd
  ${NSD_Uncheck} $SC_MingwHwnd

  ${NSD_CreateCheckbox} 0 112u 100% 11u "安装 Git（MinGit 便携版，约 52 MB；仓库探测/演示仓库/版本历史需要）"
  Pop $SC_GitHwnd
  ${NSD_Uncheck} $SC_GitHwnd

  ${NSD_CreateLabel} 0 126u 100% 12u "本地大模型（勾选 = 安装，不勾 = 不装；装了多一层离线能力，不装也能用远端模型）"
  Pop $0

  ${NSD_CreateCheckbox} 0 140u 100% 11u "安装 Ollama 运行环境（约 1.1 GB）"
  Pop $SC_OllamaHwnd
  StrCmp $SC_OllamaFound "1" 0 sc_ollama_off
    ${NSD_SetText} $SC_OllamaHwnd "Ollama 已安装（勾选 = 重新安装一次，不勾 = 不装）"
    Goto sc_model_cb
sc_ollama_off:
  ${NSD_Uncheck} $SC_OllamaHwnd

sc_model_cb:
  ${NSD_CreateCheckbox} 0 154u 100% 11u "安装默认代码模型 qwen2.5-coder:7b（约 4.7 GB）"
  Pop $SC_ModelHwnd
  ${NSD_Uncheck} $SC_ModelHwnd

  ${NSD_CreateLabel} 0 170u 100% 22u "勾选项会在安装结束后依次安装（独立窗口显示进度，不卡住安装）；不勾的一个都不装。也可随时从开始菜单「SixCoder 环境准备」补装。"
  Pop $0

  nsDialogs::Show
FunctionEnd

Function SixCoderOptLeave
  ${NSD_GetState} $SC_PyHwnd $0
  StrCpy $SC_WantPy $0
  ${NSD_GetState} $SC_JavaHwnd $0
  StrCpy $SC_WantJava $0
  ${NSD_GetState} $SC_GoHwnd $0
  StrCpy $SC_WantGo $0
  ${NSD_GetState} $SC_MingwHwnd $0
  StrCpy $SC_WantMingw $0
  ${NSD_GetState} $SC_GitHwnd $0
  StrCpy $SC_WantGit $0
  ${NSD_GetState} $SC_OllamaHwnd $0
  StrCpy $SC_WantOllama $0
  ${NSD_GetState} $SC_ModelHwnd $0
  StrCpy $SC_WantModel $0
FunctionEnd

!macro customInstall
  ; 覆盖安装（更新）是主路径：用户会反复装新版本，不能让"旧文件被占用"卡住。
  ; electron-builder 的更新流程是「整目录改名到临时区 → 落新文件 → 删旧」，
  ; 只要还有句柄打开着旧文件（界面进程、它拉起的后端、脱离运行的夜班），
  ; 改名就会失败并中止安装。所以先把这三类进程清干净再落盘。
  ; 注意：nsExec::ExecToLog **同步等待命令结束**，taskkill /F 返回时进程已死，
  ; 不需要再 Sleep。旧的 1.2s+0.8s 两次长 Sleep 让文件复制满格后的进度条
  ; 停在 100% 卡住，视觉上就是"进度条跳来跳去"的元凶。
  nsExec::ExecToLog 'taskkill /F /T /IM SixCoder.exe'
  nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and ($$_.ExecutablePath -like ''$INSTDIR*'') } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"'

  ; 更新时不重建可选组件页面上的默认值（都不勾），也不动用户数据。
  ; 本地数据在 %LOCALAPPDATA%\SixCoder，不在 $INSTDIR 里，天然被保留。
  ; 只在 Details 视图写一行，不刷屏（刷屏也会让 SpiderBanner 进度条闪）。
  StrCmp $SC_IsUpgrade "1" 0 sc_fresh
    DetailPrint "覆盖更新：保留本地数据与用户项目仓库"
    Goto sc_links
sc_fresh:
    DetailPrint "全新安装"

sc_links:
  ; 「环境准备」入口：随时可以补装/重装本地模型（幂等）
  CreateShortCut "$SMPROGRAMS\SixCoder 环境准备.lnk" "$INSTDIR\SixCoder.exe" \
    "--env-setup --ollama --model" "" 0 SW_SHOWNORMAL "" "安装本地模型运行时（Ollama）与默认代码模型"

  ; 自带运行时（勾选的才下）：与本地模型一样走独立窗口，不阻塞安装程序。
  ; 装在 %LOCALAPPDATA%\SixCoder\runtimes，覆盖安装不会碰它。
  StrCpy $2 ""
  StrCmp $SC_WantPy "1" 0 +2
    StrCpy $2 "$2 python@3.13"
  StrCmp $SC_WantJava "1" 0 +2
    StrCpy $2 "$2 java@21"
  StrCmp $SC_WantGo "1" 0 +2
    StrCpy $2 "$2 go@1.27"
  StrCmp $SC_WantMingw "1" 0 +2
    StrCpy $2 "$2 mingw@16"
  StrCmp $SC_WantGit "1" 0 +2
    StrCpy $2 "$2 git@2.56.1"
  StrCmp $2 "" sc_skip_runtimes
    DetailPrint "安装自带运行时：$2"
    ; 用 NSIS 原生 Exec 异步启动 GUI 进程：不弹 cmd 控制台黑框。
    ; 原来 cmd /c start 会闪一个黑窗口盖在进度条上，也是"跳"的来源之一。
    Exec '"$INSTDIR\SixCoder.exe" --install-runtime $2'
sc_skip_runtimes:

  ; 勾选了才启动（静默安装 /S 不显示页面 → 变量为空 → 什么都不做，安全）
  StrCmp $SC_WantOllama "1" 0 +2
    Goto sc_do_setup
  StrCmp $SC_WantModel "1" 0 sc_skip_setup

sc_do_setup:
  StrCpy $0 ""
  StrCmp $SC_WantOllama "1" 0 +2
    StrCpy $0 "$0 --ollama"
  StrCmp $SC_WantModel "1" 0 +2
    StrCpy $0 "$0 --model"
  ; 独立进程：4.7 GB 的模型下载不能阻塞安装程序；Exec 不弹 cmd 黑框。
  Exec '"$INSTDIR\SixCoder.exe" --env-setup $0'
  Goto sc_done

sc_skip_setup:
  DetailPrint "未选择本地模型（可稍后从开始菜单「SixCoder 环境准备」安装）"

sc_done:
!macroend

!endif  ; !ifndef BUILD_UNINSTALLER

; ================================================================ 卸载期
!ifdef BUILD_UNINSTALLER

Var SC_KeepDataHwnd
Var SC_KeepData
Var SC_UTitleFont

Function un.SixCoderKeepCreate
  nsDialogs::Create 1018
  Pop $0
  StrCmp $0 "error" 0 +2
    Abort

  CreateFont $SC_UTitleFont "Segoe UI" 12 700
  ${NSD_CreateLabel} 0 0u 100% 18u "卸载前确认：本地运行数据怎么处理"
  Pop $1
  SendMessage $1 ${WM_SETFONT} $SC_UTitleFont 1

  ${NSD_CreateLabel} 0 24u 100% 32u "被卸载的只有 SixCoder 程序本体（界面 + 引擎 + 内置 Python 运行时）和它的缓存。你的项目仓库 —— 源码、.git 提交历史、.sixcoder 账本 —— 不在安装目录里，卸载不会碰它。"
  Pop $0

  ${NSD_CreateCheckbox} 0 62u 100% 12u "保留本地运行数据（夜班日志、任务历史、已保存的远端密钥）"
  Pop $SC_KeepDataHwnd
  ${NSD_Check} $SC_KeepDataHwnd      ; 默认保留：数据比磁盘值钱

  ${NSD_CreateLabel} 0 84u 100% 32u "勾选（推荐）：以后重装能接着上次的进度。不勾选：连本地数据一起清掉，彻底不留残留。"
  Pop $0

  nsDialogs::Show
FunctionEnd

Function un.SixCoderKeepLeave
  ${NSD_GetState} $SC_KeepDataHwnd $0
  StrCpy $SC_KeepData $0
FunctionEnd

!macro customUnWelcomePage
  UninstPage custom un.SixCoderKeepCreate un.SixCoderKeepLeave
!macroend

!macro customUnInstall
  ; 1) 解绑「用户自己点绑定」的 PATH 条目（无论保不保留数据都要清，PATH 是系统状态）。
  ;    内置 Python 还在安装目录里，用 -m core.pathbind 只看清单里 added=True 的目录，
  ;    用户自己加的条目一个都不碰。失败也不能中断卸载。
  nsExec::ExecToLog 'cmd /c cd /d "$INSTDIR\prototype" && "..\\python\\python.exe" -m core.pathbind --home "$LOCALAPPDATA\SixCoder" unbind-all'

  ; 2) 程序本体（/T 连带子进程）
  nsExec::ExecToLog 'taskkill /F /T /IM SixCoder.exe'
  Sleep 1200

  ; 3) 本安装目录下的内置 Python 进程：夜班可能还在脱离运行，不清会锁住文件导致删不净。
  ;    只按 ExecutablePath 过滤，绝不误伤用户自己的 Python 环境。
  nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and ($$_.ExecutablePath -like ''$INSTDIR*'') -and ($$_.Name -like ''python*'') } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"'
  Sleep 800

  ; 4) 快捷方式（含我们自己建的「环境准备」）
  Delete "$DESKTOP\SixCoder.lnk"
  Delete "$SMPROGRAMS\SixCoder.lnk"
  Delete "$SMPROGRAMS\SixCoder 环境准备.lnk"

  ; 5) 任务栏固定项（任务栏图标按 AppUserModelID 缓存）
  Delete "$APPDATA\Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar\SixCoder.lnk"
  DeleteRegKey HKCU "Software\Classes\AppUserModelId\com.sixcoder.desktop"

  ; 6) 开机自启（界面里的「开机自启」开关写的是这个 Run 值）
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "SixCoder"

  ; 7) Electron 自己的缓存/会话数据：无论勾不勾都删（不是"历史"，删了不影响任何东西）
  RMDir /r "$APPDATA\SixCoder"
  RMDir /r "$APPDATA\sixcoder-shell"
  RMDir /r "$LOCALAPPDATA\sixcoder-shell"
  RMDir /r "$LOCALAPPDATA\SixCoder\Cache"
  RMDir /r "$LOCALAPPDATA\SixCoder\GPUCache"
  Delete "$LOCALAPPDATA\SixCoder\*.log"

  ; 8) 按勾选决定本地运行数据（夜班日志/任务历史/密钥）
  ;    静默卸载 /S 不显示页面 → $SC_KeepData 为空 → 走"保留"分支（宁可留数据，不误删）；
  ;    要静默全清必须显式加 /WIPEDATA（供自动化测试与运维脚本使用）。
  ;    这里手写子串查找而不用 StrFunc：模板已经在别处 include 过它，重复声明会编译失败。
  StrCpy $1 $CMDLINE
sc_scan_cmd:
  StrCmp $1 "" sc_keep_check
  StrCpy $2 $1 9
  StrCmp $2 "/WIPEDATA" 0 sc_cmd_next
    StrCpy $SC_KeepData "0"
    Goto sc_keep_check
sc_cmd_next:
  StrCpy $1 $1 "" 1
  Goto sc_scan_cmd
sc_keep_check:
  StrCmp $SC_KeepData "0" sc_wipe_data
    DetailPrint "保留本地运行数据：$LOCALAPPDATA\SixCoder"
    Goto sc_done
sc_wipe_data:
  DetailPrint "删除本地运行数据：$LOCALAPPDATA\SixCoder"
  RMDir /r "$LOCALAPPDATA\SixCoder"

sc_done:
!macroend

!endif  ; !ifdef BUILD_UNINSTALLER
