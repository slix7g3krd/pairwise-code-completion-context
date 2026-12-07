# pairwise-code-completion-context

## 领域

应用开发

## 主题

代码补全上下文

## 说明

作用域按词法、上下文按窗口、缓存按版本。

## 目录

- `ai/__init__.py`
- `ai/codecomp.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_codecomp.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
