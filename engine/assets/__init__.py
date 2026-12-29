"""External AI deliverable asset pool and admission/retirement lifecycle (stdlib only)."""

from .registry import (
    ASSET_SCHEME,
    ASSETS_MOUNTS_REL,
    AssetError,
    AssetRecord,
    check_asset_mounts,
    check_assets,
    gc_plan,
    list_asset_mounts,
    list_assets,
    promote_asset,
    register_asset,
    registry_path,
    resolve_asset,
    retire_asset,
    search_assets,
)

__all__ = [
    "ASSET_SCHEME",
    "ASSETS_MOUNTS_REL",
    "AssetError",
    "AssetRecord",
    "check_asset_mounts",
    "check_assets",
    "gc_plan",
    "list_asset_mounts",
    "list_assets",
    "promote_asset",
    "register_asset",
    "registry_path",
    "resolve_asset",
    "retire_asset",
    "search_assets",
]
