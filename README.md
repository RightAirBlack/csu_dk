# csu-dk（个人版）

中南大学自动打卡个人自用版。基于 Python 3.14+、FastAPI、SQLite、Jinja2 和 htmx，支持本机校园网直连、可选访问口令与个人邮箱异常提醒。

## 启动

确保运行本程序的电脑处于校园网内，然后执行：

```bash
uv sync
cp .env.example .env
uv run python -m app
```

默认监听 `http://127.0.0.1:8443/`，免登录直达管理面板，直接添加并验证学号即可自动打卡。

## 常用可选配置

详细说明见 [`.env.example`](.env.example)：

- **访问口令**：如需通过局域网或反向代理访问，设置 `CSU_DK_PASSWORD` 启用口令登录（监听非本机地址时强制要求设置口令）。
- **个人邮箱异常提醒**：仅在学校密码失效、当日自动打卡失败或打卡时段调整导致设置重置时发邮件提醒（留空则不发邮件）。以 QQ 邮箱为例，开启网页端 POP3/SMTP 服务后填入授权码即可：
  ```dotenv
  CSU_DK_SMTP_HOST=smtp.qq.com
  CSU_DK_SMTP_PORT=465
  CSU_DK_SMTP_USER=你的QQ邮箱@qq.com
  CSU_DK_SMTP_PASSWORD=你的16位授权码
  ```
- **校园网代理（服务器推荐搭配 goTrust）**：`CSU_DK_PROXIES` 留空时默认走本机直连；在服务器上使用 `goTrust` 等提供校园网 HTTP 代理时，配置：
  ```dotenv
  CSU_DK_PROXIES=http://127.0.0.1:1081
  ```
- **远程访问管理面板（二选一）**：
  - 保持 `CSU_DK_HOST=127.0.0.1`，本地通过 `ssh -L 8443:127.0.0.1:8443 user@服务器IP` 转发后访问 `http://127.0.0.1:8443/`（免口令且不暴露公网端口）。
  - 或设置 `CSU_DK_HOST=0.0.0.0` 并配置 `CSU_DK_PASSWORD=你的访问口令`，直接访问 `http://服务器IP:8443/`（推荐配合反向代理 HTTPS 并将 `CSU_DK_COOKIE_SECURE=true`）。

## 项目结构

```text
.
├── app/
│   ├── main.py / ui.py        API 与网页入口
│   ├── accounts.py / auth.py  账号管理与口令会话
│   ├── checkin.py             学校登录与打卡
│   ├── scheduler.py           自动调度与重试
│   ├── mailer.py              个人 SMTP 异常通知
│   ├── buildings.py           楼栋定位与坐标缓存
│   ├── db.py / schema.sql     SQLite 数据访问与表结构
│   ├── config.py / crypto.py  配置与凭据加密
│   ├── csu/                   学校接口客户端
│   ├── templates/             页面与邮件模板
│   └── static/                样式与脚本
├── test/                      测试
└── tools/                     工具
```

## 测试

```bash
uv run pytest
uv run ruff check .
```

## 致谢

- CAS 登录流程参考自 [@Dislink](https://github.com/Dislink)
- 管理界面使用 [htmx 4.0.0](https://htmx.org/)（MIT License）

## 许可证

[MIT](LICENSE)
