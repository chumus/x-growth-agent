# X Growth Agent

在本机查看自己的 X 主帖如何传播，比较选题和写法，也可以手动查询 AI 新闻、评论和引用。后端使用 Python 标准库与 SQLite，浏览器界面使用原生 JavaScript。

## 启动看板

macOS，Python 3.9 或更高版本。在源码目录运行以下命令，然后打开 [本地看板](http://127.0.0.1:8877/#own)。

```sh
python3 app.py
```

也可以双击 `打开增长助手.command`。首次打开即可浏览空看板。访问已有归档只读取本机数据，查询 X 时使用你自己的开发者应用。

## 连接自己的 X 账号

1. 在你的 X 开发者应用中开启 OAuth 2.0，登记回调地址 `http://127.0.0.1:8877/callback`。看板请求 `tweet.read`、`users.read` 和 `offline.access`。
2. 将空白配置模板复制到本机数据目录。以下命令会保留已有配置。

   ```sh
   dir="${X_GROWTH_DATA:-$HOME/Library/Application Support/X Growth Agent}"
   mkdir -p -m 700 "$dir"
   (umask 077; cp -n settings.example.json "$dir/settings.json")
   ```

3. 在该目录的 `settings.json` 填入自己的 `client_id`。机密客户端还需填写 `client_secret`。如使用应用级认证读取公开数据，填写 `bearer`；可用 `expected_user_id` 限定允许绑定的 X 用户 ID。
4. 重启看板，在「账号复盘 → 账号连接」点击「连接 X 账号」。由你手动触发后续采样。OAuth 令牌、数据库和本地日志保存在同一数据目录。

## 从哪里开始

| 页面 | 可以做什么 |
| --- | --- |
| 账号复盘 | 按时间窗手动更新主帖，查看曝光增速、同次采样互动率、选题对比和系列表现，导出 JSON。 |
| 互动跟进 | 按需读取提及或某条主帖的引用，记录哪些评论已处理。 |
| 新闻监控 | 比较关键词最近一小时的讨论量与历史均值，按需查看源帖和 X 聚合新闻。 |
| 潜在爆款 | 在启用的英文信源中查询近期主帖，按每分钟平均互动量寻找值得跟进的讨论。 |
| 同行分析 | 查看本地已有的同行内容和统计。 |

费用提示采用本地估算，实际金额以 X 开发者控制台为准。部分指标受应用权限限制。MIT 许可覆盖本项目代码，使用者需自行取得 X API 访问权限。

## 开发与验证

`app.py` 提供本地 HTTP 服务，`web/` 包含页面和图表。`account.py` 处理授权与账号读取，`budget.py` 记录请求费用估算，`radar.py` 实现手动热点扫描。可通过 `X_GROWTH_DATA` 指定独立数据目录。

测试使用本地样本。前端测试需要 Node.js 22 或更高版本。

```sh
python3 -m unittest discover -q
node --test test_*.cjs
```
