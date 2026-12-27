# macOS、Windows 和 Docker 功能差距

按本副本的正常安装入口核对。macOS 指安装器托管的工作台，Windows 指原生工作台，Docker 指 Linux / NAS 容器。表中写的是代码可达性，解码器、系统版本和外部服务仍会影响结果。Windows 真机和 Docker 容器本轮未核实。

能力声明和操作接口见 `platforms/capabilities.py:12-48`。工作台按启动标记选择能力，Windows 注入运行时，Docker 标记发行版，无标记的开发进程保留原有工坊入口（`windows/worker.py:43-59`、`docker/worker.py:101-105`、`platforms/capabilities.py:76-94`）。独立的官方更新和文件服务仍要求 Darwin 和管理通道同时存在。媒体还要看运行时解码器是否可用（`platforms/capabilities.py:55-73`、`windows/worker.py:34-39`、`platforms/linux.py:570-585`）。

| 能力 | macOS | Windows | Docker | 追平工作与限制 | 代码依据 |
|---|---|---|---|---|---|
| 首次绑定 | 网页连接 OneBot、选人和群，再选模型。隧道模式需命令行 | 无管理绑定时在工作台连 OneBot、选人和群、选订阅或 HTTPS API，管理端用当前用户 DPAPI 保存口令和密钥。保留控制台 setup | 管理进程确认 OneBot 端口后，登录网页连接、选主人和群、重启选模型。已有绑定、配置导入、环境变量和 setup 命令优先 | 两端缺配置时网页返回 elsewhere。让管理进程接管草稿和绑定，保留已有配置优先、口令不回显、旧发送端已停的确认 | `luo/onboarding.py:40-51,201-211,241-247,328-383`、`windows/lifecycle.py:537-548,687-692`、`docker/setup.py:181-219`、`docker/supervisor.py:131-181` |
| 首次连接的端口与重启 | 私有草稿先落盘。首次探测遇到权限拒绝时重启，管理进程只取草稿中合法的本机 QQ 端口 | 管理端从受保护草稿取唯一 IPv4 回环端口，拒绝保留端口。单次探测凭据，发布绑定后重启 | 缺配置时默认桥接到 host.docker.internal:3001，显式上游优先。网页只可用管理端核准的回环端口，探测前复核私有草稿。桥接失败时不开放网页绑定 | Windows 需限定一次探测的目标。Docker 不能把容器回环当宿主机，须复用上游配置。两端都不能让网页任意开端口 | `platforms/macos.py:106-125`、`luo/onboarding.py:286-310`、`mac/links.py:96-120`、`mac/manager.py:760-761`、`windows/supervisor.py:38-62`、`docker/netbridge.py:28-58` |
| 绑定后换群、换主人 | 经自更新服务重启，观察期暂拒 | 管理端保存指定字段后重启 | 直接请求管理进程重启 | 三端已有此能力。首次设置不能覆盖这条路径，后续接入自更新须协调观察期和失败回写 | `luo/chats.py:236-247,250-294`、`windows/lifecycle.py:295-304`、`docker/broker.py:586-600` |
| 官方版本检查 | 管理进程查版本并检查本地修改 | 管理端查本仓库最新正式版的 Windows x64 preview ZIP，核对来源、大小、SHA-256。排除 1.0.* CI 版本 | 按官方 GitHub 最新正式发布的标签和仓库地址比较版本，无需 Mac ZIP。返回宿主升级命令，实际联网未核实 | 公共解析器只找 Mac ZIP。应按目标制品验证版本、来源、大小与摘要，Windows 由管理端代查 | `luo/official.py:25-43`、`platforms/official_release.py:28-52,79-104`、`windows/socket_broker.py:512-520`、`mac/updater.py:117-133` |
| 一键安装和进度 | 支持按版本下载、校验、安装和读进度 | 网页可启动并查询进度和失败原因。管理端复核版本和包内容、离线试启、切换，保留上一版 | 禁止容器内安装，进度 idle。宿主更新源码后运行 docker compose up -d --build，沿用数据卷。已用临时卷模拟更换基底核对绑定 | Windows 复用包校验、试启和回退。容器只有数据卷，不能自行替宿主重建容器，需外部部署端配合或继续人工换镜像 | `luo/official.py:45-54`、`platforms/macos.py:164-177`、`mac/updater.py:158-163,185-244`、`windows/lifecycle.py:324-361,401-408`、`docker/supervisor.py:445-453`、`docker/manager.py:189-215`、`docker-compose.yml:9-28` |
| 工具工坊与聊天制工具 | 绑定后启动，工具进程受 Seatbelt 约束，外连限 TCP 80、443 | 关闭。启动检查一次性 AppContainer。受限 GET 代理和摘要回写已有独立测试，系统 DNS 和临时盘硬配额未证实 | 关闭。管理端也拒绝 tool、test、install、rollback | 必须先隔离每次运行和网络。Docker 目前共用 UID 10002，默认保留网络；回写虽有锁，替换前不核对目标是否被另一运行改过。QQ 授权和搜索开关仍可用 | `luo/studio.py:681-682,710-726,1633-1637`、`luo/forge.py:106-108,263-265`、`mac/fence.py:98-101,130-138`、`windows/sandbox.py:157-205`、`docker/broker.py:370-376,420-430,456-463,567-570,634-672`、`docker/fence.py:15-16,83-110` |
| 能力对话 | 工坊启动后提供开发助手和对话 | 工坊隔离未通过，开发助手和 ws 路由保持关闭 | 同 Windows | 依赖工坊生命周期，须验证权限、任务撤销和重启恢复 | `luo/studio.py:681-682,709-722,1118-1136,1633-1637` |
| 能力对话录音 | 选择识别服务后可转写 | 工坊隔离未通过，ws-hear 仍关闭 | 同 Windows | 验证录音尺寸、时长和凭据边界，与普通 QQ 语音分开验收 | `luo/studio.py:1099-1104,1633-1637,2183-2195`、`luo/hearing.py:52-64` |
| 工坊群消息监听器 | 已发布的监听器可独立处理群消息 | 工坊隔离未通过，监听器不启动 | 同 Windows | 依赖隔离运行和群范围校验，需保留队列、超时和失败上限 | `luo/studio.py:681-682,719-722`、`luo/listeners.py:17-50` |
| 能力对话读文件 | 独立受限进程转换、渲染、读取压缩包成员 | 已有禁网单文件转换、ZIP 成员和 PDF 按页渲染服务，PDF 不提取文字。工坊与读文件入口仍关闭 | 工坊入口关闭。底层服务在独立 UID 下禁网，按单文件转换、渲染 PDF 和读取 ZIP 成员。需通过 seccomp 与 Landlock v3 隔离检查，单用户档关闭。旧版 DOC、RTF、ODT 和文档内视频不支持 | 两端都要提供无网络的单文件转换进程，限制输入、页数、解包量和时间。还须通过工坊入口检查，仅有图片解码器不够 | `luo/file_read.py:21-46,49-60`、`luo/dev_files.py:242-256`、`mac/broker.py:519-570`、`windows/socket_broker.py:500-510`、`docker/media_helper.py:8-19` |
| 自改补丁与验收 | 有审批、隔离测试、一次性安装凭据及观察期 | 关闭。补丁验收单独打包 Python 和 Node 用例，使用空白副本与一次性票据。未通过原生全套验收，未接入安装。原三个冒烟测试仍独立运行 | 关闭。已有测试和安装代码，但排除若干整组测试 | 两端须在空白副本做完整验收，绑定审批、受保护文件、测试快照和安装凭据。Docker 完整套件目前具体失败项未核实 | `luo/studio.py:739-753,1234-1257`、`mac/broker.py:614-662`、`windows/package.py:23-27`、`tests/run_installed_windows.py:35-52`、`docker/broker.py:49-55,685-724,825-872` |
| 启动失败回退与 QQ 离线 | 补丁安装前记录 QQ 是否在线，观察期按记录判定 | 在线官方更新切换前读普通 health，未知则保留旧版。启动失败、持续失联、反复崩溃或原先在线但 120 秒内未恢复 QQ 时回退。原先离线且程序健康可保留。自改补丁仍关闭 | 已有补丁回退代码。调用未传 require_ready，默认要求 QQ 恢复 | Docker 若启用现有路径，升级前已离线也可能在 120 秒后被判失败。须单独记录升级前连接，启动失败仍要回退。Windows 也须另取真实连接状态 | `mac/broker.py:656-662`、`mac/manager.py:647-664`、`windows/lifecycle.py:434-461,498-532`、`luo/studio.py:1430-1437,2114-2118`、`luo/selfupdate.py:753-756`、`docker/broker.py:588-591,729-741`、`docker/supervisor.py:385-405,509-531` |
| 视频取帧 | 按时长、画面变化和时间预算最多选 36 帧，每页最多 12 帧，标时间 | 按时长与画面变化最多选 36 帧，每页最多 12 帧并标时间。失败时按剩余时间尝试原三帧解码 | 独立媒体进程按时长分 6、9、18、27、36 帧五档，去重、按变化选帧，每页至多 12 帧并标时间。超时可降级，单用户档沿用三帧 | 现有二进制协议只收三张，需支持分档拼图、时间标记、旋转和超时降级。Windows 依赖 Media Foundation，Docker 依赖 ffprobe 和 FFmpeg | `luo/preview_image.py:84-99,233-235,332-383,425-462`、`windows/media.cpp:266-295`、`windows/media.py:10-14`、`platforms/linux.py:378-428` |
| 动图多帧 | 最多九格 | WIC 可读取多帧时最多九格，GIF 按延时和处置方式合成。失败沿用首帧降级 | 已有最多九格拼图 | Windows 需补帧合成、抽样和受限解码协议。Docker 要核对格式与退化路径，不能把它列成完全缺失 | `luo/preview_image.py:150-154,193-222,550-560`、`windows/socket_broker.py:501-510`、`windows/media.cpp:143-148`、`platforms/linux.py:465-536` |
| JP2 与特殊图片 | 可识别 JP2，经系统工具转 JPEG | 标为不支持 JP2，实际交给 WIC，HEIC/AVIF 取决于系统扩展 | FFmpeg 可解码本机合成 JP2，镜像内解码器待验。失败沿用降级，HEIC 仍依赖 libheif 等工具 | Windows 没有内置专用 JP2 路径，第三方解码器表现未核实。应在隔离进程用合成图逐格式验收，缺解码器时保留降级 | `luo/preview_image.py:23-30,103-134`、`tests/test_image_formats.py:40-49`、`platforms/capabilities.py:97-102`、`windows/media.cpp:143-148`、`platforms/linux.py:349-376,539-561` |
| 长截图短边缩图 | 可按短边 768 缩图 | 短边超过 768 时尝试缩至 768，受像素、时间和输出上限约束 | 独立媒体进程按短边 768 缩图，输入最多 3200 万像素，短边已够小或解码失败时保留原图 | 两端的 still 接口只有输入和时限，需增加短边模式并保留像素上限，防止长图文字过小 | `luo/preview_image.py:103-110,125-131,533-537`、`platforms/windows.py:383-397`、`platforms/linux.py:570-583` |
| 表情画面相似识别 | ImageIO 生成尺寸及一帧或三帧差异哈希 | WIC 输出尺寸及一帧或三帧灰度图，复用原差异哈希和比对规则，跨解码器数值未实测 | 独立媒体进程按首帧、时间中点和末帧取样，复用尺寸与一帧或三帧差异哈希及原有比对。解码失败时保留摘要比对 | 文件摘要仍可比对。要在隔离解码器生成兼容签名，复用现有比例、空白帧和距离判定，避免误合并 | `luo/preview_image.py:577-614`、`luo/emoji_library.py:92-107,461-487,532-533`、`platforms/capabilities.py:41-47` |
| 模型线路和凭据 | 网页可管理 API 配置，受端口限制 | 网页首设可选订阅、OpenAI、Anthropic 或自定义 HTTPS API。绑定后换线路和本机模型仍用 setup，凭据进 DPAPI | 网页初设复用订阅、API 密钥和兼容接口选择。setup 命令仍支持四类线路，本机模型仍受预设桥接与端口限制 | Windows 需管理端验证新目标并写凭据库。Docker 自定义本地端口受桥接和端口白名单限制，不得放开泛用代理 | `luo/studio.py:1638-1642,1701-1757,1909-1916`、`luo/api_profiles.py:32-39`、`windows/lifecycle.py:314-322,640-674`、`windows/credentials.py:63-91`、`docker/setup.py:116-155`、`docker/broker.py:581-585` |
| 托管搜索 | 读取已配置的 OpenAI 线路 | 限 terra 会话 | 走共用配置，实际可达性未核实 | Windows 需按用途验证目标和密钥，普通公开搜索另有通道 | `luo/web_search_hosted.py:119-131`、`windows/supervisor.py:47-62,94-114` |
| QQ 语音转写 | 按已选线路连接 | 使用管理进程提供的模型连接 | 走共用配置，实际可达性未核实 | 工坊关闭并未关掉这条路径。Windows 应校验语音服务与已许可目标一致，禁止借用其他服务通道 | `luo/voice_text.py:204-208,239-241`、`luo/hearing.py:52-64,76-98`、`windows/worker.py:43-49`、`windows/supervisor.py:47-62` |
| 工作台访问 | 默认本机 18765 | 管理端监听 8000 并转发 | 默认回环映射，前置口令和会话校验 | 保留各端鉴权，网页设置和更新需验证来源及请求令牌，不可把内部接口直接暴露给局域网 | `luo/studio.py:2065-2076,2262-2268,2308-2314`、`windows/supervisor.py:26-27,220-230`、`windows/browser.py:9-32`、`docker-compose.yml:13-26`、`docker/console_proxy.py:209-243`、`docker/worker.py:111-125` |
| 手机访问 | 按网络身份和子网开放，默认工作台端口加 3 | 仅专用 Wi-Fi，端口 8003 | 桥接手机须配置通告地址，也接受网关来源 | Docker 转发可能隐藏真实来源，无法单靠源 IP 证明同一 Wi-Fi。验证配对、来源、注销和网络切换 | `luo/studio.py:2285-2296`、`platforms/macos.py:67-101`、`luo/phones.py:270-315,370-381`、`windows/phone.py:14-32,133-169`、`docker/worker.py:146-155`、`docker/phone_worker.py:104-127` |

