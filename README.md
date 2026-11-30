# 操作 Token 计量

这个项目是给这台 Windows 电脑用的本机记录器。用户登录后窗口自动打开，记录窗口切换、点击、滚动和热键，直到停止；再按 [PROTOCOL.md](PROTOCOL.md) 里写死的文字协议，估算如果这些操作交给电脑代理来做，大约要花多少 token。

这个数字不是 Cursor、网页或模型 API 的真实账单，也不含截图 token。日志只写在本机 `%LOCALAPPDATA%\TokenMeter`，不上传。

不记录按键内容、剪贴板和点击坐标。窗口标题会留在本机日志里；标题里带密码、验证码等少量关键词时会省略标题。这不是完整脱敏。

## 运行

在这个目录执行：

```text
py -3 -m token_meter
```

第一次运行会在当前用户的「启动」文件夹放一个快捷方式。下次登录会再打开窗口。窗口里可以取消登录自启。

关掉窗口只会缩到任务栏。按「停止并退出」才会结束这一次记录并写出最终报告。

## 报告

- 会话报告：`%LOCALAPPDATA%\TokenMeter\sessions\<时间>\report.txt`
- 动作流水：同一目录的 `actions.jsonl`
- 最近一次：`%LOCALAPPDATA%\TokenMeter\latest_report.txt`

主数字是文字协议下的估算。它不是 API 账单，也不含截图 token。

## 检查

```text
py -3 -m unittest discover -s tests -v
py -3 -m token_meter --check-hooks
```
