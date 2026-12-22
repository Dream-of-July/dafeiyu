# 参与

先跑测试，再提 PR。运行时只用 Python 标准库，请不要加依赖。

```sh
# Python 测试（需要 macOS 和 python.org 或 Homebrew 的 Python 3.11 以上）
for t in tests/test_*.py; do PYTHONPATH=.:tests python3 -B -m unittest "$(basename "$t" .py)" || break; done

# 界面和模型网关（网关只在私有文件夹里启动）
chmod -R go-rwx web tests
for t in tests/test_*.mjs; do node "$t" || break; done

# 不接 QQ，用合成数据看界面
python3 scripts/ui_preview.py --port 8000 --scenario live
```

- 测试和截图只用编造的数据，不要放真实聊天、昵称或 QQ 号。
- 改动沙盒（`mac/fence.py`、`mac/broker.py`）时，请说明多放开了什么、为什么需要。
- 界面文案用短句，说清会发生什么。
