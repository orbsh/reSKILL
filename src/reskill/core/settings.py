"""pydantic-settings 多格式配置文件 source（KDL / TOML / YAML）。

独立子模块，可被其他项目直接导入复用（与 logging 同级）：

    from reskill.core.settings import FileSettingsSource, resolve_config_path

优先级固定：**环境变量 > CLI 参数（init）> 配置文件**。在
`settings_customise_sources` 中按该顺序返回 source 元组即可。

配置文件按扩展名自动判断格式：

- `.kdl`  →  ckdl 解析（节点名 = 字段键，props/args/children → 值）
- `.toml` →  tomllib（标准库）
- `.yaml` / `.yml` →  pyyaml

与 TOML 语义一致：**配置文件根必须是显式的节结构（dict 映射），
不允许裸标量、裸 list、或裸 dict 直接作为根**。根节点的名字即顶层字段键。

文件名解析：可直接传扩展名（`config.kdl`），也可传不含扩展名的名字
（`config`），此时按顺序尝试 `.kdl` → `.toml` → `.yaml` → `.yml`。
探测以 KDL 为首选——KDL 格式更美观清晰（节点名即字段键、子节点表达结构），
是这套配置体系的主推格式；TOML/YAML 仅作兼容回退。

KDL → 嵌套 dict 的转换约定：

- **节点名 = 顶层字段键**；每个节点按 `_kdl_node_value` 转成其「值」。
- **单 arg 子节点自动并入父 kv**：无 props/children 的子节点，其单参数
  直接作为 `{子节点名: 标量}` 并入父 dict——`path "skills"` → `{"path": "skills"}`；
  props 与子节点统一归入同一 dict（混合也成立：`server host="0.0.0.0" { port 8080 }` → `{"host": ..., "port": 8080}`）。
- **列表 = 重复同名节点**：`extractors type="header"` 连续出现多次 → `[dict, ...]`，
  与 TOML 的 `[[key]]` 数组表语义一致（鉴别联合 `type` 判别在此自然成立）。
- **列表的三种表达**：
  - 单值节点：`path "a"` → `{"path": "a"}`（标量）
  - 多值放 args：`path "a" "b" "c"` → `{"path": ["a","b","c"]}`（扁平列表，推荐）
  - 重复同名节点：`path "a"` 与 `path "b"` 换行/`;` 分隔 → `{"path": ["a","b"]}`；
    若重复节点本身带多 arg（`path "a" "b"` + `path "c" "d"`）→ `{"path": [["a","b"],["c","d"]]}`（嵌套列表）
- **同行吸收陷阱**：`path "a" path "b"` 写在同一行不产生两个子节点，
  `path` 会被前一个节点吸收为第二个 arg（→ `["a","path","b"]`）。
  重复节点务必用换行或 `;` 分隔。多值放 args 与重复节点不要混用（会得到嵌套列表）。
- 含 `{` `}` 等特殊字符的值用**位置参数**而非 props（避免被误判为子节点块起始）。
"""
from __future__ import annotations

from pathlib import Path
from types import UnionType
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

import yaml
from pydantic import BaseModel

try:
    import ckdl
except ImportError:  # 未安装时 KDL 分支在解析期才报错
    ckdl = None  # type: ignore[assignment]

from pydantic_settings import BaseSettings
from pydantic_settings.sources import InitSettingsSource

T = TypeVar("T", bound=BaseSettings)

# 按存在性匹配的扩展名探测顺序：KDL 主推（更美观清晰），TOML/YAML 兼容回退
_EXT_PRIORITY = (".kdl", ".toml", ".yaml", ".yml")


