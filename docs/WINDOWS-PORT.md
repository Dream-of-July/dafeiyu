# Windows 原生适配

当前工作分支为 `codex/windows-native-port`，从已有的 `windows` 分支继续开发。合并审阅时以 `windows` 为比较基线。

## 原生测试范围

`Windows native checks` 在 Windows 上启动无网络能力的 AppContainer，检查外部测试文件、环境变量和直接回环连接。后台只通过明确传入的管道移交已允许的套接字。测试覆盖合成 QQ WebSocket 的登录校验与发送回执、模型 HTTP 调用，以及工作台回环端口。Linux 上执行同一测试文件时会跳过 AppContainer 用例。

GitHub 托管环境为 Windows Server。接入 Windows 10 22H2 x64 自托管 runner 后，可使用 `windows-10` 标签，并设置仓库 Actions 变量 `DAFEIYU_WINDOWS_10_RUNNER=true`，让同一套检查在 Windows 10 工作站版 build 19045 执行。工作流会核对系统类型和构建号。

## 安装和维护工作台

Windows CI 通过后会生成 `Dafeiyu-Windows-workbench` 安装包。下载并解压后，安装了 Python 3.11 或更新版本的 Windows 可以双击 `Install-Dafeiyu.cmd` 安装。以后换新版包时运行新版的 `Upgrade-Dafeiyu.cmd`。两种安装入口都不需要 Git。

在 Windows PowerShell 中进入仓库，用 Python 3.11 或更新版本构建并安装工作台包。构建会输出 SHA-256。

```powershell
$sha = py -3 -B -m windows.package 1.0.0 dafeiyu-1.0.0.zip
py -3 -B -m windows.lifecycle install dafeiyu-1.0.0.zip --sha256 $sha
```

默认安装在 `%LOCALAPPDATA%\Dafeiyu`，使用当前用户权限。双击 `Dafeiyu.lnk` 打开工作台，结束启动窗口可停止服务。用同目录的 `Manage-Dafeiyu.cmd` 管理已安装版本。安装外部提供的包时，使用发布方通过可信途径提供的 SHA-256。

```powershell
$manager = "$env:LOCALAPPDATA\Dafeiyu\Manage-Dafeiyu.cmd"
& $manager status
& $manager smoke
& $manager credential-set qq
& $manager credential-set model
& $manager credential-status model
& $manager credential-delete model
```

凭据输入不回显，密文由当前 Windows 用户的 DPAPI 保护，保存在 `data\credentials`。状态命令只显示是否配置。工作台合成预览不会读取这些凭据。

先停止正在运行的工作台，再构建并升级。候选包通过摘要检查和本机 HTTP 试启动后才会成为当前版本。`rollback` 会先检查并试启动上一版。下次启动时如果当前发布文件校验失败或工作台起不来，会尝试恢复上一版。

```powershell
$sha = py -3 -B -m windows.package 1.0.1 dafeiyu-1.0.1.zip
& $manager upgrade dafeiyu-1.0.1.zip --sha256 $sha
& $manager rollback
```

双击 `Uninstall-Dafeiyu.lnk` 可移除程序、启动入口和版本目录。卸载保留 `data` 中的用户数据和凭据，重装到同一目录后可继续使用。

## 正式版验收

安装包目前启动合成工作台。正式版还需要接入 Windows 实时后台，将凭据库接到授权的 OneBot 和模型连接，并在 Windows 10 22H2 上验收。
