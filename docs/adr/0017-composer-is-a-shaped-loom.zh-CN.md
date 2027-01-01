# ADR 0017：聊天输入框迁移为有形的 loom

[English](0017-composer-is-a-shaped-loom.md) | 简体中文

- 状态：Accepted（2027-01-01）；2027-01-01 已落地
- 范围：`reskill/chat.py::_composer_form`、`reskill.css` 输入框规则、输入框贡献节点位置、`tests/test_chat.py`、`tests/test_upload.py`、浏览器 gate、文档
- 取代 ADR 0016 §1/§2/§7 中输入框布局的条款，并替换 `chat_composer_prefix` 契约里的输入模板洞位置

## 背景

聊天输入框原先是一个外层 `loom#send` 包着一个 `input#composer`，其 `children` 布局模板承载了其余全部内容：候选 picker 贡献、画可见盒并带状态 `head` 的 `.stack.rx-composer-field` frame、`composer_prefix` 贡献（上传按钮）、可编辑洞和发送按钮。产品 CSS 把输入框外层 `.input-box` 的边框隐藏掉，改画 `.rx-composer-field`。

fluxen ADR 0115 把 `loom` 做成有形的容器（`box`、统一内边距、stack 布局），并提出 `input` 不应自己单独拥有 border/stack（「form of a loom」）。有形的 loom 落地时没有迁移输入框；唯一的残留是 fluxen ADR 0119 把 `stack` trait 扩展到有形的 loom 盒。输入框还有三个普通表单布局没有的约束：

1. `api.chat_composer` 贡献（内置 `suggest` picker）必须留在输入框 `children` 模板里，fluxen ADR 0107 的候选列表关联才能继续工作（Tab/Enter/点击填入 textarea，焦点留在字段里）。
2. `api.chat_composer_prefix` 贡献（嵌套 change loom 里的内置 `upload` 字段）位于可见盒内、可编辑文本左侧。
3. 状态标记（`#composer-status`）通过 frame 的 `head_pos: {h: left, v: top}` 跨在可见盒左上边；有形的 loom 没有 `head` 属性。

## 决策

1. **发送 loom 就是可见盒。** `chat._composer_form` 现在生成：

   ```
   frame#composer-row
     frame.rx-composer-shell  (head=#composer-status, head_pos top-left)
       loom#send  box=True, classes=["rx-composer-field"]
         frame.stack.rx-composer-layout
           frame.rx-composer-content
             *composer_prefix 贡献
             input tag="text", id="composer", multiline=True,
             children=[*composer 贡献]（有贡献时）
           frame.stack-actions
             button("发送")
   ```

   loom 照旧带 `submit: ["enter", "button"]`、`reset: "clear"`、`dest.value` 指向发送槽位。产品 CSS 用 `#composer-row .loom.rx-composer-field` 画毛玻璃表面、边框、圆角、内边距和阴影，覆盖 fluxen 通用 `.loom.boxed` 的边距/内边距。

2. **loom 的直接 `.stack` frame 拥有响应式布局。** fluxen ADR 0119 让有形的 loom 成为 stack 容器（`:where(.input-box, .loom):has(> .stack)`），因此 ADR 0101 的原契约原样适用：`.stack` 在宽宽度下把内容与 `.stack-actions` 排成一行，在 24rem 容器查询下方堆叠，并在 `textarea[data-multiline="true"]` 时堆叠。输入框重新成为内容行里的普通直接字段；不再由输入模板承载盒布局或发送按钮。

3. **输入框贡献沿用原有空位，输入模板只保留候选 picker。** `api.chat_composer(fn)` 节点仍在 `input.children` 内渲染；这是模板仅剩的角色，也是 fluxen ADR 0107 自动补全还能工作的原因。存在贡献时输入框用透明的 `.input-box` 包住 picker 与 textarea；picker 用 `position: absolute` 悬在 loom 盒上方（16px 间距避开状态标记）。没有贡献时输入框是内容行里裸 textarea。`api.chat_composer_prefix(fn)` 节点从输入模板移到 `.rx-composer-content` 里、输入字段左侧；函数签名和嵌套 upload loom（自有 `submit: ["change"]`/uplink）不变。`api.chat_composer_prompt(fn)` 不变。

4. **状态标记由透明外壳 frame 承载。** 有形的 loom 没有 `head`，所以用 `frame.rx-composer-shell` 只包住 loom，带 `head=frame(id="composer-status", ...)` 和 `head_pos: {h: left, v: top}`。外壳没有内边距和间距，顶边等于 loom 顶边；标记仍跨在字段盒边缘，绝对定位的候选行避开它。不需要改 fluxen wire 或 head。

5. **CSS 归属移到 loom。** `#composer-row .loom.rx-composer-field` 画盒；`.rx-composer-content` 及其内部 `.input-box` 是透明横排 flex 行；`.rx-suggest-picker` 绝对定位在盒上方；`.rx-composer-shell` 指针透明，字段盒保持 `pointer-events: auto`；原有 `#messages` 底部内边距和悬浮布局几何不变。`.rx-composer-layout`、`.rx-composer-content` 和内部 `.input-box` 设为 `position: static`，让 picker 的包含块是 loom。stack 切到列方向（低于 24rem 或 `data-multiline="true"`）时，内容行也切为列，前缀/上传贡献移到输入字段上方（`order: -1`）。composer 的 textarea（包括没有 `input.children` 的裸 textarea）带同样的重置（无边框/内边距、`field-sizing: content`、继承 `--line-height`），多行检测才能工作且可见盒仍是 loom。fluxen 把未入层的 `component.css` 拖尾收回 `@layer components` 后，圆角跟随 `--input-round`（fluxen ADR 0119）。

## 为什么不

- **保留输入模板壳，只给 loom 改样式。** 可见盒仍是 frame/输入模板，ADR 0115 的「input 不自己拥有 border/stack」就没落地，输入框仍是 shaped loom 模型的反例。
- **把候选 picker 移出 `input.children`。** 会丢失 ADR 0107 的候选列表关联（Tab/Enter/点击填 textarea、焦点保持）；为一个页面恢复它需要 fluxen 新关联/协议能力。
- **为状态标记给 `LoomAttr` 加 `head`/`head_pos`。** 为一个标记改 wire/schema/协议；现有 frame 外壳用同样几何、零协议变化。
- **不做内容 frame，把前缀节点直接当 loom 兄弟。** stack trait 把直接内容子项与 `.stack-actions` 分组；内容行才能让上传按钮在宽宽度下留在 textarea 左侧、窄宽度下堆到操作组上方。

## 结果

- 输入框视觉几何保持：可见盒仍是 `.rx-composer-field`，状态标记在其顶边，候选行在其上方，上传在盒内 textarea 左侧，发送按钮留在 `.stack-actions`。
- `composer_prefix` 契约描述从「输入模板洞里」改为「shaped loom 内容行里、输入字段左侧」；API 不变。ADR 0016 的输入框布局条款已更新并指到这里。
- fluxen 无 wire 变更；ADR 0119 只把现有 stack trait 扩展到 `.loom` 盒。
- 测试：`tests/test_chat.py` 断言外壳 head、loom 的 `box` 和 stack 布局；`tests/test_upload.py` 断言前缀节点在 `.rx-composer-content`、无前缀时仍有内容行；gate `gate_extensions.py`（建议、几何、状态标记、悬浮输入框）、`gate_upload.py`（盒内上传、发送清空）及其它聊天 gate 保持全绿。
