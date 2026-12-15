# 部署 reSKILL

一个进程、一个端口、一个工作目录。没有 broker、没有 sidecar、也没有迁移步骤：SQLite 文件在首次使用时创建。

## 进程对外提供什么

在真实服务上实测（`app.make_server(0, host="127.0.0.1")`）：

| 路径 | 回答 |
| --- | --- |
| `GET /` | `200 text/html`——页面 |
| `GET /static/reflux.js` | `200 text/javascript`——reflux 的 `www/static/` 资源，含 fluxen 运行时与 `g2chart` addon 模块 |
| `GET /ws` | WebSocket 升级——帧通道 |
| `GET /internal/views` | `405`（GET 不是写入）；对端不在白名单上时 `403` |
| `GET /nope` | `200 text/html`——未知路径回落到页面，交给客户端路由 |

## 运行

```
uv run python -m reskill --host 127.0.0.1 --port 8000
```

`--host` 默认 `127.0.0.1`，`--port` 默认 `8000`。没有理由就不要改 host：绑定回环是硬保证，白名单只是把同一条规则再说一遍。

**工作目录就是状态**。放到一个专用目录里运行，因为 reSKILL 写的一切都落在它旁边：

- `.reskill/channels.sqlite3`——频道与消息（含每条消息的 `views` 行）
- `.reskill/rbac.sqlite3`——RBAC 后端维护的权限表
- `.reskill/skills_tree.sqlite3`——技能目录索引
- `.reskill-settings.json`——设置页的 uplink

备份这个目录就是备份整个应用；把它搬到另一台机器就是搬迁整个应用。

**技能**来自 `skills.path`，默认 `["."]`——根目录下某个子目录里有 `skill.py` 或 `SKILL.md` 就是一个技能，其余子目录忽略。部署时显式设置：

```kdl
skills {
    path "/srv/reskill/skills"
}
```

**配置**是工作目录下的 `config.kdl` / `config.toml` / `config.yaml`（用 `SKILLFORGE_CONFIG` 换名字），或 `SKILLFORGE__` 前缀的环境变量，嵌套用 `__`（如 `SKILLFORGE__SKILLS__PATH`）。环境变量优先于文件。

## systemd

```ini
[Unit]
Description=reSKILL
After=network.target

[Service]
User=reskill
WorkingDirectory=/srv/reskill
ExecStart=/srv/reskill/.venv/bin/python -m reskill --host 127.0.0.1 --port 8000
Environment=RESKILL_INGRESS_ALLOW=127.0.0.1/32,::1/128
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## 反向代理

这套布局的安全只靠两条规则，其余都是管道。

1. **应用只监听回环。** 让 `/internal/*` 上不了网络的正是这一条，不是白名单。
2. **代理拒绝 `/internal/`。** 白名单读的是 `Request.peer`——socket 的对端地址——同机代理看上去就是回环，会被放行。误把 `/internal/` 转发出去，正是这条规则要防的事故。

```nginx
server {
    listen 443 ssl;
    server_name reskill.example.com;

    # 永不转发：否则同机代理在白名单眼里就是回环。
    location /internal/ { return 404; }

    location /ws {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 3600s;   # socket 长期存在；服务端自己的心跳是 10s
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

`X-Forwarded-*` 只给日志用：reSKILL 不信任任何转发头做访问判定，伪造它换不来一次写入。不支持子路径部署——页面、`/static/`、`/ws` 都是根绝对路径；用子域。

如果技能子进程跑在**另一台**机器上、必须写节点，只为那个网段放宽白名单——永远不要写 `0.0.0.0/0`：

```
RESKILL_INGRESS_ALLOW=127.0.0.1/32,::1/128,10.12.0.0/24
```

## 健康检查

`GET /` → `200 text/html` 是最便宜的一枪，或者在 `/ws` 上做一次 WebSocket 握手。不要指向 `/internal/views`：那里的 GET 按设计是 `405`，对端或 body 不对是 `403`/`400`，监控会把健康的服务读成坏的。

## 备份、恢复、回滚

- **备份**：停服务，拷贝工作目录。SQLite 文件就是全部。
- **恢复**：把目录放回去，起服务。
- **回滚**是同一操作的反方向：停服务，把代码/venv 切回上一个构建，起服务。本项目的 schema 变更只加带默认值的列（例如 `channel_messages.views`）；不认识该列的旧构建按显式列名读表，会忽略它，所以旧构建能直接跑在同一个库上。记忆数据不在这台目录里——回滚 reSKILL 不会碰到它。

## 记忆（可选）

`memory_pg` 扩展（`src/reskill/extensions/memory_pg/`）认领 `memory.open`、`memory.task.gate` 与 `llm.tools`。在 `[extensions] enabled = [..., "memory_pg"]` 中启用，设 `[memory] enabled = true`，配置 `[postgres]`（或用 `[extension.memory_pg]` 覆盖，含 `dsn`）。驱动用 `uv sync --extra memory-pg` 安装。`session_messages`、`session_checkpoints` 等表属于记忆库。

## 迁移 SkillForge 历史

```bash
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3 --dry-run
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3
```

`--dry-run` 只读并计数不写入；`--channel-dsn` 指向 PostgreSQL channel store；`--json` 输出机器可读报告。失败 block 会带消息、序号、kind、原因列出，消息文本保留；不变性检查比对已复制会话与源库记忆表行数。

## 认证

`build_app()` 默认 `auth=True`：登录面与 token 表属于 reflux，reSKILL 的 auth 扩展提供验证器（`core/config.py` 的 `AuthConfig`——token 接口、提取器、响应路径）。`auth=False` 是给测试和可信单机用的；能从外部访问的部署不应使用它。