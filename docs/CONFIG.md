# 配置说明

多数人用不到这一页：第一次打开工作台时，网页会问完所有必填项，其余的也在工作台里改。习惯用终端的，可以在安装前双击 `Setup.command`，问的是同样的内容。

## 文件放在哪

```
~/Library/Application Support/ALuo/
├── data-live/          她的数据：聊天、记忆、设置
│   ├── live.json       连接设置，首次设置时生成
│   ├── setup.json      设到一半的内容，设完就删
│   ├── model.secret    模型密钥（也可能没有）
│   └── snowluma.secret OneBot 口令（也可能没有）
├── fence.json          可选，放行本机端口
├── releases/           装过的各个版本
└── install.log         安装记录
```

文件夹权限是 0700，设置文件是 0600。改成别的权限，她会拒绝读取。

## 接 QQ

在 OneBot 11 程序里打开**正向 WebSocket**，监听 `127.0.0.1`，设一个口令，然后把地址和口令填进工作台的首次设置。常见的地址是 `ws://127.0.0.1:3001/`。

- 地址末尾不要带 `/api` 或 `/event`，她要的是两者合一的那个。
- 只接受这台 Mac 上的地址。程序跑在 Docker 或虚拟机里的话，把端口映射到 `127.0.0.1`。

## `live.json`

想改 QQ 号、群或地址，最省事的是先双击 `Stop.command`，再跑一次 `Setup.command`。它会先备份再覆盖。手动改也可以：

```json
{
  "enabled": true,
  "send": true,
  "old_sender_stopped": true,
  "bot": "10001",
  "owner": "10002",
  "owner_name": "机主",
  "owner_pronoun": "TA",
  "rooms": ["20001", "20002"],
  "aliases": {"20001": "朋友群"},
  "url": "ws://127.0.0.1:3001/",
  "access": {"file": "snowluma.secret"},
  "provider": {
    "lane": "local",
    "base": "http://127.0.0.1:18766/v1",
    "model": "gpt-6.1-terra",
    "consent": true,
    "key": {"file": "model.secret"}
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `bot`、`owner` | 她的 QQ 号，和你的 QQ 号。她只按号码认你，改昵称冒充没用。换主人在工作台「她」→「性格」→「主人」里操作，别直接改这里：另外两个文件也记着主人的号 |
| `owner_name`、`owner_pronoun` | 她怎么称呼你。代词填她、他或 TA |
| `rooms`、`aliases` | 她能去的群，和你给群起的名字 |
| `old_sender_stopped` | 同一个 QQ 号上没有别的机器人在跑。不是 `true` 时她只等着，不说话，免得一条消息回两遍 |
| `provider` | 模型线路。`18766` 是自带的网关，用 ChatGPT 订阅时填它。这时也要有 `model.secret`，里面放一串自己随机生成的字符，只用来连本机的网关 |

检查有没有写对：

```sh
./Setup.command --check
```

输出 `ready` 说明设置能用。它不会真的去连 QQ 和模型。

## 换模型

工作台 → 设置 → 模型。可以登录 ChatGPT 订阅，也可以添加 API 接口。只用 API 的，填好密钥后把「模型线路」选成「仅使用付费接口」。用订阅需要 Node.js 22 以上。

## 不理命令和代码

工作台 → 设置 → 聊天对象，最上面的「忽略命令和代码」。默认开着：整条消息是 `#sl`、`/help`、`!ping` 这类英文命令，或者 `#菜单`、`#帮助` 这类常见中文命令，或者夹着 `<system>`、`<|im_start|>`、手写的 `[CQ:` 这类伪装成系统消息的代码时，她不看、不回，也不记，你发的也一样。`#今天好开心`、`/微笑` 和平常说话不受影响。群里拿命令打掩护骂人、发广告的，管群照样看得到。它挡不住用大白话哄她的人，那由沙盒兜底。

QQ 接入端可能自带命令，例如 SnowLuma 的 `#sl` 会自己回一条状态，不经过她。要关掉它，去 SnowLuma 的设置里关状态命令。

## 放行本机端口

她在沙盒里，默认连不到这台 Mac 上的其他服务。要让她用本机的模型或工具，在 `ALuo` 文件夹里建一个 `fence.json`，权限 0600，然后重启工作台：

```json
{"ports": [11434]}
```

最多 8 个端口，范围 1024 到 65535，不能用 18765 到 18768。向导里填过的 QQ 和模型端口已经放行，不用再写。

## 手机访问

工作台 → 设置 → 手机。打开后用手机扫码配对。手机要和 Mac 在同一个 WiFi 里。

## 卸载

双击 `Stop.command`，再删掉 `~/Library/Application Support/ALuo/`。聊天和记忆会一起删掉，不能恢复。
