# 0003 — UI 输出去旧 block，直接使用 reflux 节点

[English](0003-native-view-nodes.md) | 简体中文

Status: **Accepted**（2026-12-07），实现待 P3。

## 1. 背景

SkillForge 的聊天历史里，assistant 文本和结构化块是分开的：

- `content` 存纯文本；
- `session_message_blocks` 存 form / chart / table / image 四类 payload；
- 技能子进程通过 `/admin/push` 实时推这些 block；
- 前端按 `blocks` 约定自行渲染。

这套结构是 FastAPI + 第三方前端方案留下来的。reSKILL 的页面本身就是 reflux 节点，再维护一套 block 语义会让同一份 UI 有两个格式、两次翻译。

## 2. 决定

- 新消息的 UI 只存 reflux 节点（accrete JSON）。
- 文本和 markdown 用 `h.text(source=..., format="md")`，不再走 text block。
- 表格、图表、图片、表单分别用 `tiles`/`frame`、`canvas`、`image`、island + `loom` 表达。
- 技能输出直接返回节点或节点列表，不再产生 `{event_type: "form", payload: ...}`。
- 旧 block 只做一次性迁移，不双写、不维护双格式。
- 旧 `normalize_block` / `chat_blocks` 从新链路移除，只作为迁移器参考。

## 3. 数据

新增（或扩展现有表）：

```sql
message_views (
    id          bigserial primary key,
    user_id     text not null,
    session_id  text not null,
    turn_id     text,
    message_id  bigint,
    format      text not null default 'accrete/1',
    node        jsonb not null,
    created_at  timestamptz not null default now(),
    deleted_at  timestamptz
)
```

- `format` 是节点格式版本；渲染器/服务端升级时能判断。
- `message_id` 在 assistant 消息落库时认领；与现有 block 的 `turn_id` 隔离语义一致。
- 旧 `session_message_blocks` 保留只读，迁移完成后不再写入。

## 4. 迁移

顺序：

1. 建 `message_views`。
2. 对 `session_message_blocks` 逐行转换：
   - form → island 节点 + 表单字段节点
   - table → `tiles`/`frame` 组合
   - chart → `canvas` + 图表 spec
   - image → `image`
3. 记录转换失败的 id 与原因；历史页对这些行按旧结构只读降级。
4. dry-run 输出：总数、成功、失败、失败类型。
5. 确认后切换历史读取到 `message_views`；旧表停止写入。

转换器是单向的，不承诺把节点反解回旧 block。

## 5. 技能输出契约

同步：

```python
def run(...):
    return {"views": [h.frame(...), h.text("完成", format="md")]}
```

- agent 工具结果里的 `views` 直接进入聊天 island。
- 纯文本结果继续走 assistant 文本事件，不必包节点。

异步（仅长任务/进度）：

- reSKILL 提供内部 ingress，按 user/session/turn 写节点。
- 这是进程边界，不是对外 API；shape 不承诺稳定。
- 没有实时需求的技能一律同步返回。

## 6. 后果

正面：

- 历史与实时用同一套节点，页面渲染路径唯一。
- markdown、表格、图表、表单都在 reflux 词表内，前端没有第二套 block 解释器。
- 迁移后可以删除旧 formatter 与 push manager。

代价：

- 所有产生结构化输出的技能都要改契约。
- 旧历史需要迁移；转换失败的历史只能降级。
- 节点 JSON 比旧的窄 block 大，需保留 256KB 级别的大小限制与截断标记。
- 富文本/复杂表格受 accrete 词表限制；缺口应反馈到 reflux/fluxen，而不是在 reSKILL 里造第二个渲染器。

## 7. 被否方案

- **保留旧 block，前端做适配层**：等于保留第二套 UI 语义，违背 A 形态。
- **文本与节点双写**：两套格式会漂移，历史读取要选边，复杂度长期存在。
- **让技能直接返回 HTML**：把渲染责任推回技能，破坏 reflux 的封闭词表。
- **把旧 block 表改名继续用**：字段语义（form/chart/table）与节点不一致，迁移期会更难。