def resolve_config_path(name_or_path: str | Path) -> Path | None:
    """解析配置文件路径。

    - 已带扩展名（`.kdl`/`.toml`/`.yaml`/`.yml`）→ 原样返回（不存在则 None）。
    - 未带扩展名 → 按 `_EXT_PRIORITY` 顺序尝试补全，返回第一个存在的。

    文件名必须严格符合 `<名>.<扩展名>`。形如 `config.bak.kdl` 的
    `<名>.<其他>.<扩展名>`（stem 中含额外点）会被拒绝——这是约定之外的名字，
    避免把「备份/衍生文件」误当配置加载。

    Returns:
        存在的路径；找不到或名字不合法时返回 None。
    """
    p = Path(name_or_path) if name_or_path not in (None, "") else Path("config")
    if p.suffix.lower() in _EXT_PRIORITY:
        # 已带扩展名：要求 stem 不含额外点（config.bak.kdl 会被拒）
        if "." in p.stem:
            return None
        return p if p.exists() else None
    for ext in _EXT_PRIORITY:
        cand = p.with_suffix(ext)
        # 补全时同样拒绝 stem 含额外点的名字
        if "." in cand.stem:
            continue
        if cand.exists():
            return cand
    return None


# ── KDL 转换 ────────────────────────────────────────────────

def _kdl_node_value(node) -> Any:
    """把单个 KDL 节点转换成其"值"（dict / 标量 / list）。

    - 有 children：`{child_name: child_value}`；同名兄弟合并为 list。
    - 有 props：并入同一 dict（props 是 this 节点的直接键值元数据）。
    - 无 props 无 children：单 arg → 标量，多 arg → list，无 arg → None。
    """
    out: dict[str, Any] = {}
    multi: dict[str, list[Any]] = {}
    for child in node.children:
        multi.setdefault(child.name, []).append(_kdl_node_value(child))
    for name, vals in multi.items():
        out[name] = vals if len(vals) > 1 else vals[0]
    out.update(dict(node.properties))

    args = list(node.args)
    if out:  # 有 props/children → dict 结构；剩余 args 附为 _args
        if args:
            out["_args"] = args if len(args) > 1 else args[0]
        return out
    # 纯 args 节点：单值 / 列表 / 空
    if len(args) == 1:
        return args[0]
    if args:
        return args
    return None


def _parse_kdl(text: str) -> dict[str, Any]:
    """把顶层 KDL 节点转换成 `{node_name: value}` 节 map。"""
    if ckdl is None:
        raise RuntimeError("KDL 支持需要安装 ckdl：uv pip install ckdl")
    doc = ckdl.parse(text)
    result: dict[str, Any] = {}
    for node in doc.nodes:
        result[node.name] = _kdl_node_value(node)
    return result


def _coerce_known_lists(data: Any, field: Any) -> Any:
    """把 KDL 的单值标量按 Pydantic 字段 schema 归一成单元素 list。

    KDL 语法无法区分「单元素列表」与「标量」——`path "skills"` 在语法层是
    单参数节点，`_kdl_node_value` 会折叠成标量 `"skills"`。但对应字段若声明
    为 `list[X]`（如 `SkillsConfig.path`），就应包装为 `["skills"]`。
    此函数递归遍历 data，用 Pydantic 字段声明推导应作为 list 的路径。
    """

    def _is_list(ann) -> bool:
        """判断标注是否为 list[X]（容忍 Optional / Union / Annotated）。"""
        if ann is None:
            return False
        origin = get_origin(ann)
        if origin is list:
            return True
        # Annotated[X, ...]
        if origin is Annotated and get_args(ann):
            return _is_list(get_args(ann)[0])
        # X | None —— 注意可能是 types.UnionType（3.10+）或 typing.Union
        if origin is Union or origin is UnionType:
            return any(
                _is_list(a) for a in get_args(ann) if a is not type(None)
            )
        return False

    def _child_model(field) -> type | None:
        """从字段标注推导子模型类（递归剥 Annotated/Union）。"""
        if field is None:
            return None
        ann = field.annotation
        if ann is None:
            return None
        origin = get_origin(ann)
        if origin is Annotated and get_args(ann):
            return _child_model(_FieldLike(get_args(ann)[0]))
        if origin is Union or origin is UnionType:
            for a in get_args(ann):
                if a is not type(None):
                    m = _child_model(_FieldLike(a))
                    if m is not None:
                        return m
            return None
        if origin is dict and get_args(ann):
            # dict[str, X] → X 作为子模型
            return _child_model(_FieldLike(get_args(ann)[1]))
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            return ann
        return None

    class _FieldLike:
        """把任意 annotation 包成带 .annotation 的轻量对象。"""
        __slots__ = ("annotation",)
        def __init__(self, annotation):
            self.annotation = annotation

    # 字段声明为 list：
    if _is_list(getattr(field, "annotation", None)):
        if isinstance(data, list):
            # 已是列表：每个元素按其内省类型处理（元素指 dict 走 dict 分支，
            # 标量保持原样），避免二次包裹。取 list[X] 的元素类型 X 作为子模型。
            elem_field = field
            ann = getattr(field, "annotation", None)
            import typing as _t
            # 剥 Annotated
            o = _t.get_origin(ann)
            if o is Annotated:
                ann = _t.get_args(ann)[0]
            if _t.get_origin(ann) is list and _t.get_args(ann):
                elem_field = _FieldLike(_t.get_args(ann)[0])
            return [_coerce_known_lists(v, elem_field) for v in data]
        # 单元素（标量或单 dict）→ 整体包入，元素按原样是 list[X] 的合法值
        return [data]

    if isinstance(data, dict):
        # 确定子模型与字段：model 类直接取 model_fields，否则从标注下钻
        if isinstance(field, type) and issubclass(field, BaseModel):
            child = field
            fields = field.model_fields
        else:
            child = _child_model(field)
            fields = child.model_fields if child else {}
        # data 是"键值 map"(dict[str, Model])时，键不一定是字段名：
        # 能命中字段用字段处理，否则用 child 模型统一处理 value。
        return {
            key: (
                _coerce_known_lists(val, fields[key])
                if (fields and key in fields)
                else _coerce_known_lists(val, child)
            )
            for key, val in data.items()
        }
    return data


