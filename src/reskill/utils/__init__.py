from .components import (
    AlertComponent,
    CodeBlockComponent,
    KeyValueComponent,
    SectionComponent,
    StatusComponent,
)
from .config import Settings, build_settings_class, get_skill_root, load_settings
from .errors import ExitCode, ensure_config, handle_httpx_errors, raise_exit
from .http import (
    AsyncHTTPClient,
    HTTPClient,
    create_async_client,
    create_client,
)
from .logging import init_logging, setup_logging
from .renderer import BaseComponent

# analytics_api / deltalake / iceberg are intentionally not imported here:
# they need optional dependencies (duckdb, polars, deltalake, pyiceberg).

# Iceberg — optional dependency (pyiceberg)
try:
    from .iceberg import (
        ensure_oss_s3_compat_env,
        load_iceberg_table,
        load_rest_catalog,
        oss_file_io_properties,
        patch_table_pyarrow_io,
    )
except ImportError:
    pass

__all__ = [
    # Renderer & Components
    "BaseComponent",
    "StatusComponent",
    "SectionComponent",
    "CodeBlockComponent",
    "AlertComponent",
    "KeyValueComponent",
    # Logging
    "setup_logging",
    "init_logging",
    # Errors
    "ExitCode",
    "raise_exit",
    "ensure_config",
    "handle_httpx_errors",
    # HTTP
    "HTTPClient",
    "AsyncHTTPClient",
    "create_client",
    "create_async_client",
    # Config
    "get_skill_root",
    "build_settings_class",
    "Settings",
    "load_settings",
    # Iceberg / Lakekeeper
    "ensure_oss_s3_compat_env",
    "oss_file_io_properties",
    "load_rest_catalog",
    "patch_table_pyarrow_io",
    "load_iceberg_table",
]
