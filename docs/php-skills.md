# PHP skills

English | [简体中文](php-skills.zh-CN.md)

This document describes the `cgi` skill format and how to expose existing PHP project code to reSKILL through `skill.php`.

## What it is

A PHP skill is a directory whose `skill.php` file is the entrypoint. `skill.php` is a thin adapter, not a second copy of the application:

```text
skills/
└── orders/
    ├── SKILL.md          # optional: description and instructions
    ├── skill.json        # optional: description and interpreter
    ├── skill.php         # required entrypoint
    └── references/       # optional reference documents
        └── schema.md
```

The format claims only `skill.php`. `index.php`, `skill.cgi`, and `index.cgi` are not skill entrypoints.

## Enable it

The format is an extension and must load before the skill provider scans directories:

```toml
[extensions]
enabled = ["cgi", "skills_tree"]

[extension.cgi]
entry = "skill.php"
```

`cgi` is the format extension; `skills_tree` (or `skills`) is the provider. If `cgi` appears after the provider, the provider can finish scanning before the format is registered.

The only supported entry name is `skill.php`; `entry` exists so the format is configured rather than hard-coded.

## Metadata

`SKILL.md` is optional. It supplies the skill description and the instructions loaded by the agent:

```markdown
---
description: Look up orders and customer status
---

# Orders

Use this skill to look up an order by its public order id.
```

The description is used for BM25 discovery and for the tree prompt in `skills_tree`. Keep it specific: mention the operations and the domain terms the agent is likely to search for.

`skill.json` is also optional:

```json
{
  "description": "Look up orders and customer status",
  "interpreter": ["php-cgi"]
}
```

- `description` takes precedence over the `SKILL.md` description;
- `interpreter` is a string or an argument list; the entrypoint is appended by reSKILL;
- the default for `skill.php` is `php-cgi`.

If neither metadata file supplies a description, reSKILL falls back to the first paragraph of `README.md`.

## Writing skill.php

### Input

reSKILL sends a JSON payload on stdin:

```json
{
  "skill": "orders",
  "args": ["ORDER-1001"],
  "params": {},
  "context": null
}
```

`args` are the positional arguments accepted by `run_skill_script`. `params` are passed through when a skill is invoked directly. `context` is present when the caller supplies a dictionary context; the same values are also flattened into `CONTEXT_*` environment variables.

### Output

Write CGI headers, a blank line, and a body. JSON is the easiest response format:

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

reSKILL parses the response as follows:

- CGI headers before the first blank line, body after it;
- a JSON object or array body becomes `data`;
- a non-JSON body stays as a string in `data`;
- stderr becomes `error`;
- the process exit status becomes `code`;
- a `Status:` header becomes an integer `status`.

For an explicit HTTP-like failure:

```php
http_response_code(404);
header('Content-Type: application/json');
echo json_encode(['error' => 'order not found']);
```

### Calling existing project code

`skill.php` is the boundary. Require the project's existing bootstrap or service file and expose only the operations the agent should call:

```php
require_once __DIR__ . '/../../src/bootstrap.php';
```

Use `__DIR__` for deterministic paths. reSKILL also provides:

| Variable | Meaning |
|---|---|
| `RESKILL_PROJECT_ROOT` | The reSKILL process's current working directory at execution time |
| `RESKILL_SKILL_DIR` | The directory containing this `skill.php` |
| `RESKILL_SKILL` | The skill name |
| `RESKILL_CONTEXT_JSON` | JSON-encoded context, when present |
| `CONTEXT_*` | Flattened context fields, when present |

Do not put business logic in `skill.php`; it is an adapter. Keep the existing project code as the source of truth and let the adapter translate the JSON payload into calls.

## Calling it from the agent

The tree provider exposes the usual skill tools:

| Tool | Use |
|---|---|
| `discover_skills(query)` | Find leaf skills by description with BM25 |
| `get_skill_instructions(skill_name)` | Load the `SKILL.md` body |
| `get_skill_reference(skill_name, reference_path)` | Read a file under `references/` |
| `run_skill_script(skill_name, script_path, args=[...])` | Run `skill.php` |

`script_path` is `skill.php`; it may be omitted because the entrypoint is the only script. The tool passes `args` in the JSON payload.

The flat `skills` provider exposes the same execution path through its own tools. Switch providers by enabling `skills_tree` or `skills`; do not enable both.

## Runtime requirements

reSKILL does not install, start, or configure PHP. The default command is:

```text
php-cgi /path/to/skill.php
```

The subprocess receives standard CGI variables, including:

```text
GATEWAY_INTERFACE=CGI/1.1
REQUEST_METHOD=POST
CONTENT_TYPE=application/json
CONTENT_LENGTH=<payload bytes>
SCRIPT_FILENAME=<absolute skill.php path>
REDIRECT_STATUS=1
```

If `php-cgi` is not on `PATH`, set `interpreter` in `skill.json` or install the runtime. A missing interpreter is returned as an execution error:

```json
{"data": null, "error": "CGI interpreter not found: php-cgi (set skill.json interpreter)", "code": -1}
```

PHP code runs as the same operating-system user as reSKILL. This format is not a sandbox; only expose trusted skills and review what `skill.php` requires.

## Limits

- There is no automatic PHP autoloader; require or include the project's bootstrap explicitly.
- The format runs one process per invocation; it does not keep a PHP worker alive.
- The skill index and provider catalog are built at startup; changes to `SKILL.md`, `skill.php`, or the directory layout require a restart.
- A directory with both `skill.php` and `SKILL.md` is a PHP skill: the `cgi` format wins and `SKILL.md` is metadata.