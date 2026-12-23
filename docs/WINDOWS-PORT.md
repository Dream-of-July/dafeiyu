# Windows 原生适配

当前工作分支为 `codex/windows-native-port`，从已有的 `windows` 分支继续开发。合并审阅时以 `windows` 为比较基线。

## 原生测试范围

`Windows native checks` 在 Windows 上启动无网络能力的 AppContainer，检查外部测试文件、环境变量和直接回环连接。后台只通过明确传入的管道移交已允许的套接字。测试覆盖合成 QQ WebSocket 的登录校验与发送回执、模型 HTTP 调用，以及工作台回环端口。Linux 上执行同一测试文件时会跳过 AppContainer 用例。

GitHub 托管环境为 Windows Server。接入 Windows 10 22H2 x64 自托管 runner 后，可使用 `windows-10` 标签，并设置仓库 Actions 变量 `DAFEIYU_WINDOWS_10_RUNNER=true`，让同一套检查在 Windows 10 工作站版 build 19045 执行。工作流会核对系统类型和构建号。

## 正式版验收

Windows 正式版还需要完成后台入口、私有配置与凭据存储、安装和卸载、升级和回滚，并在目标系统上用授权的 OneBot 和模型账户验收。工作台试玩仍可按 README 里的 Windows 命令启动。
