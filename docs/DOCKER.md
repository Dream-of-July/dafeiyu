# 大肥鱼 Docker 无人值守部署

一条命令在 Linux / macOS / Windows / NAS 上以单个容器运行。镜像是多架构的（`linux/amd64`、`linux/arm64`），不需要特权模式，不挂宿主机 Docker Socket，也不改 Docker 默认安全策略。

容器里有三类身份：主进程 `dafeiyu`（10001）、工具工坊 `workshop`（10002）、QQ 媒体解码 `media`（10003）。密钥和聊天记录只在 `dafeiyu` 名下（`/data/data-live` 权限 `0700`，文件 `0600`、非链接、单硬链接），`workshop` 与 `media` 均无权访问。

## 安装

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
docker compose build
docker compose up -d
docker compose exec dafeiyu python3 docker/setup.py show-token
```

打开 `http://127.0.0.1:18765/`，输入上面的控制台口令登录。默认启动会自动生成随机口令并存入数据卷的 `/data/.console.token`（`0600 root:root`）。如需用 Docker Secret 或环境变量固定口令，取消 `docker-compose.yml` 里 `secrets:` 与 `DAFEIYU_CONSOLE_TOKEN_FILE` 的注释，或直接设置 `DAFEIYU_CONSOLE_TOKEN`。

健康检查（不需要登录）：`GET /healthz` 返回 `{"ok": true, "tier": "docker-uid|docker-bwrap|docker-single-user"}`；工作进程启动中或不可用时返回 `503`。

## 三种配置入口（任选其一）

推荐顺序：宿主机只读目录 > 命名卷向导 > 环境变量。三种入口最终都写入容器私有的 `0600` 文件，核心校验不放宽。

1. **只读挂载（无人值守推荐）**：把 `live.json`、`model.secret`、`snowluma.secret` 放进宿主机目录，取消 `docker-compose.yml` 里 `./config:/config:ro` 一行的注释。启动时会自动复制成容器私有文件。可选的 `_sdk_local.json`（SnowLuma 接口目录）放在同一目录时，会在计算版本指纹之前注入基础版本；换掉它并重启即可生效。
2. **无头向导**：`docker compose run --rm dafeiyu setup`（或启动后 `docker compose exec dafeiyu python3 docker/setup.py setup`），按提示填机器人 QQ、主人 QQ、授权群和模型线路，然后 `docker compose restart`。
3. **环境变量 / Docker Secrets**：仅在数据卷里没有 `live.json` 时生效。常用变量：

   | 变量 | 说明 |
   | --- | --- |
   | `DAFEIYU_BOT_QQ` / `DAFEIYU_OWNER_QQ` / `DAFEIYU_ROOMS` | 机器人、主人、授权群（逗号分隔） |
   | `DAFEIYU_ONEBOT_TOKEN_FILE` | OneBot 口令文件（优先于 `DAFEIYU_ONEBOT_TOKEN`） |
   | `DAFEIYU_MODEL_LANE` | `local` / `terra` / `claude`（直连 `terra`/`claude` 必须配密钥） |
   | `DAFEIYU_MODEL_KEY_FILE` | 模型密钥文件 |
   | `DAFEIYU_MODEL_UPSTREAM` | 本机模型网关上游 `host:port`（如宿主机 Ollama） |
   | `DAFEIYU_ONEBOT_UPSTREAM` | OneBot 上游 `host:port`（如 `napcat:3001` 或 `snowluma:3001`） |
   | `DAFEIYU_PORT` | 外部工作台监听端口（默认 `18765`） |
   | `DAFEIYU_ALLOWED_HOSTS` | 额外允许的 Host 名（逗号分隔，如 `192.168.1.50:18765`） |
   | `DAFEIYU_BEHIND_HTTPS=1` | 给登录 Cookie 加 `Secure`（前置 TLS 反代时） |
   | `DAFEIYU_NETWORK_MODE=host` | Linux `network_mode: host` 时显式声明，启用原生局域网扫码 |

## 与 NapCat / SnowLuma 联动

大肥鱼镜像不包含 OneBot 实现。`docker-compose.yml` 里有注释掉的 NapCat 示例：先单独起 NapCat 或 SnowLuma，在它的**正向 WebSocket（Universal）**配置里开 `3001` 端口并填口令，再给大肥鱼设置：

```yaml
environment:
  DAFEIYU_ONEBOT_UPSTREAM: napcat:3001
  DAFEIYU_ONEBOT_TOKEN_FILE: /run/secrets/onebot_token
```

桥接会在容器内回环地址 `127.0.0.1:3001` 监听并转发到这个唯一上游；`live.json` 照常填 `ws://127.0.0.1:3001/`，桌面版的安全校验不需要改动。若与 OneBot 容器共享 `network_mode: "service:napcat"`，则不需要桥接。

