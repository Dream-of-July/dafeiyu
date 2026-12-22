<div align="center">

# <img src="web/ui-icon.png" width="56" alt="大肥鱼"> 大肥鱼

### 专为 QQ 聊天打造的 Harness

**给你的群养个会潜水的 AI 群友。**

群里一句「再看一集就睡」，谁想听机器人念八条睡眠建议啊？

模型只管想。什么时候开口、记得谁、能动什么、出错怎么退，都归大肥鱼管。

[先试玩](#先看看) · [看她接梗](#她会什么) · [装起来](#装起来) · [安全](SECURITY.md) · [配置说明](docs/CONFIG.md)

![macOS](https://img.shields.io/badge/macOS-Apple_Silicon-1d3566)
![Python](https://img.shields.io/badge/Python-3.11%2B-2566b4)
![依赖](https://img.shields.io/badge/Python_依赖-0-2f7fc9)
![许可](https://img.shields.io/badge/代码-MIT-5aa3da)

<img src="docs/images/home.jpg" alt="大肥鱼在工作台首页的夜色中闲聊">

</div>

<a name="先看看"></a>

## 先试玩，挑一句她没回的

Mac 上有 Git 和 Python 3.11+ 就能试，不用接 QQ 或填模型密钥。

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
python3 scripts/ui_preview.py --port 8000 --scenario live
```

打开 <http://127.0.0.1:8000>，在「聊天」下选第一个群，点「看了一眼，没说」查原因。再点她发的消息，看她为什么这么回。

<sub>试玩和截图均为合成数据，预览操作不会真的生效。</sub>

<a name="她会什么"></a>

## 有时候，最好的回复是少一条未读

偏要喊她评理呢？**（虚构示例）**

> **小林**　再看一集就睡<br>
> **阿岳**　你从第三集说到第十二集了<br>
> *（大肥鱼没插话。）*<br>
> **小林**　@大肥鱼 你帮我说句公道话<br>
> **大肥鱼**　他说「再看一集」，又没说这句话只能说一次

她先看群聊，再决定要不要开口。没人叫她，多半就在旁边看热闹。问她是不是 AI？她会大方承认。

<img src="docs/images/chat.jpg" alt="群聊里的消息详情和接话原因">

## 说好看完就睡，结果她先睡了

工作台首页的天色随时间变，她的表情跟着状态走。闲聊、专注、休息、睡觉各有时段。**睡着了就不回普通消息。**

昨天说好的事呢？她每天写日记，专门有一栏叫「答应过」。各群分开记，跟每个人有多熟也分开算。

| 今天几点睡 | 昨天答应了什么 |
| --- | --- |
| <img src="docs/images/rhythm.jpg" alt="作息页面"> | <img src="docs/images/memory.jpg" alt="记忆页面"> |

**躺着也能翻她的日记。** 手机和 Mac 连同一个 Wi-Fi，在工作台「设置 → 手机」扫码配对，再把工作台添加到主屏幕。

<p align="center">
<img src="docs/images/m-home.jpg" width="30%" alt="手机首页">
<img src="docs/images/m-chat.jpg" width="30%" alt="手机聊天页">
<img src="docs/images/m-her.jpg" width="30%" alt="手机上她的页面">
</p>

## 这条鱼还会给自己写工具

还剩九集，掐掉片头片尾，天亮前能看完吗？这种算时长的小工具，大肥鱼能自己写、自己测，通过了才用。

她连自己的代码都能改。新版试跑时起不来，或一直没响应，沙盒外的管理进程会自动退回上一版。

**工具能联网。** 大肥鱼在 [macOS 沙盒](SECURITY.md)里运行，工具能访问任意主机的 80 和 443 端口，**包括局域网里的设备**。

<a name="装起来"></a>

## 真要拉她进群，先备个小号

> [!WARNING]
> OneBot 类程序都不是腾讯官方提供的，用它们登录 QQ **有封号风险**。请用小号，后果自负。
>
> 只在 **SnowLuma 2.2.1** 上开发过，它的上游已停止公开。其他 OneBot 11 实现**没有实测过**。

**安装清单**

- **电脑**　只支持 macOS。用 [python.org](https://www.python.org/downloads/) 或 Homebrew 安装 Python 3.11+。沙盒里用不了 pyenv、uv 或 conda 的 Python。
- **QQ**　用小号登录支持 **OneBot 11 正向 WebSocket** 的程序。
- **模型**　任选 ChatGPT 订阅、API 密钥或兼容 OpenAI 接口的本机地址。
- **Node.js 22 以上**　用 ChatGPT 订阅或想让她改自己的代码时需要。

**三步入群**

1. 双击 `Setup.command`，按提示填她的 QQ、你的 QQ、要去的群和连接地址。
2. 双击 `Install.command`，等待工作台自动打开 <http://127.0.0.1:18765>。
3. 在「设置 → 模型」里连上模型，她就开始看群了。

| 想做什么 | 双击哪个文件 |
| --- | --- |
| 打开工作台 | `Open.command` |
| 停下她，保留数据 | `Stop.command` |
| 退回上一个版本 | `Rollback.command` |

数据放在 `~/Library/Application Support/ALuo/`。卸载时先停下她，再删除这个文件夹。

<a name="还不行的"></a>

## 能戳一戳，听不了语音

默认有 **40 个通用动作**，包括聊天、看群资料和记录、戳一戳、群管理。表情回应、精华、群文件、群公告和 QQ 空间等扩展动作需要[另外生成](NOTICE.md)。

- 她听不了语音消息，视频也只能看到部分画面。
- 名字「大肥鱼」和形象都写在代码里。性格和作息可以在设置里改。

<a name="怎么运作"></a>

## 想拆开这套 Harness 看看？

<img src="docs/images/how.svg" alt="QQ 群通过 OneBot 11 接入沙盒里的大肥鱼。她连接工作台、工具和模型，沙盒外的管理进程负责安装、重启和回退。">

运行时只用 Python 标准库，无需安装第三方 Python 包。

| 想看哪一块 | 从这里读起 |
| --- | --- |
| 她怎么接话、记人、安排作息和写工具 | `luo/` |
| 工作台和模型网关，无需构建 | `web/` |
| 安装、沙盒、升级和回退 | `mac/` |
| 测试和合成数据 | `tests/` |

## 许可

代码采用 [MIT](LICENSE) 许可，角色图片除外，详见 [NOTICE](NOTICE.md)。想参与开发，请看 [CONTRIBUTING](CONTRIBUTING.md)。

**喜欢这条会潜水的鱼，就给她点个 Star。** 觉得她哪句不该接？欢迎用虚构的群聊举例，提个 Issue。
