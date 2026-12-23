# Windows 1.1 原生适配

Windows 适配在 `codex/windows-native-port`。共享平台层在 `platform-base`。两条分支分别提交指向 `main` 的草稿 PR。

## 安装和首次设置

Windows CI 的原生安装检查通过后会上传 `Dafeiyu-Windows-x64`。完整解压后运行 `Install-Dafeiyu.cmd`。安装包自带 x64 CPython 标准库和 IANA 时区数据，普通用户无需安装 Python、WSL2、Docker 或额外的 Python 包。构建机的 Python 来自 GitHub Actions 的 `actions/setup-python`，时区文件来自构建环境已有的 `tzdata`。CI 中的 Node.js 22 来自 `actions/setup-node`，用于工作台脚本测试。

默认安装在 `%LOCALAPPDATA%\Dafeiyu`。双击 `Dafeiyu.lnk` 后按提示填写主人 QQ 号、机器人 QQ 号、授权群、OneBot 11 的本机 WebSocket 地址，以及 OpenAI、Anthropic、本机模型或兼容的 HTTPS 模型接口。确认已停止旧端发送后再开始。工作台使用 `http://127.0.0.1:8000/`。

凭据输入不会显示在屏幕上。Windows 使用当前用户的 DPAPI 保存密文，运行时通过专用管道读取。更换连接配置时先停止工作台，再运行 `Manage-Dafeiyu.cmd setup`。

Windows 工作台会标明暂不支持工具工坊、自我更新、手机访问、特殊图片格式和模型订阅登录。当前直接使用已获授权的模型连接。Windows CI 可运行网关的离线解析检查。订阅登录网关与 18766 回调仍待接入 Windows 隔离服务。

## 管理

在 PowerShell 中可以执行以下命令。

```powershell
$manager = "$env:LOCALAPPDATA\Dafeiyu\Manage-Dafeiyu.cmd"
& $manager status
& $manager stop
& $manager restart
& $manager smoke
& $manager rollback
```

`smoke` 用空白数据目录启动工作台，检查本机 HTTP 和 AppContainer 状态，无需登录 QQ 或接入模型。`startup.log` 和 `probe.log` 在安装目录中记录启动失败的位置。

升级前先停止工作台，完整解压候选版本并运行其中的 `Upgrade-Dafeiyu.cmd`。安装程序先核对文件摘要，再在临时数据目录里试运行。发生启动超时时会报告，保留当前选定版本。新版在启动后的试运行期内退出时，后台会尝试恢复上一版。下载同一版本的原始安装包可尝试修复损坏的文件。CI 包使用 `1.0.<运行编号>`，正式版使用 `1.1.0`。

先停止工作台，再双击 `Uninstall-Dafeiyu.lnk`。卸载保留聊天数据、接入配置和加密凭据，以便在同一目录重装。

## 验收环境

GitHub 托管检查用 Windows Server 2025。原生测试使用临时安装目录和合成账号，在真实工作台与假的 OneBot、假的模型之间测试往返，并检查安装、停止、重启、升级、回退和卸载。隔离用例检查 AppContainer 的文件、网络和进程边界，也检查工作台与工具各自的资源限制。实际通过情况以草稿 PR 对应提交的检查结果为准。

Windows 10 22H2 x64 和 Windows 11 的桌面兼容性需在实际设备上验收。