本机模型同理：`DAFEIYU_MODEL_UPSTREAM=host.docker.internal:11434` 时，容器内 `127.0.0.1:11434` 转发到宿主机模型服务。

## 手机扫码

- **Linux `network_mode: host`**：设置 `DAFEIYU_NETWORK_MODE=host`，直接在真实局域网地址的 `18768` 端口提供配对，与桌面版一致。
- **bridge 模式**：先设置 `DAFEIYU_LAN_ADVERTISE_IP=192.168.1.50/24`（换成宿主机真实局域网地址和前缀），再在 Compose 里发布 `18768:18768`，然后在工作台打开「设置 → 手机」扫码。未设置这个变量时不会把容器内网地址误当 Wi-Fi 地址。
- 手机连接是局域网明文 HTTP，和桌面版一样，只在信得过的 Wi-Fi 用。

## ChatGPT 订阅登录

订阅网关仍只在本机 `127.0.0.1:18766` 监听。远程部署时，在宿主机执行一次：

```sh
DAFEIYU_OAUTH_CALLBACK_PROXY=1 docker compose up -d   # 容器内 18769 只转发 GET /auth/callback
ssh -L 18766:127.0.0.1:18766 <你的服务器>
```

浏览器用 `http://127.0.0.1:18766/auth/callback` 完成登录后即可关闭代理。`network_mode: host` 的 Linux 机器不需要开这个代理。

## 升级、回滚与自我更新

- **换镜像**：`docker compose pull`（或重新构建）后 `up -d`。若检测到基础版本变化且有试用中的自更新，会先结算为 `aborted`，再切换到新基础版本；新镜像起不来时容器快速退出以便告警，不跨镜像自动回滚。想固定在当前卷内版本运行，设置 `DAFEIYU_PIN_RELEASE=1`。
- **应用内自更新**：与桌面版相同的闭环（隔离测试 → 卷内多版本安装 → 只重启工作进程 → 600 秒试用期 → 异常自动回滚）。补丁永远不能修改 `docker/`、`platforms/`、`mac/`、`windows/`、`luo/tool_runtime.py` 和 `luo/_sdk_local.json`。
- **手动回滚**：`docker compose exec dafeiyu python3 docker/setup.py rollback`，或在工作台使用回滚按钮。回滚前会核对指纹与隔离层文件，与当前镜像不一致时拒绝跨镜像回退，这时请换回旧镜像 tag。

## 隔离档位与故障处理

| 档位 | 条件 | 说明 |
| --- | --- | --- |
| `docker-bwrap` | 宿主机允许非特权用户命名空间且降权 `bwrap` 探针通过 | 工坊隐藏整个数据目录，只绑定工作区可写子目录；测试与媒体解码断网 |
| `docker-uid` | 默认 | 三用户权限分离 + `workshop` 暂存盒隔离 + 资源限额 + 内存看门狗 + 孤儿进程清扫 |
| `docker-single-user` | 容器以非 root 启动且无法降权 | 需显式 `DAFEIYU_ALLOW_SINGLE_USER=1`；聊天/工作台/媒体可用，工坊与自更新被硬性拒绝 |

默认不加这个变量时，非 root 启动会直接拒绝并在日志里说明原因。

常见问题：

- 登录页打不开：先看 `docker compose logs dafeiyu` 和健康检查；工作台默认发布在宿主机 `127.0.0.1:18765`，远程访问请用 SSH 隧道或 TLS 反代，不要直接对公网开端口。
- 页面提示来源不被允许：域名不在白名单。把你用的域名和端口加入 `DAFEIYU_ALLOWED_HOSTS`（例如 `192.168.1.50:18765`）。
- 扫码二维码无法连接：bridge 模式先确认 `DAFEIYU_LAN_ADVERTISE_IP` 是宿主机真实局域网地址，并已发布 `18768`。

`docker-compose.bwrap.yml` 是可选覆盖文件（`docker compose -f docker-compose.yml -f docker-compose.bwrap.yml up -d`）。Ubuntu 24.04 等宿主机若开着 `apparmor_restrict_unprivileged_userns=1`，需要按发行版说明放行非特权 userns 后 `bwrap` 档才生效；不生效时自动退回 `docker-uid` 档，不放宽默认安全策略。

注意：工作台门面是明文 HTTP。放到公网前必须前置 TLS 反向代理（Caddy / Nginx / Cloudflare Tunnel）或走 Tailscale / VPN。与桌面版相同，工具工坊的联网工具能连任意主机的 80/443 端口；介意局域网访问的话，请把容器放在单独的 Docker 网络。
