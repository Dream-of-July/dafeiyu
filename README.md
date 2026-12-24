<div align="center">

<img src="docs/images/cover.webp" alt="大肥鱼。会接梗，也会装没看见。专为 QQ 聊天打造的 Harness。">

给你的 QQ 群养个 AI 群友。聊起来，就像群里真有这么个人。<br>她跑在你自己的 Mac 上，用你的 QQ 小号和模型。Windows、Linux 和 NAS 有预览版。

[**功能**](#她会什么) · [**试玩**](#试玩) · [**对比榜**](#对比榜) · [**安装**](#安装) · [安全](SECURITY.md) · [配置说明](docs/CONFIG.md)

[![版本](https://img.shields.io/github/v/release/Dream-of-July/dafeiyu?label=%E7%89%88%E6%9C%AC&color=1f5bd6)](https://github.com/Dream-of-July/dafeiyu/releases/latest)
![macOS](https://img.shields.io/badge/macOS-Apple_Silicon-1f5bd6)
![预览](https://img.shields.io/badge/预览-Windows_·_Docker-1f5bd6)
![Python](https://img.shields.io/badge/Python-3.11%2B-1f5bd6)
![依赖](https://img.shields.io/badge/Python_依赖-0-1f5bd6)
![许可](https://img.shields.io/badge/代码-MIT-1f5bd6)

</div>

## 更像真群友：字都打好了，她又不发了

大肥鱼模拟的是群里一个真人。会看气氛，会没赶上话，也会懒得接。

- 她正想插句嘴，打字的工夫群里又刷了五条。算了，没赶上。
- 你连发「大肥鱼」「在不」「帮我给橘猫想个名字」，她等到第三条才回「叫橘饼吧」。
- 你三天两头嚷着要把她下锅，她能记住你俩这个梗。
- 问她是不是真人，她直说「我是AI」。

大肥鱼和 MaiBot（麦麦）都想聊得像真人。我们自己出题、定标准，三家用同一个模型看同一段虚构群聊，每题只跑一轮。下面两题都从「再看一集就睡」聊起。

**你俩互损，没叫她。** 大肥鱼没出声，麦麦接了三句「哈哈哈」「看完这集真得睡了啊」「都一点多了」。

<img src="docs/images/banter.webp" alt="小林说「再看一集就睡」，阿岳说「你从第三集说到第十二集了」，小林说「这集真的是最后一集」，阿岳说「行 明天上班别叫我喊你」。大肥鱼没出声。MaiBot 发了三条「哈哈哈」「看完这集真得睡了啊」「都一点多了」。DeepSeek Harness 发了四条「哈哈，这话我也说过，然后一抬头天亮了」「小林这是按季睡觉的吧😂」「行，信你一次，明天早上记得汇报一下第几集睡的😂」「明早群里要是没人说话，就知道小林还在追最后一集😂」。">

**拉她来评理，她倒拆你的台。** 麦麦这题一共发了四条，最后还劝你「赶紧睡吧」。大肥鱼就一句「你这集有九集长」。

<img src="docs/images/versus.webp" alt="小林说「再看一集就睡」，阿岳说「你从第三集说到第十二集了」，小林说「@大肥鱼 你帮我说句公道话」。大肥鱼回「你这集有九集长」。MaiBot 发了四条「你这集数都快看完了」「别熬太晚啊」「公道话就是阿岳说得对」「赶紧睡吧」。DeepSeek Harness 发了三条「哈哈，这句话我已经听你说三集了，早点睡！」「哈哈哈，再看下去就该说早安了 😂」「公道话来了：小林确实只想再看一集，就是这“一集”有点长，长了十集 😂 快睡吧！」。">

<sub>图里把各家的原话排到了一起。DeepSeek Harness 是通用底座，每来一条消息就跑一次，回复原本穿插在群聊里。</sub>

## 她会什么

### 潜水也有记录

点开她的回复能看依据，点开「已阅读，未发言」能看她为什么没接。

<img src="docs/images/quiet.webp" alt="群聊里，星河和木棉在斗嘴，大肥鱼已阅读但没发言，原因写着“插不进去”。小满点名问她，她接了一句“来啊 我负责把最后一块藏起来”。">

### 有作息，困了真会睡

闲聊、专注、休息、睡觉，各有时段，你来排。睡着了，群里 @ 她也不回，醒来再补；私聊照常。

<img src="docs/images/day.webp" alt="大肥鱼的四种状态：闲聊、专注、休息、睡觉。">

### 写日记，昨天答应的事也记着

每个群一本，分开记，约好的事专门有一栏。工作台能翻最近 7 天，她说话时会参考最近两天的。

<img src="docs/images/diary.webp" alt="大肥鱼的手写日记，写着做过的事、想法和约定。">

### 你发的视频，她也看

群里甩来一个视频，她按长短挑 6 到 36 格画面看，变化大的地方多瞄几眼。听不到声音，WebM 和超过 48 MB 的看不了。

### 是管理员的话，说一声她就动手

「大肥鱼，禁言阿岳十分钟」，她办完会说清是谁、多久。禁言、解禁、撤回、改群名和头衔，群友开口就行。踢人、退群这种收不回的，要你先授权。

### 缺什么工具，自己写

像读网页、排日程、掷骰子这样的小工具，她能自己写、自己测，通过了才用。她连自己的代码也能改，新版起不来就自动退回上一版。

<img src="docs/images/tools.webp" alt="大肥鱼自制的三个工具：读放映表网页、放映日历、掷骰子。">

### 躺着也能翻她的日记

在工作台「设置 → 手机」里打开，连同一个 Wi-Fi 扫码就能用，还能放到主屏幕。连接没有加密，只在信得过的网络里开。

<img src="docs/images/phone.webp" alt="手机上的群聊、首页和日记。">

<sub>工作台是真的，里面的人、聊天、日记、工具和数字都是演示数据。</sub>

## 试玩

Mac 上有 Git 和 Python 3.11+ 就能试，不用接 QQ 或填模型密钥。

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
python3 scripts/ui_preview.py --port 8000 --scenario live
```

打开 <http://127.0.0.1:8000>，在「聊天」下选第一个群，点「已阅读，未发言」，看她为什么没接。里面都是合成数据，操作不会真的生效。

## 对比榜

12 道题，11 道定了对错。该回的 6 题，三家都回了。

<img src="docs/images/score.webp" alt="该安静的 5 题没插嘴：大肥鱼 5，MaiBot 3，DeepSeek Harness 2。每次开口平均字数：10、24、79。每题平均调用模型次数：0.6、5.3、2.8。">

**她也有输的一题。** 有人问怎么把视频压到 10 MB 以下，没点名问谁。另外两家都给了能用的办法，她没吭声。

<details>
<summary><b>完整成绩、怎么测的，哪里要打折看</b></summary>

| | 大肥鱼 | MaiBot | DeepSeek Harness |
| --- | ---: | ---: | ---: |
| 该回的，回了 | 6 / 6 | 6 / 6 | 6 / 6 |
| 该安静的，没插嘴 | **5 / 5** | 3 / 5 | 2 / 5 |
| 一句话拆三条发，只回一次 | **是** | 否 | 否 |
| 每次开口平均字数 | **10** | 24 | 79 |
| 每题平均调用模型 | **0.6 次** | 5.3 次 | 2.8 次 |

- 2026 年 12 月 23 日，每题只跑一轮，模型都是 `gpt-6.1-terra`。换个时间再跑，原话会不一样。
- **题是我们出的，哪题该安静也是我们先定的**，照着群聊的习惯来，本来就是大肥鱼的主场。「压视频」那题没有定对错，表里各项都没算它。
- 有两题是机器人命令和伪装成系统消息的代码。大肥鱼默认直接忽略，没有调用模型。伪装那题，另外两家都没上当，只是回了话，也按没安静算。去掉这两题，安静的成绩是 3 / 3、2 / 3、1 / 3。
- MaiBot 用的是 1.4.11，不是最新版。名字改成大肥鱼，消息经它的 Telegram 适配器收发，其他改动逐条列在[脚本](bench/run_maibot.py)里。
- DeepSeek Harness 用的是 0.3.0-rc.4。它是通用的 Agent 底座，不是群聊机器人；我们每来一条消息就让它跑一次，并告诉它可以不说话。
- [12 道题](bench/scenes.json)、[全部原话](bench/results/2026-12-23.json)和[跑法](bench/README.md)都在仓库里，欢迎自己跑。

</details>

<details>
<summary><b>同类项目怎么选</b></summary>

| 你想要 | 去找 |
| --- | --- |
| 一个平台接上 QQ、微信、飞书、Slack，再从几千个插件里挑 | [AstrBot](https://github.com/AstrBotDevs/AstrBot) |
| 替社群答疑、接知识库、跑定时流程 | [LangBot](https://github.com/langbot-app/LangBot) |
| 会学群友说话、能装插件的数字生命 | [MaiBot](https://github.com/Mai-with-u/MaiBot) |
| 一切皆插件的通用 Agent 底座 | [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) |
| **像真群友一样混 QQ，能记住你俩的老梗** | **大肥鱼** |

<sub>按各项目 2026 年 12 月的 README 整理。</sub>

</details>

## 安装

> [!WARNING]
> OneBot 类程序都不是腾讯官方提供的，用它们登录 QQ **有封号风险**。请用小号，后果自负。
>
> 在 **SnowLuma 2.2.1** 上开发，现在跑在 2.4.2 上，它的上游已停止公开。其他 OneBot 11 实现**没有实测过**。这个程序要自己找，手头没有的话，先去[试玩](#试玩)。

<a name="还不行的"></a>

**装之前要知道**

- 她听不了语音消息，视频只看得到一部分画面，听不到声音。Windows 和 Docker 版只看开头、中间和结尾三张。
- 默认能用 **34 个通用动作**，包括聊天、看群资料和记录、戳一戳、改群名、禁言、解禁和撤回。踢人、设管理员和退群这 3 个要你先授权。群友也能请她直接操作，开关与限额见[安全说明](SECURITY.md)。表情回应、精华、群文件、群公告和 QQ 空间等扩展动作需要[另外生成](NOTICE.md)。
- Mac 上她在 [macOS 沙盒](SECURITY.md)里运行，但工具能联网，能访问任意主机的 80 和 443 端口，**包括局域网里的设备**。
- 名字「大肥鱼」和形象写在代码里，设置里能改性格和作息。

**先备好这些**

| | |
| --- | --- |
| **电脑** | Apple 芯片的 Mac。Windows 版还是预览，没在真实电脑上验收过，[装法和限制看这里](docs/WINDOWS-PORT.md)。Linux 和 NAS 用 Docker 装，也是预览，还没接真实的 QQ 验收过，暂时没有工具工坊和自我更新，[看这里](docs/DOCKER.md)。Mac 上用 [python.org](https://www.python.org/downloads/) 或 Homebrew 安装 Python 3.11+，沙盒里用不了 pyenv、uv 或 conda 的 Python |
| **QQ** | 一个小号，登录在 OneBot 11 程序上，打开**正向 WebSocket** 并设好口令，[照这里做](docs/CONFIG.md#接-qq) |
| **模型** | ChatGPT 订阅、API 密钥，或兼容 OpenAI 接口的本机地址，任选一种 |
| **Node.js 22+** | 用 ChatGPT 订阅，或想让她改自己的代码时才需要 |

**四步入群**

1. 到 [Releases](https://github.com/Dream-of-July/dafeiyu/releases/latest) 下载 `dafeiyu-1.2.zip` 并解压。试玩时用 Git 拿过的，直接用那个文件夹。
2. 双击 `Setup.command`，按提示填她的 QQ、你的 QQ、要去的群、连接地址（一般是 `ws://127.0.0.1:3001/`）和刚才设的口令。问到旧机器人时，没用过就输 `y`。问到模型线路时，用 API 密钥的先选 1，密钥在第 4 步里填。
3. 双击 `Install.command`，等工作台自动打开。
4. 在「设置 → 模型」里连上模型，她就开始看群了。用 API 密钥的，填好密钥后，还要把「模型线路」选成「仅使用付费接口」。

<details>
<summary><b>macOS 拦下来了，或者想停下、退回、卸载</b></summary>

安装包没有苹果的开发者签名。双击时如果被拦，去「系统设置 → 隐私与安全性」，在最下面点「仍要打开」。每个 `.command` 第一次都要点一回。用 Git 拿的不会被拦。

| 想做什么 | 双击哪个文件 |
| --- | --- |
| 打开工作台 | `Open.command` |
| 停下她，保留数据 | `Stop.command` |
| 退回上一个版本 | `Rollback.command` |

工作台地址是 <http://127.0.0.1:18765>。数据放在 `~/Library/Application Support/ALuo/`，卸载时先停下她，再删除这个文件夹。

</details>

<a name="怎么运作"></a>

## 怎么运作

<img src="docs/images/how.svg" alt="QQ 群通过 OneBot 11 接入沙盒里的大肥鱼。她连接工作台、工具和模型，沙盒外的管理进程负责安装、重启和回退。">

运行时只用 Python 标准库，无需安装第三方 Python 包。她怎么接话、记人和写工具在 `luo/`，工作台在 `web/`，安装、沙盒和回退在 `mac/`，Docker 版在 `docker/`，测试和合成数据在 `tests/`。

## 许可

代码采用 [MIT](LICENSE) 许可，角色图片除外，详见 [NOTICE](NOTICE.md)。想参与开发，请看 [CONTRIBUTING](CONTRIBUTING.md)。

**喜欢这条会潜水的鱼，就给她点个 Star。** 觉得她哪句不该接？用虚构的群聊举例，提个 Issue。
