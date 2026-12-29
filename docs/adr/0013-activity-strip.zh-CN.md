# ADR 0013：导航中央是一个基于 tiles feed 的活动状态条

[English](0013-activity-strip.md) | 简体中文

- 状态：Accepted（2026-12-28）；feed、layout 状态条和 jobs 发布者已于 2026-12-28 落地；executor 发布者等 ADR 0012
- 范围：layout header 中央 `status` 区、activity feed API、`jobs` / `executor` 状态项及专用页面、hover 详情面板和 id 色生成

## 背景

layout header 已有三个区：左 `nav`、中 `status`、右 `profile`。中间是弹性 `1fr` 区域，目前基本空着。后台 job 和 executor 操作需要一个常驻、紧凑的指示，让用户看到正在运行什么，同时不占页面、不把导航链接挤开。

扩展必须能贡献活动信息，而 layout 不需要知道它们的领域。layout 仍必须控制视觉预算：状态指示不能是一段占满 header 的文字。状态条需要每项稳定的颜色、活动时的呼吸效果，以及动态更新的 hover/focus 详情面板。相同详情还要能在专用页面看到（`/jobs` 是看板，`/executor` 是机器连接页），所以状态条只是视图，不是第二份存储。

hover 时才懒加载详情已被否决：hover 是瞬时状态，首 hover 请求有延迟，移出再移入会丢状态，重连或恢复 DOM 也没有可靠的“当前打开项”记录。状态 feed 必须携带足够的摘要来立即渲染；大载荷属于专用页面，或放在带 revision 的懒取路径后面。

## 决策

1. **layout 拥有状态 feed 和中央状态条。** 新增一个按 app 分表的贡献接口（`reskill/ext/activity.py`，与 `chat_ui.py` 同形状）保存扩展发布的 `ActivityItem`。它只在内存中保存当前状态；job 和 executor 的 store 仍是持久事实来源。layout 按当前连接用户过滤 feed 并渲染中央区域；扩展绝不直接写 layout 的槽。

2. **feed API 按稳定 key 发布和移除。** 扩展调用 `api.activity.set(item)` 和 `api.activity.remove(key)`。`ActivityItem` 携带 `key`、`kind`、`owner_id`、可选的小 `glyph` 或 fluxen `preset` 图标、`active`（语义状态）、`detail` 构建器（节点或回调）、可选 `href` 和排序提示。`owner_id` 按连接过滤，用户看不到别人的 job 或 executor 状态；`owner_id=None` 保留给部署级全局项。更新同一个 key 替换该项，不追加新项。

3. **状态条用 `tiles` 渲染成固定尺寸的行列表。** 状态条使用 `tiles`、列表 `source` 槽和 `items` 行模板（`dir="row"`），所以项有 key，并支持 append/remove/patch。每行是固定的小单元格（约 24px），只放小 glyph/圆点，不放长文字。状态条占用中间区域剩余宽度、左右留出内边距，内部从左向右排列，追加一行不会移动已有行（奇数变偶数时不跳动）。layout CSS 限制状态条宽度和可见项数（过多时用汇总项）。`tiles` 的 `overflow` 轴不是内容裁剪；裁剪或截断规则放在产品 CSS 或行模板上。

4. **hover 面板放在被裁剪的状态条容器之外。** 如果详情面板嵌在 `overflow: hidden` 的 `tiles` 根节点里，它会被裁掉。layout 在状态条外用一个 layout 级 overlay 渲染 hover/focus 详情，显示当前 item 的 `detail`；feed 变化时原地更新，隐藏时保持挂载，移出鼠标不会重置动态内容。第一版用 layout 自己的 hover/focus overlay，不给 fluxen 锚定 frame 增加 hover 触发（现有 `open` 是 click/toggle/slot）。以后如果 hover popup 成为通用需求，再上提到 fluxen。

