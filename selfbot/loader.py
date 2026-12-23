"""Dynamic plugin loader.

Every module in `selfbot/plugins/` that exposes `register(client)` will be loaded.
"""
import importlib
import logging
import pkgutil
from pathlib import Path

log = logging.getLogger("selfbot.loader")

PLUGIN_PKG = "selfbot.plugins"


def load_plugins(client, owner_id: int | None = None) -> list[str]:
    loaded: list[str] = []
    pkg = importlib.import_module(PLUGIN_PKG)
    pkg_path = Path(pkg.__file__).parent

    # Keep risky automation plugins off the management host.
    import os
    role = (os.getenv("ROLE", "all") or "all").strip().lower()
    names = [m.name for m in pkgutil.iter_modules([str(pkg_path)]) if not m.name.startswith("_")]
    disabled_for_manage = {
        "enemies", "fishing", "meow", "music", "save_cat",
    }
    if role == "manage":
        skipped = sorted(set(names) & disabled_for_manage)
        names = [name for name in names if name not in disabled_for_manage]
        if skipped:
            log.warning("ROLE=manage: disabled plugins: %s", ", ".join(skipped))
    full_names = [f"{PLUGIN_PKG}.{n}" for n in names]
    import concurrent.futures as _cf

    def _safe_import(full_name):
        try:
            importlib.import_module(full_name)
            return None
        except Exception as exc:  # noqa: BLE001
            log.exception("Failed to import plugin %s: %s", full_name, exc)
            return (full_name, exc)

    with _cf.ThreadPoolExecutor(max_workers=8) as pool:
        _failed = [r for r in pool.map(_safe_import, full_names) if r]
    for _fn, _exc in _failed:
        log.error("Plugin skipped (import error): %s -> %s: %s", _fn, type(_exc).__name__, _exc)
    # Register sequentially (Telethon event registration is fast)
    for name in names:
        full_name = f"{PLUGIN_PKG}.{name}"
        try:
            module = importlib.import_module(full_name)
            if hasattr(module, "register"):
                if name in ("jesus_interact", "jesus_ai"):
                    module.register(client, owner_id=owner_id)
                else:
                    module.register(client)
                loaded.append(name)
                log.info("Plugin loaded: %s", name)
            else:
                log.warning("Plugin %s has no register(client)", name)
        except Exception as exc:  # noqa: BLE001
            log.exception("Failed to load plugin %s: %s", name, exc)

    return loaded
