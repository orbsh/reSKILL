# ADR 0016：给 LLM 传图片做成扩展，消息里给对象链接

[English](0016-image-uploads-to-llm.md) | 简体中文

- 状态：Accepted（2026-12-30）；2026-12-30 已落地
- 范围：内置 `image_upload` 扩展、输入框 `composer_prefix` / `composer_prompt` 聊天空位、输入框样式与测试

## 背景

待办项要求把给 LLM 的图片上传做成扩展：模型收到一个 S3 链接自己下载图片，而不是后端先下载再转交。改动前输入框字段盒内部没有扩展面（只有 `api.chat_composer`，节点位于输入模板里、字段框上方），扩展也没有办法把自己控件的文本加进发出的用户提示词，并且没有内置的往对象存储上传的路径。

fluxen 渲染器已经拥有文件控件和异步上传协议：`upload` 字段（`h.upload(tag=..., accept=..., multiple=...)`）画文件选择器、已选文件 chip、进度和取消；字节经页面 runtime 的 `BOOT.hooks.upload` 走 reflux 的 `reflux.upload` 接缝或直传的 `reflux.upload_sign` 接缝（reflux ADR 0011 / 0014）。两条平台事实约束了设计：`input.children` 是布局模板，不是 loom 字段作用域——其中带 tag 的字段不会被打包进外层输入框 loom，模板里的交互控件应放进自己的嵌套 loom 并自带 `sink`（fluxen 输入模板契约）；HTTP 上传请求与 WebSocket 连接是两个请求，`request.user` 只从 `X-Reflux-Token` 头解析（cookie/SSO 与 dev 模式连接到达时是匿名的）。

## 决策

1. **输入框新增两个聊天空位。** `api.chat_composer_prefix(fn)`（`fn(ctx, chat) -> nodes`）把节点放进输入框字段盒内部、可编辑洞左侧（字段盒内部前缀）；`chat.py` 在有前缀贡献时用 `rx-composer-content` 帧包住前缀节点与洞（位于 `.rx-composer-field` 内），没有贡献时保持旧的直连洞形状。`api.chat_composer_prompt(fn)`（`fn(ctx, chat, data) -> str | None`）在发送帧到达时贡献额外的用户提示文本：`_prompt_text` 把每个非空片段空一行拼在输入文本之后，`on_send` 与 `on_embedded_send` 共用；抛错的贡献记日志（`chat.contribution.failed`）并跳过。

2. **`image_upload` 是内置扩展。** 前缀贡献一个 fluxen `upload` 字段（`tag="image"`、`accept="image/*"`、`multiple=True`、children 为 `image` SVG 图标、类 `rx-composer-upload`），放在一个嵌套 change loom 里（`submit=["change"]`、`sink=ctx.slot("image_upload.attach")`、`id="image-upload-<会话摘要>"`）。嵌套 loom 自己拥有字段并在上传完成/移除时提交，因为外层输入框 loom 看不到输入模板里的字段。

3. **上传经 reflux 的服务端接缝落到 S3 兼容桶。** 扩展排他注册 `reflux.upload`（框架挂载 `/_reflux/upload`，boot 宣告它，页面安装上传适配器）。处理器校验图片 content type 和 `max_bytes`，生成对象 key（`<prefix><uuid4hex>-<安全文件名>`），用 boto3 默认凭据链写字节，返回 `{"url", "key"}`。配置了 `public_base_url` 时链接为 `public_base_url/<key>`，否则是有效期 `link_expires` 的预签名 GET 链接。凭据不进扩展配置；`boto3` 是 `s3` 可选 extra。

4. **附件状态是按会话键控的连接内存。** change loom 的 uplink 把上传记录存进（或移除时清掉）`ctx.data["image_attachments"][<会话摘要>]`。前缀贡献用存储的记录预填上传字段，重画后附件仍在；输入框自身的 `reset="clear"` 会传到嵌套 loom，发送后同时清掉字段和显示。`require_user` 默认 false，因为 HTTP 上传请求对 cookie（SSO）与 dev 模式连接看不到用户；只在表单 token 登录下开启。

5. **提示词携带 Markdown 图片链接。** `composer_prompt` 贡献弹出该会话的记录，每张图返回一行 `![name](url)`。发出并落库的用户消息文本因此包含对象链接（聊天气泡还会把它渲染成图片），模型自己下载。

6. **样式留在产品 CSS。** `rx-composer-content` 重述嵌套 textarea 的填充尺寸（原本由 `.stack` trait 给直连 `.input-inner`）；上传控件在盒内画成 28px 紧凑图标按钮加行内文件 chip（名字 + 移除）以及紧凑的进度/错误行。不需要改 fluxen。

## 拒绝的方案

- **把上传字段直接打包进输入框 loom。** fluxen 的成文契约规定字段走查停在 `input`，`input.children` 是布局不是字段作用域；为一个嵌套 loom + 自有 sink 已覆盖的场景改上游语义不划算。
- **浏览器经 `reflux.upload_sign` 直传 + 签名扩展。** 需要桶 CORS 和另一份签名配置；经 `reflux.upload` 后端收字节只有一个扩展、一份配置，并复用现有页面适配器。要直传的部署可以改启用 reflux 的 `s3_upload`，二者不并存。
- **由服务端把链接插入输入框 textarea。** 带 tag 的字段不跟随槽，服务端也写不了客户端字段状态；提示词贡献是唯一拥有「提交字段给消息贡献什么」的接缝。
- **`require_user` 默认 true。** 上传 HTTP 请求只能解析 `X-Reflux-Token`；cookie/SSO 与 dev 模式部署的上传会永远 401。
- **按消息或按会话持久化附件。** 附件只活到消息发出；按会话键控的连接内存足够，发出后对象记录已经在消息文本里。

## 后果与缓解

- 只有存在 `composer_prefix` 贡献时输入框布局才改变；现有页面/测试保持直连洞形状。部署在 `[extensions] enabled` 启用 `image_upload`，配置 `[extension.image_upload]`（必填 `bucket`；另有 `prefix`、`region`、`endpoint_url`、`path_style`、`public_base_url`、`link_expires`、`max_bytes`、`require_user`），并安装 `s3` extra。
- 测试：`tests/test_image_upload.py`（16 例：上传接缝、拒绝、预签名回退、默认匿名、前缀节点形状与预填、提示词拼接/清空/多图/会话键控、输入框钩子放置与旧形状、完整 `on_send` 提示词装配）；`tools/gate_image_upload.py` Chromium 10/10（按钮在字段盒内 textarea 左侧、选文件字节到 S3 假客户端、chip 在盒内、发出消息渲染图片链接、发送清空 chip、移除图片不带链接、落库用户文本带 Markdown 链接、console 干净）。
- 文档：DESIGN、README、llms、PLAN 双语同步；未改 fluxen 或 reflux。
