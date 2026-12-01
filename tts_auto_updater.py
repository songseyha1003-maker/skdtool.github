"""
Backward-compatible TTS Auto-Updater facade delegating to runtime_auto_updater.py.
Keeps all historical edge-tts helper names working seamlessly while sharing
the single unified PyPI SHA-256 + Smoke-Test + Rollback engine.
"""

from __future__ import annotations

import ssl
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from runtime_auto_updater import (
    ALLOWED_WHEEL_PREFIX,
    DEFAULT_CHECK_INTERVAL_SEC,
    FAILED_RETRY_COOLDOWN_SEC,
    PACKAGE_SPECS,
    DiskPackageFinder,
    activate_package_from_dir,
    apply_ssl_shield_to_edge_tts,
    check_and_update_package,
    get_app_dir,
    get_bundled_disk_pkg_dir,
    get_package_status,
    get_pkg_runtime_root,
    get_validated_runtime_pkg_dir,
    is_stable_semver,
    parse_ver_tuple,
    read_package_version_from_dir,
    register_package_callbacks,
    resolve_best_package_dir,
    rollback_runtime_package,
)

EDGE_TTS_SPEC = PACKAGE_SPECS["edge_tts"]
_TTS_BG_LOCK = threading.Lock()
_TTS_BG_STARTED = False


def get_tts_runtime_root() -> Path:
    return get_pkg_runtime_root("edge_tts")


def read_edge_tts_version_from_dir(pkg_dir: Optional[Path]) -> str:
    return read_package_version_from_dir(EDGE_TTS_SPEC, pkg_dir)


def get_bundled_disk_edge_tts_dir() -> Optional[Path]:
    return get_bundled_disk_pkg_dir(EDGE_TTS_SPEC)


def get_validated_runtime_edge_tts_dir(root: Optional[Path] = None) -> Optional[Path]:
    return get_validated_runtime_pkg_dir("edge_tts", root=root)


def resolve_best_edge_tts_dir() -> Tuple[Optional[Path], str, str]:
    return resolve_best_package_dir("edge_tts")


def activate_edge_tts_from_dir(pkg_dir: Optional[Path]) -> None:
    activate_package_from_dir("edge_tts", pkg_dir)


def rollback_runtime_tts(
    reason: str = "runtime_failure",
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
) -> Dict[str, Any]:
    return rollback_runtime_package("edge_tts", reason=reason, on_activated=on_activated)


def check_and_update_edge_tts(
    force: bool = False,
    check_interval_sec: float = DEFAULT_CHECK_INTERVAL_SEC,
    ssl_ctx: Optional[ssl.SSLContext] = None,
    run_live_probe: bool = True,
    can_hot_swap: Optional[Callable[[], bool]] = None,
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
) -> Dict[str, Any]:
    return check_and_update_package(
        "edge_tts",
        force=force,
        check_interval_sec=check_interval_sec,
        can_hot_swap=can_hot_swap,
        on_activated=on_activated,
        ssl_ctx=ssl_ctx,
        run_live_probe=run_live_probe,
    )


def get_tts_auto_update_status() -> Dict[str, Any]:
    return get_package_status("edge_tts")


def start_background_tts_auto_update(
    delay_sec: float = 4.0,
    ssl_ctx: Optional[ssl.SSLContext] = None,
    can_hot_swap: Optional[Callable[[], bool]] = None,
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
) -> None:
    global _TTS_BG_STARTED
    register_package_callbacks(
        "edge_tts",
        can_hot_swap=can_hot_swap,
        on_activated=on_activated,
        ssl_ctx=ssl_ctx,
    )
    with _TTS_BG_LOCK:
        if _TTS_BG_STARTED:
            return
        _TTS_BG_STARTED = True

    def _worker():
        import time

        if delay_sec > 0:
            time.sleep(delay_sec)
        try:
            res = check_and_update_edge_tts(
                force=False,
                ssl_ctx=ssl_ctx,
                run_live_probe=True,
                can_hot_swap=can_hot_swap,
                on_activated=on_activated,
            )
            if res.get("updated"):
                print(
                    f"[TTS Auto-Updater] Upgraded edge-tts {res.get('previous_version')} -> "
                    f"{res.get('current_version')} (SHA-256 verified & smoke-tested)."
                )
        except Exception as e:
            print(f"[TTS Auto-Updater] Background check note: {e}")

    threading.Thread(target=_worker, name="TTSAutoUpdater", daemon=True).start()