# ── 多格式解析分发 ──────────────────────────────────────────

_PARSERS = {
    ".kdl": lambda path: _parse_kdl(path.read_text(encoding="utf-8")),
    ".toml": lambda path: _load_toml(path),
    ".yaml": lambda path: yaml.safe_load(path.read_text(encoding="utf-8")),
    ".yml": lambda path: yaml.safe_load(path.read_text(encoding="utf-8")),
}


def _load_toml(path: Path) -> dict[str, Any]:
    import tomllib

    with path.open("rb") as f:
        return tomllib.load(f)


def _assert_section_root(data: Any, path: Path) -> dict[str, Any]:
    """配置文件根必须是显式的节（dict）——与 TOML 语义一致。"""
    if not isinstance(data, dict):
        kind = "列表" if isinstance(data, (list, tuple)) else "标量"
        raise ValueError(
            f"配置文件 {path} 根必须是显式的节结构（dict），不允许裸{kind}作为根"
        )
    return data


def load_config_file(path: str | Path) -> dict[str, Any]:
    """按扩展名解析任意配置文件为节 dict。

    Raises:
        FileNotFoundError: 文件不存在或扩展名未知。
        ValueError: 根不是节结构。
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"配置文件不存在: {p}")
    ext = p.suffix.lower()
    parser = _PARSERS.get(ext)
    if parser is None:
        raise ValueError(
            f"不支持的配置文件扩展名 {ext!r}（支持 {sorted(_PARSERS)}）"
        )
    return _assert_section_root(parser(p), p)


# ── pydantic-settings source ────────────────────────────────

class FileSettingsSource(InitSettingsSource):
    """从单个配置文件加载设置的 source，按扩展名自动选解析器。

    用法（在 `settings_customise_sources` 返回元组中）：
        return (env_settings, init_settings,
                FileSettingsSource(settings_cls, config_name))

    顺序即优先级：**env > init（CLI）> 文件**。
    """

    def __init__(
        self,
        settings_cls: type[T],
        config_name: str | Path = "config",
        encoding: str = "utf-8",
    ):
        path = resolve_config_path(config_name)
        data: dict[str, Any] = {}
        if path is not None:
            data = load_config_file(path)
            if path.suffix.lower() == ".kdl":
                data = _coerce_known_lists(data, settings_cls)
        self.file_path = path
        self.encoding = encoding
        super().__init__(settings_cls, data)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(file={self.file_path})"
