# 用 Docker 安装（Linux 和 NAS）

这是预览版，在 x86-64 和 ARM64 的 Linux 上都能用。自动测试用的是合成数据，还没有接真实的 QQ 验收过。

聊天、看图看视频、管群、日记和手机访问都有。看视频会按长度挑几张到几十张画面，听不到声音。**工具工坊和自我更新暂时没有**，原因写在[最后一节](#工具工坊和自我更新为什么没有)。

## 安装

先装好 Docker 和 Docker Compose，再运行下面的命令。目前没有做好的镜像可以下载，第一次要在你的机器上构建，需要几分钟，占用约 1.1 GB 磁盘。构建时要能连上 Docker Hub 和 Debian 软件源。

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
docker compose build
docker compose up -d
docker compose exec dafeiyu python3 docker/setup.py show-token
```

最后一条命令显示登录工作台的口令。

在这台机器上打开 <http://127.0.0.1:18765/>，输入口令，照着页面连 QQ、选主人和群聊、连模型。连 QQ 前先看[接 QQ](#接-qq)。

习惯用终端的，也可以在 `up` 之前运行 `docker compose run --rm dafeiyu setup`，一项项填。

机器在别处，比如 NAS 或云服务器，就在你自己的电脑上开一条 SSH 隧道，再打开同一个地址：

```sh
ssh -L 18765:127.0.0.1:18765 -L 18766:127.0.0.1:18766 用户名@服务器地址
```

工作台是没有加密的 HTTP，不要把端口直接开到公网。

## 接 QQ

OneBot 类程序都不是腾讯官方提供的，用它们登录 QQ **有封号风险**，请用小号。

QQ 小号要登录在 NapCat 或 SnowLuma 这类 OneBot 11 程序上，并打开**正向 WebSocket**、设好口令，[照这里做](CONFIG.md#接-qq)。监听地址要填 `0.0.0.0`，填 `127.0.0.1` 的话她连不上。能连上这个端口的人就能操作这个 QQ 号，**不要对公网开放**，云服务器要在防火墙或安全组里挡住它。

OneBot 直接装在这台机器上、端口是 3001 时，不用改什么，页面里填 `ws://127.0.0.1:3001/` 就行。其他情况先在 `dafeiyu` 文件夹里新建一个 `.env` 文件，告诉她去哪里连。页面里的地址不变，由它转过去：

- **端口不是 3001**，把下面的 3001 换掉：

  ```ini
  DAFEIYU_ONEBOT_UPSTREAM=host.docker.internal:3001
  ```

- **OneBot 在另一个容器里**，把 `napcat` 换成那个容器的名字：

  ```ini
  DAFEIYU_ONEBOT_UPSTREAM=napcat:3001
  ```

  再让两个容器在同一个网络里。以后重新创建过 OneBot 容器，这一步要再做一次：

  ```sh
  docker network connect dafeiyu_default napcat
  ```

最后运行 `docker compose up -d`。`.env` 里的地址只写名字和端口，前面不加 `ws://`。

## 接模型

`setup` 里的模型线路有四种：

| 填什么 | 用什么 |
| --- | --- |
| `subscription` | ChatGPT 订阅。进工作台后，在「设置 → 模型」里登录。远程的机器要先开好上面那条 SSH 隧道 |
| `terra` | OpenAI 的 API 密钥 |
| `claude` | Anthropic 的 API 密钥 |
| `local` | 兼容 OpenAI 接口的本机模型 |

用 `local` 时，`setup` 会再问模型名，要和模型服务里的名字一样，比如 `qwen3:8b`。然后在 `.env` 里写上模型服务的地址。`host.docker.internal` 指装 Docker 的这台机器，模型服务要允许容器连接：

```ini
DAFEIYU_MODEL_UPSTREAM=host.docker.internal:11434
```

想换线路，重新运行 `docker compose run --rm dafeiyu setup`，不想改的问题直接回车，再运行 `docker compose up -d --force-recreate`。

## 手机访问

在 `.env` 里写上这台机器在局域网里的地址，比如：

```ini
DAFEIYU_LAN_IP=192.168.1.50
```

运行 `docker compose up -d`，再到工作台的「设置 → 手机」扫码。局域网的掩码不是 `255.255.255.0` 时，再加一行 `DAFEIYU_LAN_ADVERTISE_IP=192.168.1.50/16`，斜杠后面换成你的网段长度。

手机和她之间也是没有加密的 HTTP，只在信得过的 WiFi 里用。`DAFEIYU_LAN_IP` 不要写成 `0.0.0.0`。Docker 会挡住真实的来源地址，她不一定分得清连接是不是来自同一个 WiFi，但没配对过的手机进不来。

## 停下、重新启动和卸载

在 `dafeiyu` 文件夹里运行：

| 想做什么 | 命令 |
| --- | --- |
| 停下她 | `docker compose stop` |
| 再打开 | `docker compose up -d` |
| 重新启动 | `docker compose restart` |
| 卸载，保留聊天记录和设置 | `docker compose down` |

## 升级和退回

先备份，再升级：

```sh
docker compose stop &&
docker run --rm -v dafeiyu_dafeiyu-data:/data:ro -v "$PWD":/backup --entrypoint sh dafeiyu:local \
  -c 'umask 077; tar -czf "/backup/dafeiyu-backup-$(date +%Y%m%d-%H%M).tar.gz" -C /data .' &&
git pull &&
docker compose up -d --build
```

中途报错的话，运行 `docker compose up -d` 让她先用旧版。备份里有聊天记录和密钥，不要发给别人。

要用备份恢复，把 `备份文件` 换成文件名。**现在的聊天记录和设置会被备份替换掉**：

```sh
docker compose stop &&
docker run --rm -v dafeiyu_dafeiyu-data:/data -v "$PWD":/backup:ro --entrypoint sh dafeiyu:local \
  -c 'tar -tzf "/backup/$1" >/dev/null && find /data -mindepth 1 -delete && tar -xzpf "/backup/$1" -C /data' sh 备份文件 &&
docker compose up -d
```

要退回旧版，换成那一版的代码再构建一次，比如 `git checkout v1.2.0`，然后 `docker compose up -d --build`。回到最新版用 `git checkout main`。

聊天记录和设置在 `dafeiyu_dafeiyu-data` 这个数据卷里，升级和重新构建都不会动它。`docker compose down -v` 会把它**永久删除**。

## 出了问题

| 情况 | 怎么办 |
| --- | --- |
| 工作台打不开 | 运行 `docker compose logs dafeiyu` 看原因 |
| 提示「来源不被允许」 | 用了别的地址打开工作台。把地址栏里的地址写进 `.env`，比如 `DAFEIYU_ALLOWED_HOSTS=192.168.1.50:18765`，地址栏里没有端口就不写端口，再运行 `docker compose up -d` |
| 她不说话 | 运行 `docker compose exec dafeiyu python3 docker/setup.py status`，再看工作台首页的连接状态 |
| 忘了口令 | 再运行一次 `show-token` |

## 不用向导

可以自己准备 `live.json` 和密钥文件，格式见[配置说明](CONFIG.md)。放进 `config` 文件夹，只让自己能读：

```sh
chmod 700 config
chmod 600 config/*
```

再新建一个 `docker-compose.override.yml`：

```yaml
services:
  dafeiyu:
    volumes:
      - ./config:/config:ro
```

启动时会复制一份进数据卷。文件没有改动时不会再次导入，所以在工作台里改过的群和主人不会被旧文件盖掉。

也可以在 `docker-compose.override.yml` 的 `environment` 里写 `DAFEIYU_BOT_QQ`、`DAFEIYU_OWNER_QQ`、`DAFEIYU_ROOMS`、`DAFEIYU_MODEL_LANE`，用 `local` 时加上 `DAFEIYU_MODEL_NAME`。密钥用 `DAFEIYU_MODEL_KEY_FILE` 和 `DAFEIYU_ONEBOT_TOKEN_FILE` 指向 Docker Secret。启动时只有还没设置过才会用到它们，运行 `setup` 时它们是默认的回答。

工作台放在 HTTPS 反向代理后面时（只在局域网或 VPN 里用），在 `.env` 里写上域名，并说明外面是 HTTPS：

```ini
DAFEIYU_ALLOWED_HOSTS=bot.example.com
DAFEIYU_BEHIND_HTTPS=1
```

代理要把原来的地址一起传过来，不然登录时会提示「来源不被允许」。nginx 加一行 `proxy_set_header Host $http_host;`。

## 安全

容器不需要特权模式，也不接触 Docker 的控制接口。图片和视频用单独的账号解码，读不到密钥和聊天记录。工作台的登录页和管理程序用容器里的 root 运行，读得到，所以不要把工作台开到公网。和 Mac 版不同，主程序在容器里能连任意端口，包括局域网里的设备。介意的话，把容器放进单独的网络。

## 工具工坊和自我更新为什么没有

Docker 里没有 macOS 沙盒那样按程序限制的办法，现有的隔离还不够放心：

- 她写的工具能连任意端口，包括同一个网络里的 QQ 连接和模型服务。Mac 上只放行 80 和 443。
- 所有工具共用一个账号，前一个留下的程序可能影响后一个。两个工具同时改一个文件时，后保存的会盖掉先保存的。
- 自我更新要先跑一遍完整的测试，在容器里实测过不了。
- QQ 离线时装上的好更新会被误判成坏的，然后退回。

代码都还在 `docker/broker.py` 里，默认关闭。想接着做的话，从最新的 `main` 开分支，先补上按端口限制网络，并让每次运行各用一个账号。
