# 0003 — UI 输出去旧 block，直接使用 reflux 节点

[English](0003-native-view-nodes.md) | 简体中文

Status: **Accepted**（2026-12-07），2026-12-15 已实现。

## 1. 背景

SkillForge 的聊天历史里，assistant 文本和结构化块是分开的：

- `content` 存纯文本；
- `session_message_blocks` 存 form / chart / table / image 四类 payload；
- 技能子进程通过 `/admin/push` 实时推这些 block；
- 前端按 `blocks` 约定自行渲染。

这套结构是 FastAPI + 第三方前端方案留下来的。reSKILL 的页面本身就是 reflux 节点，再维护一套 block 语义会让同一份 UI 有两个格式、两次翻译。

## 2. 决定

- 新消息的 UI 只存 reflux 节点（accrete JSON）。
- 文本和 markdown 用 `h.text(slot={"value": ...}, format="md")`，不再走 text block。
- 表格、图表、图片、表单分别用 `tiles`/`frame`、`canvas`、`image`、island + `loom` 表达。
- 技能返回给 LLM 的数据；UI 由进程内 Python 技能通过 `ctx.send_ui(...)` / `ctx.wait_ui(...)` 发送，不作为返回值里的 `views` 变体。
- 旧 block 只做一次性迁移，不双写、不维护双格式。
- 旧 `normalize_block` / `chat_blocks` 从新链路移除，只作为迁移器参考。

## 3. 数据

消息存储就是 channel store；消息带一个 `views` JSON 信封，里面是数据行（工具调用状态，或卡片数据 `{"kind": "table" | "chart" | "image" | "form", ...}`）。历史从这份数据重建 reflux 节点，不持久化节点。旧 `session_message_blocks` 列保持只读，迁移后不再写入。

## 4. 迁移

`reskill-migrate`（`reskill/migrate.py`）是单向转换器：

1. 从旧 PostgreSQL 读 `agent_sessions`、`session_messages` 与 `session_message_blocks`。
2. 每类旧 block 转成目标 channel store `views` 信封里的卡片数据：
   - form → 只读 form 卡片
   - table → table 卡片
   - chart → G2 图表 spec（转换 ECharts `series`/`xAxis`，或原样透传 G2）
   - image → image 卡片
3. 失败 block 记录消息、序号、kind 与原因，消息文本保持完整。
4. `--dry-run` 输出总数、转换/失败计数与失败类型，不写入。
5. 按旧 session id 重建 channel、复制消息，并检查 role/content 不变性与源库记忆表行数不变。

转换器是单向的，不承诺把卡片反解回旧 block。

## 5. 技能输出契约

同步：

```python
def run(self, ctx):
    ctx.send_ui(self.result_card, key="result", props={"data": result})
    return {"status": "done"}
```

- 返回值只给 LLM，绝不携带节点或 `views` 变体。
- `ctx.send_ui(...)` 通过聊天 delivery 写入当前对话；`ctx.wait_ui(...)` 是阻塞表单。
- 子进程技能没有 runtime；它可以返回声明式 `view` 表单描述，由 `reskill/view_adapter.py` 校验、渲染成服务端拥有的表单 island，并通过 `skill.execute` 重新提交；任意 sink/URL 都会拒绝。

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