5. **颜色由 item key 确定性生成。** 共享的 `id_color(key)` 用与 FoF 分类色板相同的固定种子 64 位 FNV-1a 和 OKLCH 约定（Morandi 量级：约 `L=0.68`、`C=0.06`；色相由 hash 推出）。它返回 CSS 颜色 token；同一个 key 在状态条、hover 面板和看板/页面详情里颜色一致。颜色不依赖同屏其它项。

6. **指示只用图标自身的效果。** 状态条不额外加动画。`active=true` 是语义状态：预设 glyph 在活跃时保留自身动效、空闲时暂停；文本 glyph 保持静止。身份色不变。

7. **摘要是推送的，详情不在 hover 时拉取。** `ActivityItem.detail` 由 layout 已知的当前 feed 快照构建，所以 hover 立即显示、没有往返请求。大而贵的详情（完整 job prompt/log/result、executor 输出）不放进每次 feed 更新：面板显示当前摘要，完整内容在 `/jobs` 或 `/executor`，或只在带 revision 的 key 后面懒取并缓存。重连/回滚时重新读取当前 feed 快照和持久 store，不补放也不修复缺失的历史活动帧。

8. **jobs 和 executor 是各自独立的发布者，并有专用页面。** `jobs` 为每个非终态 job 发布一项（`job:<id>`），终态时移除；`executor` 为每个已连接 executor 发布一项（`executor:<device_id>`），执行命令时呼吸。二者都通过 `api.page` 注册专用页面：`/jobs` 是看板，`/executor` 列出连接和运行记录。hover 面板和页面/看板复用同一个详情构建器，信息保持一致。状态条不存历史；页面读取各自扩展的 store。

## 理由

用小活动记录组成的 feed 让任意扩展报告后台状态，而不必让 layout 认识它们的领域。`tiles` 正好匹配状态条的动态 keyed 结构，天然提供行模板和列表槽。固定单元格尺寸加 layout 拥有的外层详情面板满足宽度预算，同时保持动态详情可见。基于 hash 的颜色在不同视图里提供稳定身份，不需要按页分配色板。摘要在 feed 中、完整数据在 store 中，避免 hover 时请求、跨客户端跟踪打开状态以及重连丢状态。

## 拒绝的方案

- **让扩展直接向中央区域写任意节点**：宽度、hover 和更新行为会重复且不一致；一个宽节点就会推开导航链接。feed 统一指示器形状，把详情留在 layout 面板。
- **用任意 frame 子节点或手写 group 渲染活动**：动态列表需要行 key 和 append/remove/patch；`tiles` 正是渲染器为这种形状提供的列表容器。
- **把详情面板放进会被裁剪的 `tiles` 容器**：`overflow` 裁剪会切掉弹层；面板必须是独立层。
- **整个 hover 详情都懒加载**：hover 延迟、移出再入丢状态，重连也没有可靠补法；摘要先到、可选按 revision 取完整详情才是边界。
- **持久化 activity feed**：它只是当前状态投影；持久化会复制 job/executor 历史并增加过期清理。store 继续是专用页的事实来源。
- **随机颜色或按项顺序分配全局色相**：其它 job 出现时颜色会变化；稳定 hash 让同一项在面板和页面保持身份。
- **全宽状态文字跑马灯**：违反中央区域的紧凑预算，还会和导航竞争；长内容属于面板或页面。

## 后果与缓解

- 启动或重连时 layout 读取当前 feed 快照；扩展在启动时从 store/连接重建当前活动项。已结束的历史在 `/jobs` 和 `/executor` 查看，不在状态条里。
- 如果某项的 `detail` 构建器读取大块数据，扩展应让它保持廉价；昂贵详情放到页面或带 revision 的懒取路径。
- hover overlay 由 layout 拥有，可以在不改发布方的情况下调整；只有详情变成异步时才需要改 `ActivityItem.detail` 契约。
- 隐藏面板保持挂载，更新能落进去；重连的客户端拿到新快照和空的 hover 状态，这是可接受的，因为 hover 本来不是持久 UI 状态。
- feed 按 app 分表并按 owner 过滤；owner 缺失或变化时，下一次更新必须移除或隐藏该项，不能泄漏给另一个用户。
