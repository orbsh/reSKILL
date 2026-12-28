# ADR 0014：输入建议是临时状态，不做持久化

[English](0014-ephemeral-suggestions.md) | 简体中文

- 状态：Accepted（2026-12-28）；实现待办见 `docs/PLAN.md`
- 范围：内置 `suggest` 扩展、它的 SQLite store、配置和测试

## 背景

内置 `suggest` 扩展目前维护一个 SQLite 数据库 `.reskill/suggest.sqlite3`。它的 `SuggestStore` 为每条助手消息写一行（`message_key`、`session_id`、`message_id`、`texts`、`updated_at`）；每次已存助手消息后的 `turn_done` 保存生成的候选回复，页面重画或连接恢复时 `_sync_picker` 调用 `latest_for_session`，让候选重新出现。

用户选中的建议是另一回事：接受候选后文本作为普通用户消息发送并持久化在 channel 会话中。未选中的候选在 turn 之后没有会话含义。持久化全部候选增加数据库文件、生命周期/清理工作，以及用户没有要求的状态；这个 store 的唯一用途是恢复瞬时 picker。如果产品要求刷新或重连后候选消失，那么 store 不仅不需要，还和预期行为相悖。

## 决策

1. **去掉 `suggest` 的持久化。** 删除 `SuggestStore`、`.reskill/suggest.sqlite3` 配置以及扩展里的所有保存/读取调用。已有的 `suggestions` 数据库文件忽略即可，也可以删除；不提供迁移。

2. **候选只放在连接/会话内存里。** 把生成的列表放在连接状态（例如 `Chat` 对象或连接级 session map）。`turn_done` 仍然向模型请求 0-3 条候选并更新现有 picker 槽；同一连接重画可以显示最新候选，刷新或重连则从空开始。picker 仍是 reflux ADR 0107 的 composer 候选输入模板。

3. **会话持久化仍归 channel 管。** 接受候选走普通用户消息写入 channel store；不需要把建议挂到消息上。`rank` 反馈存储不受影响——它存的是不属于普通消息正文的标注，继续保留现有 store。

4. **测试和文档跟随临时契约。** 更新 `tests/test_suggest.py`、`docs/DESIGN*`、`README*`、`llms*` 和配置示例，描述内存 picker 而不是 SQLite store。从扩展配置中移除 `path`，不增加替代的数据库配置。

## 理由

未选中的建议是瞬时 UI 辅助，不是会话历史；选中的文本已经作为用户消息进入 channel。把候选放在内存里去掉数据库、过期候选行和清理义务，同时保留实时 turn-done 生成和 picker 交互。后续 turn 重新生成就是自然恢复路径；刷新后恢复旧候选不是必需产品功能。

## 拒绝的方案

- **保留 SQLite 用于刷新恢复**：为瞬时提示增加持久状态，而用户并不期待新建连接后出现旧候选；选中的内容已经在 channel 中。
- **把建议存进每条消息行**：会在会话数据里复制 picker 状态，让纯 UI 提示进入消息契约。消息记录用户发了什么，不记录被丢弃的选项。
- **只存选中的建议**：它已经是用户消息，第二份存储只是复制 channel 历史。
- **保留数据库但不再使用**：未使用的 `.reskill/suggest.sqlite3` 路径和配置会误导运维和测试；要干净地移除。

## 后果与缓解

- 刷新、重连或切走再切回后，候选 picker 为空，直到下一次助手回复生成新列表；这是有意行为。
- 生成仍然是 turn-done 后台回调且可选；失败不能打断回复，和以前一样。选择会话时仍需按连接重置/刷新 picker 槽，避免显示来自其它会话的陈旧内存候选。
- 旧 SQLite 文件留在磁盘上无害；不再有读取方。希望状态目录干净的部署可以删除它。
- 以前刷新后期待候选的浏览器/单元测试要改为断言新行为；现场 picker（Tab/Enter/click）覆盖保持不变。
