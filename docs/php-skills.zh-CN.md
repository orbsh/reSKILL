# PHP 技能

[English](php-skills.md) | 简体中文

本文说明 `cgi` 技能格式，以及如何通过 `skill.php` 把已有 PHP 项目中需要对外暴露的代码接给 reSKILL。

## 它是什么

PHP 技能是一个以 `skill.php` 为入口的目录。`skill.php` 是薄适配层，不是把业务逻辑再实现一遍：

```text
skills/
└── orders/
    ├── SKILL.md          # 可选：描述与 instructions
    ├── skill.json        # 可选：描述与解释器
    ├── skill.php         # 必需入口
    └── references/       # 可选参考资料
        └── schema.md
```

该格式只认 `skill.php`。`index.php`、`skill.cgi`、`index.cgi` 都不是技能入口。

## 启用

格式扩展必须在技能 provider 扫描目录之前加载：

```toml
[extensions]
enabled = ["cgi", "skills_tree"]

[extension.cgi]
entry = "skill.php"
```

`cgi` 是格式扩展，`skills_tree`（或 `skills`）是 provider。如果 `cgi` 放在 provider 后面，provider 可能在格式注册完成前就扫描结束。

当前只支持 `skill.php`；`entry` 的作用是把入口名放到配置里，而不是硬编码。

## 元数据

`SKILL.md` 是可选的，提供技能描述和 agent 加载的 instructions：

```markdown
---
description: 查询订单和客户状态
---

# Orders

按公开订单号查询订单。
```

描述会用于 `skills_tree` 的 BM25 发现和树形提示词。写具体一些：说明操作和 agent 可能搜索的领域词。

`skill.json` 也可选：

```json
{
  "description": "查询订单和客户状态",
  "interpreter": ["php-cgi"]
}
```

- `description` 优先于 `SKILL.md` 的描述；
- `interpreter` 可以是字符串或参数列表，reSKILL 会把入口文件追加到命令末尾；
- `skill.php` 的默认解释器是 `php-cgi`。

两个元数据文件都没有描述时，reSKILL 回退到 `README.md` 的第一段。

## 编写 skill.php

### 输入

reSKILL 通过 stdin 发送 JSON：

```json
{
  "skill": "orders",
  "args": ["ORDER-1001"],
  "params": {},
  "context": null
}
```

`args` 是 `run_skill_script` 接受的位置参数。直接调用技能时，`params` 会原样传入。调用方提供字典 context 时，`context` 会带上对应内容，同时也会展开为 `CONTEXT_*` 环境变量。

### 输出

先写 CGI 响应头，再空一行，最后写 body。JSON 是最简单的响应格式：

```php
<?php

declare(strict_types=1);

$payload = json_decode(stream_get_contents(STDIN), true);
$orderId = $payload['args'][0] ?? null;

require_once __DIR__ . '/../../src/orders.php';

$result = $orderId === null
    ? ['error' => 'order id required']
    : find_order($orderId);

header('Content-Type: application/json');
echo json_encode($result, JSON_UNESCAPED_UNICODE);
```

reSKILL 的解析规则：

- 第一个空行之前的行是 CGI 头，之后是 body；
- body 是 JSON 对象或数组时，解码后放进 `data`；
- body 不是 JSON 时，原样字符串放进 `data`；
- stderr 放进 `error`；
- 进程退出码放进 `code`；
- `Status:` 响应头会解析成整数 `status`。

需要显式返回失败时：

```php
http_response_code(404);
header('Content-Type: application/json');
echo json_encode(['error' => 'order not found']);
```

### 调用已有项目代码

`skill.php` 是边界。它 require 项目已有的 bootstrap 或服务文件，只暴露 agent 应该调用的操作：

```php
require_once __DIR__ . '/../../src/bootstrap.php';
```

需要确定性路径时使用 `__DIR__`。reSKILL 还会提供：

| 变量 | 含义 |
|---|---|
| `RESKILL_PROJECT_ROOT` | 执行时 reSKILL 进程的当前工作目录 |
| `RESKILL_SKILL_DIR` | 当前 `skill.php` 所在目录 |
| `RESKILL_SKILL` | 技能名 |
| `RESKILL_CONTEXT_JSON` | 存在 context 时的 JSON 编码 |
| `CONTEXT_*` | 展开后的 context 字段 |

不要把业务逻辑放进 `skill.php`；它是适配层。项目代码仍是事实源，适配层只负责把 JSON payload 翻译成对已有代码的调用。

## 从 agent 调用

树形 provider 提供常规技能工具：

| 工具 | 用途 |
|---|---|
| `discover_skills(query)` | 用 BM25 按描述查找叶技能 |
| `get_skill_instructions(skill_name)` | 加载 `SKILL.md` 正文 |
| `get_skill_reference(skill_name, reference_path)` | 读取 `references/` 下的文件 |
| `run_skill_script(skill_name, script_path, args=[...])` | 运行 `skill.php` |

`script_path` 是 `skill.php`；因为入口是唯一脚本，也可以省略。工具会把 `args` 放进 JSON payload。

扁平的 `skills` provider 也通过自己的工具走同一条执行链路。切换时启用 `skills_tree` 或 `skills`，不要同时启用两者。

## 运行时要求

reSKILL 不安装、不启动、不配置 PHP。默认命令是：

```text
php-cgi /path/to/skill.php
```

子进程会收到标准 CGI 变量，包括：

```text
GATEWAY_INTERFACE=CGI/1.1
REQUEST_METHOD=POST
CONTENT_TYPE=application/json
CONTENT_LENGTH=<payload bytes>
SCRIPT_FILENAME=<absolute skill.php path>
REDIRECT_STATUS=1
```

`php-cgi` 不在 `PATH` 时，在 `skill.json` 里设置 `interpreter`，或安装运行时。解释器缺失会返回执行错误：

```json
{"data": null, "error": "CGI interpreter not found: php-cgi (set skill.json interpreter)", "code": -1}
```

PHP 代码和 reSKILL 使用同一个操作系统用户运行。该格式不是沙箱；只暴露可信技能，并审查 `skill.php` require 的内容。

## 限制

- 没有自动 PHP autoloader；需要显式 require 或 include 项目 bootstrap。
- 每次调用启动一个进程，不保留 PHP worker。
- 技能索引和 provider catalog 在启动时构建；修改 `SKILL.md`、`skill.php` 或目录结构后需要重启。
- 目录同时有 `skill.php` 和 `SKILL.md` 时按 PHP 技能处理：`cgi` 格式优先，`SKILL.md` 作为元数据。