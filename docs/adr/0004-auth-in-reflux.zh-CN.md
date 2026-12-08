# 0004 — 认证归 reflux，SkillForge 的校验流程移入 reSKILL

[English](0004-auth-in-reflux.md) | 简体中文

Status: **Accepted**（2026-12-07），**已落地**：`src/reskill/extensions/auth/flow.py` 的 `AuthFlow`（static/token）、包内 `reskill/extensions/auth` 的 `api.login` 贡献、reflux `login` seam 与自定义登录页；auth 扩展不注册旧服务端路由，`/ext/call` 不保留。集成测试见 `tests/test_auth.py`。认证实现由扩展认领，见 ADR 0005。

## 1. 背景

SkillForge 的认证是一个扩展：

- `auth.authenticate` 从 HTTP 请求的 headers/cookies/query 提取凭据；
- 返回 `AuthResult`，由 `server/auth.py` 构造成 `AgentContext`；
- `auth:request:me` 通过 `/ext/call` 暴露给前端；
- token 存储与请求入口都是 FastAPI 适配层。

reflux 有自己的 login seam、token 表、`auth=True` 门禁和设备身份。如果两套并存，就会出现两个身份源、两个 token、两套登录页面。

## 2. 决定

- 身份、token、登录页面、logout 全部归 reflux。
- 参数校验逻辑从 SkillForge 的 auth 扩展移入 `reskill/extensions/auth/flow.py`，由 `@app.hooks.login()` 调用。
- 不再把 `auth` 作为核心注册分支；认证实现由包内 `reskill/extensions/auth` 认领，`auth:request:me` 没有等价物。
- `ctx.user` 与 `ctx.session` 作为 `AgentContext` 的身份来源。
- 需要外部令牌的部署，在 reflux 的登录表单或 `ctx.query` 里传入令牌；不保留 header 直读路径。

## 3. 形状

```python
@app.hooks.login()
async def login(ctx, credentials, mode):
    result = await verify(
        token=credentials.get("token"),
        query=ctx.query,
        mode=mode,
    )
    if result is None:
        return (False, "认证失败")
    return (True, result.user_id, {"metadata": result.metadata})
```

`verify()` 保留 SkillForge 现有的两种模式：

- `static`：配置身份，登录只做确认；
- `token`：校验外部发来的令牌。

只是凭据来源从请求头/ cookie 变成 reflux 的 credentials/query。令牌本身不再存进 SkillForge 的 token 表；reflux 登录成功后签发自己的 opaque token。

## 4. 用户与会话

- `ctx.user` → `AgentContext.user_id`。
- 登录时返回的 `info` 存进 reflux 的 session；扩展需要的角色/租户从 `ctx.session` 取。
- `ctx.data["session_id"]` 保存当前聊天会话；重连后由页面参数或 store 恢复。
- 不同 device 同一 user 的会话恢复由业务决定；reflux 只保证同一连接的一致性。

## 5. 后果

正面：

- 只有一套登录流程、一套 token、一套门禁。
- 页面和 uplink 直接用 `ctx.user`，不需要每个 handler 解析 header。
- SkillForge 的 auth 代码可以删掉 FastAPI 适配层，只留下纯校验函数。

代价：

- 依赖 `access-token` header 或 cookie 的旧客户端无法直接登录；A 形态下这是预期。
- 如果某些部署必须从反向代理注入身份，需要在 reflux 增加受控的 request context，或由代理先完成登录；不在本 ADR 里做。
- 登出、token 过期、多设备撤销都由 reflux 的 token 表负责，SkillForge 原 token 表不再参与。

## 6. 被否方案

- **保留 SkillForge auth 扩展 + FastAPI 适配器**：需要两个身份源，违背单一登录。
- **在 reflux 里重新读原始 headers**：reflux 的 `verify` 只拿 credentials/query/device；为认证单独扩协议会把浏览器的请求头暴露成框架事实，超出必要范围。
- **每个页面 handler 自己校验**：重复、易漏，门禁语义分散。
- **继续提供 `/ext/call` 的 `auth:request:me`**：A 形态没有扩展外部调用面，保留它等于保留旧前端契约。
