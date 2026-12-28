# ADR 0012：executor 是独立的用户机器执行能力

[English](0012-executor-extension.md) | 简体中文

- 状态：Accepted（2026-12-28），只作为边界决策；第一版不对接任何 executor 实现
- 范围：未来的 `executor` 扩展/工具、用户到机器的连接语义、信任边界，以及现有 executor 的复用评估

## 背景

reSKILL 是传统 agent 应用：一条服务器端 LLM 循环在 reflux 连接上驱动工具和 skill。它的 skill 在服务器进程内或服务器子进程中执行。它目前不能运行用户自己电脑上的 Nu 或 Python 代码来读取文件、管理系统，这是相对桌面版 agent 的能力差距。

现有 executor（effector host/node 风格、执行 `code + args` 并返回 JSON 的 Nu/Python 执行器）不是 skill 执行器，而是机器上的通用代码执行设施。把它当 skill 执行后端会混淆两个无关关注点：技能存储/可见性（属于 `skill_author` 和技能 provider）与机器访问（独立能力）。reSKILL 不是 gravity/k10r，不能为了接一个 executor 就引入那套 venue/mount/job 架构。

现有 executor 的信任模型也是明确的：host class 节点以机器用户的完整权限运行；per-call jail 已退场，节点不检查也不拦截单条命令。container class 节点只由所在容器提供边界。用户把 executor 连接到服务器这个动作本身就是信任决定。

## 决策

1. **executor 是独立扩展和工具。** 未来的 `executor` 扩展拥有用户机器的连接和 `run_code` 工具（语言 `nu` 或 `python`），像其他 agent 能力一样通过 `llm.tools` 注册。它和 `skill_author`、个人技能存储、技能 provider 和 skill RBAC 都无关；有写 skill 的权限绝不等于有 executor 权限。

2. **工具面是传统同步工具调用。** 当前 LLM 循环调用 `run_code(language, code, args?, cwd?, timeout_s?)`，handler 把请求路由到当前 turn 所属用户绑定的 executor 连接，并把 `{ok, stdout, stderr, exit_code, error?}` 作为工具结果返回。它不引入第二个 agent 循环、venue 或 job 图。交互式 PTY 和流式输出不在第一版；长任务以后可以用独立的 `jobs` 插件。

3. **连接同时是身份和信任。** 用户在自己电脑上启动 executor agent，以出站连接接入 reSKILL 服务器并绑定到该用户（可选设备）。服务器只把该用户 turn 的 `run_code` 路由到该用户已连接的 executor；一个用户的 turn 永远到不了另一个用户的机器。一个用户连接多个 executor 时的设备选择暂缓；第一版假定每个用户一个活跃 executor。

4. **executor 不拦截命令。** host class executor 执行任意 Nu/Python 就是以该机器用户的完整权限执行任意代码（文件、进程、网络）。executor 和 reSKILL 工具层都不加命令 allowlist、逐命令沙箱或内容过滤。用户连接本身就是信任授予；部署启用和按用户绑定是唯一的准入控制。

5. **隔离属于 executor 外层。** 需要隔离时，把 executor 运行在容器、Docker、VM 或其他外部沙箱里（现有 container class 就是边界）；里面的 executor 仍然无内部拦截地执行。不能把 host class executor 描述成沙箱。

6. **复用现有 executor 是适配，不是直接依赖。** runner 形状（入参是 `args.code` 加命名 `args` JSON，输出一个 JSON 文档；Nu 一次性进程）在代码执行体层面可与 `run_code` 兼容，可以通过适配层复用。适配层仍要提供 reSKILL 侧连接管理、用户绑定、路由、超时/取消、结果归一化（stdout/stderr/exit code）、工作目录和环境处理，以及文件/内容传输。如果现有 executor 自带控制面或 job 协议，适配层放在扩展边界；reSKILL 不实现 gravity/k10r。直接对接暂缓。

7. **skill 留在服务器端。** skill 执行不变；生成技能可以在说明中告诉模型使用 `run_code` 工具，但技能本身不发给 executor，executor 也不是 `SkillExecutor`。ADR 0011 的存储和生成工作独立于本决策推进。

## 理由

把机器执行和 skill 执行分开让两个模型都简单：skill 是服务器端能力，有自己的存储和权限规则；executor 是用户授予的机器工具，只有一个连接边界。传统工具调用已经适合同步命令结果，不需要搬入控制面架构。信任边界符合真实部署：用户决定运行并连接 executor，也决定用 host 还是容器作为外部隔离。

## 拒绝的方案

- **把 executor 做成 skill 执行器或与 `skill_author` 耦合**：两个关注点无关；会把技能权限变成机器权限，把技能存储变成代码传输。
- **在 executor 或 reSKILL 内加逐命令拦截/审批**：executor 在 host 上故意不设限制；在它或工具里放 allowlist 是不产生真正隔离的临时规则。需要隔离就用容器/VM 边界。
- **为了调用用户机器而把 gravity/k10r 的 venue/mount/job 语义引入 reSKILL**：reSKILL 是传统单 agent 循环；为这个能力搬入控制面数据面是多余架构。
- **让第一版交付依赖 executor 接入**：技能创作/存储本身就有用且独立；executor 放到后续阶段，连同连接/适配需求一起做。
- **把连接的 executor 当成对所有用户安全**：路由必须绑定所属用户；共享服务器绝不能让一个用户的 turn 到达另一个用户的机器。

## 后果与缓解

- executor 扩展落地前，reSKILL 没有用户机器执行能力；现有 skill 和聊天不受影响。
- 一旦连接 host executor，能调用 `run_code` 的 prompt/工具就拥有用户完整权限；部署需要隔离时，必须在连接前把 executor 跑在容器/VM 里。
- 适配层必须把现有 runner 的纯 JSON 结果和错误作为值的约定归一化成工具的稳定结果形状；空 stdout、非 JSON 输出和非零退出都变成明确的工具错误。
- 第一版没有 PTY、stdin 交互、流式 stdout 或二进制文件传输；文件读写由提交的 Nu/Python 代码完成，更丰富的传输是后续协议扩展。
- 工具调用和 executor 连接应带 owner/device 身份记录，方便用户审计本机执行了什么。