## 下一步分工

两单只写下列各自的文件。共用接口见 `platforms/capabilities.py:12-23`，未提供服务时保持关闭。两单交付各端实现和测试，由总控验收后另行接入共用声明与路由。两边都先完成隔离验证，再考虑启用工坊和自我更新。

### Windows 单

1. **先验隔离。** 改 `windows/sandbox.py`、`windows/socket_broker.py`、`windows/supervisor.py`。每次运行新建无网络能力的 AppContainer、独立 SID、临时目录和 Job Object，结束时回收整个进程树。只通过管理进程代理公网 TCP 80、443，复核解析和重定向，拒绝本机、局域网、QQ、模型和管理端。并发回写校验原摘要，冲突拒写。
2. **接入设置和官方包。** 改 `platforms/windows.py`、`windows/worker.py`、`windows/credentials.py`、`windows/lifecycle.py`、`windows/package.py`。只交接核准的连接，密钥进 DPAPI。由管理端校验目标包、试启、切换并报告进度，保留旧版。用 `windows/media.cpp`、`windows/media.py` 和新增 `windows/file_worker.py` 分开处理媒体和文档，禁止网络及用户目录访问。
3. **最后验收补丁。** 在 `windows/tests/test_parity.py`、`tests/test_windows_sandbox.py`、`tests/test_windows_service.py` 用临时安装、假 OneBot 和模型验证首次设置、重启持久化、媒体样例、端口拒绝、并发隔离及残留进程。补丁须经完整离线测试和原审批，票据只对应被测快照。注入坏包、启动超时、崩溃应自动退回；升级前 QQ 离线而工作台正常应保留新版，原先在线却持续断连要识别。用正常健康查询记录 QQ 基线，不能用 readiness 代替。

