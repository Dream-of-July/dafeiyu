# 第三方内容与说明

- **代码** 使用 [MIT](LICENSE) 许可。
- **角色图片**（`web/ui-her*.webp`、`web/ui-face*.webp`、`web/ui-icon.png` 和 `docs/images/`）不在 MIT 范围内。它们随项目展示，不授权单独取用、商用或用来训练模型。自己部署时可以换成你的图，文件名和尺寸保持一致就行。
- **OneBot 11** 动作表按 [OneBot 11 标准](https://github.com/botuniverse/onebot-11) 重新编写。
- **SnowLuma** 的 SDK 和文档没有放进本仓库，它的许可不允许公开发布衍生内容。如果你手上有合法取得的 `@snowluma/sdk` 2.2.1 压缩包，可以在安装前运行 `python3 scripts/build_sdk_catalog.py 压缩包路径`，在自己电脑上生成完整动作表。生成的文件不要再分发，也别中途删掉：她用扩展动作写的工具会跟着停用。
- **B 站小程序卡片** 的字段含义参考了 [NapCatQQ](https://github.com/NapNeko/NapCatQQ) 的公开实现，代码是另写的。
- **Windows 安装包** 另外带有 CPython、Node.js 22 和 IANA 时区数据（来自 PyPI 的 `tzdata`），各按自己的许可。许可文本在包内的 `python/LICENSE.txt`、`python/node/LICENSE` 和 `python/tzdb/`。

本项目与腾讯、OpenAI、Anthropic、哔哩哔哩、小红书、SnowLuma、NapCatQQ 都没有关系。
