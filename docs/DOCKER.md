# 用 Docker 安装（Linux 和 NAS）

这是预览版，在 x86-64 和 ARM64 的 Linux 上都能用。自动测试用的是合成数据，还没有接真实的 QQ 验收过。

聊天、看图看视频、管群、日记和手机访问都有。**工具工坊和自我更新暂时没有**，原因写在[最后一节](#工具工坊和自我更新为什么没有)。

## 安装

先装好 Docker 和 Docker Compose，再运行下面的命令。目前没有做好的镜像可以下载，第一次要在你的机器上构建，需要几分钟，占用约 1.1 GB 磁盘。构建时要能连上 Docker Hub 和 Debian 软件源。

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
docker compose build
docker compose run --rm dafeiyu setup
docker compose up -d
docker compose exec dafeiyu python3 docker/setup.py show-token
```

`setup` 会问她的 QQ 号、你的 QQ 号、要去的群、模型线路和 QQ 连接的口令。最后一条命令显示登录工作台的口令。

在这台机器上打开 <http://127.0.0.1:18765/>，输入口令就能进去。

机器在别处，比如 NAS 或云服务器，就在你自己的电脑上开一条 SSH 隧道，再打开同一个地址：

```sh
ssh -L 18765:127.0.0.1:18765 -L 18766:127.0.0.1:18766 用户名@服务器地址
```

工作台是没有加密的 HTTP，不要把端口直接开到公网。

## 接 QQ

QQ 小号要登录在 NapCat 或 SnowLuma 这类 OneBot 11 程序上，并打开**正向 WebSocket**、设好口令，[照这里做](CONFIG.md#接-qq)。监听地址要填 `0.0.0.0`，填 `127.0.0.1` 的话别的容器连不上。她和 OneBot 在两个容器里时，还要做两件事：

1. 让两个容器在同一个网络里，把 `napcat` 换成你的 OneBot 容器名：

   ```sh
   docker network connect dafeiyu_default napcat
   ```

2. 在 `dafeiyu` 文件夹里新建一个 `.env` 文件，写上容器名和端口，再运行 `docker compose up -d`：

   ```ini
   DAFEIYU_ONEBOT_UPSTREAM=napcat:3001
   ```

重新创建过 OneBot 容器的话，第 1 步要再做一次。

## 接模型

`setup` 里的模型线路有四种：

| 填什么 | 用什么 |
| --- | --- |
| `subscription` | ChatGPT 订阅。进工作台后，在「设置 → 模型」里登录。远程的机器要先开好上面那条 SSH 隧道 |
| `terra` | OpenAI 的 API 密钥 |
| `claude` | Anthropic 的 API 密钥 |
| `local` | 兼容 OpenAI 接口的本机模型 |

用 `local` 时，在 `.env` 里写上模型服务的地址。`host.docker.internal` 指装 Docker 的这台机器，模型服务要允许容器连接：

```ini
DAFEIYU_MODEL_UPSTREAM=host.docker.internal:11434
```

想换线路，重新运行 `docker compose run --rm dafeiyu setup`，再运行 `docker compose up -d --force-recreate`。

## 手机访问

以 `192.168.1.50` 为例，换成这台机器在局域网里的地址：

1. 在 `docker-compose.yml` 里去掉 `"192.168.1.50:18768:18768"` 那一行开头的 `#`。
2. 在 `.env` 里写上地址和网段：

   ```ini
   DAFEIYU_LAN_ADVERTISE_IP=192.168.1.50/24
   ```

3. 运行 `docker compose up -d`，再到工作台的「设置 → 手机」扫码。

手机和她之间也是没有加密的 HTTP，只在信得过的 WiFi 里用。端口只开在局域网地址上，不要写成 `0.0.0.0`。Docker 会挡住真实的来源地址，她不一定分得清连接是不是来自同一个 WiFi，但没配对过的手机进不来。

## 升级和退回

先备份，再升级：

```sh
docker compose stop
docker run --rm -v dafeiyu_dafeiyu-data:/data:ro -v "$PWD":/backup --entrypoint tar dafeiyu:local -czf /backup/dafeiyu-backup.tar.gz -C /data .
git pull
docker compose up -d --build
```

备份里有聊天记录和密钥，不要发给别人。

要退回旧版，换成那一版的代码再构建一次，比如 `git checkout v1.2.0`，然后 `docker compose up -d --build`。回到最新版用 `git checkout main`。

聊天记录和设置在 `dafeiyu_dafeiyu-data` 这个数据卷里，升级和重新构建都不会动它。`docker compose down -v` 会把它**永久删除**。

## 出了问题

| 情况 | 怎么办 |
| --- | --- |
| 工作台打不开 | 运行 `docker compose logs dafeiyu` 看原因 |
| 提示「来源不被允许」 | 用了别的地址打开工作台。把地址和端口写进 `.env`，比如 `DAFEIYU_ALLOWED_HOSTS=192.168.1.50:18765` |
| 她不说话 | 运行 `docker compose exec dafeiyu python3 docker/setup.py status`，再看工作台首页的连接状态 |
| 忘了口令 | 再运行一次 `show-token` |

## 不用向导

可以自己准备 `live.json` 和密钥文件，格式见[配置说明](CONFIG.md)。放进 `config` 文件夹，只让自己能读，再去掉 `docker-compose.yml` 里 `./config:/config:ro` 那一行开头的 `#`：

```sh
chmod 700 config
chmod 600 config/*
```

启动时会复制一份进数据卷。文件没有改动时不会再次导入，所以在工作台里改过的群和主人不会被旧文件盖掉。

也可以在 `docker-compose.yml` 的 `environment` 里写 `DAFEIYU_BOT_QQ`、`DAFEIYU_OWNER_QQ`、`DAFEIYU_ROOMS`、`DAFEIYU_MODEL_LANE`，密钥用 `DAFEIYU_MODEL_KEY_FILE` 和 `DAFEIYU_ONEBOT_TOKEN_FILE` 指向 Docker Secret。只有还没设置过时才会用到它们。

工作台放在 HTTPS 反向代理后面时，加上 `DAFEIYU_BEHIND_HTTPS=1`。

## 安全

容器不需要特权模式，也不接触 Docker 的控制接口。主程序、图片视频解码和工作台登录分别用不同的账号运行，密钥和聊天记录只有主程序的账号能读。和 Mac 版不同，主程序在容器里能连任意端口，包括局域网里的设备。介意的话，把容器放进单独的网络。

## 工具工坊和自我更新为什么没有

Docker 里没有 macOS 沙盒那样按程序限制的办法，现有的隔离还不够放心：

- 她写的工具能连任意端口，包括同一个网络里的 QQ 连接和模型服务。Mac 上只放行 80 和 443。
- 所有工具共用一个账号，前一个留下的程序可能影响后一个。两个工具同时改一个文件时，后保存的会盖掉先保存的。
- 自我更新要先跑一遍完整的测试，在容器里实测过不了。
- QQ 离线时装上的好更新会被误判成坏的，然后退回。

代码都还在 `docker/broker.py` 里，默认关闭。想接着做的话，从最新的 `main` 开分支，先补上按端口限制网络，并让每次运行各用一个账号。