### Docker 单

1. **先验隔离。** 改 `docker/fence.py`、`docker/broker.py`，每次运行独立 UID、进程和网络命名空间、临时目录，清理后才回收身份。禁用直连，只经受控代理访问公网 TCP 80、443，逐跳拒绝内网、宿主、容器服务、QQ 和模型。回写在锁内比对目标原摘要，拒绝冲突和链接。单用户档或 NAS 缺隔离能力时继续关闭。不得挂载 Docker 套接字、授予特权或放宽容器权限。
2. **接入设置和版本管理。** 改 `platforms/linux.py`、`docker/worker.py`、`docker/setup.py`、`docker/netbridge.py`、`docker/supervisor.py`、`docker/manager.py`。沿用登录、来源校验、既定桥接和私有卷。区分卷内版本切换和宿主镜像更新，没有受信部署端时保留手动换镜像。媒体走 `docker/media_helper.py`，文档用新增 `docker/file_worker.py`，二者都禁网、限时、限量。
3. **最后验收补丁。** 在 `docker/tests/test_parity.py` 以临时卷、合成媒体和假服务覆盖 x86-64、ARM64、桥接与缺隔离能力的 NAS。验证越权端口、跨运行读写和遗留进程均被阻止，重建不覆盖已保存绑定。补齐完整测试、审批及快照票据，再由管理端记录切换前 QQ 状态。注入启动失败、健康超时须自动回旧版；原先离线且应用健康不得回退，原先在线却持续断连应回退。基线未知时保留旧版并报告，不能把未知当离线。
