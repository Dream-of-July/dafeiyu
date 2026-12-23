# 群聊对比

在 `Dafeiyu-Integrated` 目录设定 `BENCH_UPSTREAM`（含版本路径）、`BENCH_MODEL` 和 `BENCH_KEY_FILE`（密钥文件路径）。设定 `DOCKER_HOST` 指向测试 Docker，预装 MaiBot 1.4.11 镜像 `74640672289f`。设定 `BENCH_DSH` 指向 dsh 0.3.0-rc.4，Node 路径默认 `/usr/local/bin/node`，可用 `BENCH_NODE` 覆盖。dsh 隔离使用 macOS 的 `sandbox-exec`。

```sh
python3.12 bench/run_all.py --runs 1 --out /tmp/wo-bench
python3.12 bench/score.py /tmp/wo-bench/results.json
```

`--cap` 限制整次代理接收的请求数，涵盖生成、模型目录和 embedding。评分排除 `any` 和失败场景。字数和条数按有回复的场景取均值，字数去掉空白。Markdown 按含列表或标题的消息计数。

本地冒烟可运行 `python3.12 tests/test_bench.py --fake-model`，将输出的本地地址用作 `BENCH_UPSTREAM`，将 `BENCH_KEY_FILE` 指向临时空文件。

## 本机模型网关

在 `Dafeiyu-Integrated` 目录打开 `BENCH_GATEWAY=1`。上游默认是 `http://127.0.0.1:18766`，模型为 `gpt-6.1-terra`，`BENCH_KEY_FILE` 指向已有的网关密钥文件。下面的命令选跑两个系统和两个场景。

```sh
BENCH_GATEWAY=1 python3.12 bench/run_all.py --systems dafeiyu,dsh --scenes judge,split --parallel 2 --out /tmp/wo-bench-gateway
```

网关走付费 API 时，再设 `BENCH_PAID_MODEL`，写网关当前选用的模型名。这一轮只接受该模型，线路或模型一变就停；不设时只接受订阅。结束时打印整轮的输入和输出 token 数。

代理把多轮消息和工具定义转成网关接受的两条消息及 JSON 输出要求，再把回复还原成调用方所需的 Chat Completions 格式（包括 SSE）。每次生成前检查 `/health`，线路不符时本轮立即以错误退出。健康检查和发送是两次独立请求，跑的时候不要改线路。

模型没按要求的 JSON 外壳作答时，代理重新生成，最多再试两次，结束时按系统打印次数。外壳是代理加的要求，不算被测系统的错。

每次请求都固定用 `max_tokens: 8000` 走开发线，避免占用线上机器人的聊天线。网关请求串行发送。每题从最后一条输入等待 60 秒，仍有该题请求在代理排队或执行时最多再等 180 秒，实际等待写入 `waited_seconds`。

`--systems` 和 `--scenes` 默认选全部，`--parallel` 默认是 12。复用 `--out` 补跑时，`results.json` 只替换同一系统、轮次和场景的记录。MaiBot 另外受 `BENCH_MAIBOT_PARALLEL` 限制，默认 1，最多 2。启动前先检查 Docker 所在机器至少有 3500 MB 可用内存，启动后再通过 `inspect` 核对内存上限。

离线冒烟可用 `python3.12 tests/test_bench.py --fake-gateway`，将它打印的本机地址设为 `BENCH_UPSTREAM`，并使用仅包含测试占位值的 `BENCH_KEY_FILE`。占位值见 `tests/test_bench.py` 的 `StrictGateway`，实跑 dafeiyu 和 dsh 时使用上面的系统选择。
