"""
SN TOOL Unified Runtime Self-Updater
====================================
Safely keeps all pure-Python & self-contained runtime engines up to date
directly on user machines without requiring full EXE rebuilds:
  - edge_tts       (Microsoft Edge Khmer Neural TTS)
  - yt_dlp         (YouTube / social video downloader & EJS challenges)
  - certifi        (Mozilla CA root bundle for HTTPS / PyPI / Edge / Gemini)
  - faster_whisper (Whisper STT wrapper + Silero VAD assets)
  - imageio_ffmpeg (Bundled FFmpeg binary for mixing & rubberband/loudnorm)
  - google_genai   (Google Gemini SDK, when runtime deps like httpx2 exist)

Security & Reliability Pipeline per Package:
  1. Official PyPI HTTPS JSON polling (https://pypi.org/pypi/<pkg>/json)
  2. Strict Python & platform wheel compatibility check + host allowlist
  3. Cryptographic SHA-256 verification + Zip-Slip & extension allowlist
  4. Static bytecode + dependency audit before touching active modules
  5. Isolated sandbox import + functional smoke-test in staging/
  6. Atomic staging -> current/ (with backup/ for rollback, or pending/ if locked)
  7. Multi-step Auto-Rollback (current -> backup -> bundled) with 7-day blacklist
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import hashlib
import hmac
import importlib
import importlib.metadata
import importlib.util
import io
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


DEFAULT_CHECK_INTERVAL_SEC = 12 * 3600
FAILED_RETRY_COOLDOWN_SEC = 7 * 24 * 3600
ALLOWED_WHEEL_PREFIX = "https://files.pythonhosted.org/"

_GLOBAL_LOCKS_GUARD = threading.Lock()
_PKG_UPDATE_LOCKS: Dict[str, threading.RLock] = {}
_PKG_SWAP_LOCKS: Dict[str, threading.RLock] = {}
_RUNTIME_ROOT_OVERRIDE: Optional[Path] = None

_CALLBACKS_GUARD = threading.Lock()
_PKG_CALLBACKS: Dict[str, Dict[str, Any]] = {}
_STATE_MEM: Dict[str, Dict[str, Any]] = {}
_BG_STARTED = False
_BG_LOCK = threading.Lock()


@dataclass(frozen=True)
class PackageSpec:
    key: str
    pypi_name: str
    import_name: str
    archive_prefix: str
    rel_path_parts: Tuple[str, ...]
    version_rel_path: str
    allowed_exts: Tuple[str, ...]
    max_wheel_bytes: int
    min_files: int
    wheel_mode: str = "any"  # "any" or "platform"
    audit_mode: str = "strict_ast"  # "strict_ast", "top_level_ast", "compile_only"
    skip_audit_names: Tuple[str, ...] = ("cli.py", "__main__.py")
    skip_extract_subpaths: Tuple[str, ...] = ()
    legacy_dir_name: Optional[str] = None
    optional_probe_kwargs: Dict[str, Any] = field(default_factory=dict)


def _get_pkg_lock(lock_map: Dict[str, threading.RLock], pkg_key: str) -> threading.RLock:
    with _GLOBAL_LOCKS_GUARD:
        lock = lock_map.get(pkg_key)
        if lock is None:
            lock = threading.RLock()
            lock_map[pkg_key] = lock
        return lock


def parse_ver_tuple(ver_str: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver_str or ""))]
    return tuple(nums) if nums else (0,)


def is_stable_semver(ver_str: str) -> bool:
    s = str(ver_str or "").strip()
    if not s:
        return False
    parts = s.split(".")
    return len(parts) >= 2 and all(p.isdigit() for p in parts)


def get_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(os.path.dirname(sys.executable)).resolve()
    return Path(__file__).resolve().parent


def get_runtime_root() -> Path:
    if _RUNTIME_ROOT_OVERRIDE is not None:
        return Path(_RUNTIME_ROOT_OVERRIDE)
    app_dir = get_app_dir()
    base = app_dir / "data" if (app_dir / "data").is_dir() else Path.cwd() / "data"
    root = base / "runtime_packages"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _migrate_legacy_runtime_dir_if_needed(spec: PackageSpec, pkg_root: Path) -> None:
    if not spec.legacy_dir_name:
        return
    legacy_root = pkg_root.parent.parent / spec.legacy_dir_name
    if not legacy_root.is_dir():
        return
    cur_new = pkg_root / "current"
    if cur_new.exists() or (pkg_root / "state.json").is_file():
        return
    for item_name in ("current", "backup", "state.json"):
        src = legacy_root / item_name
        dst = pkg_root / item_name
        if src.exists() and not dst.exists():
            try:
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
            except Exception:
                pass


def get_pkg_runtime_root(pkg_key: str) -> Path:
    spec = PACKAGE_SPECS[pkg_key]
    pkg_root = get_runtime_root() / pkg_key
    pkg_root.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_runtime_dir_if_needed(spec, pkg_root)
    return pkg_root


class DiskPackageFinder:
    """
    MetaPathFinder prioritizing a validated disk package directory above PYZ/site-packages.
    Supports both top-level packages (e.g. 'edge_tts') and dotted namespaces (e.g. 'google.genai').
    """

    def __init__(self, pkg_name: str, pkg_dir: Path):
        self.pkg_name = pkg_name
        self.pkg_dir = Path(pkg_dir)

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname != self.pkg_name and not fullname.startswith(self.pkg_name + "."):
            return None
        rel = fullname[len(self.pkg_name) :].lstrip(".")
        parts = [p for p in rel.split(".") if p] if rel else []
        pkg_sub = self.pkg_dir.joinpath(*parts)
        for init_name in ("__init__.py", "__init__.pyc"):
            cand_init = pkg_sub / init_name
            if cand_init.is_file():
                return importlib.util.spec_from_file_location(
                    fullname, str(cand_init), submodule_search_locations=[str(pkg_sub)]
                )
        if parts:
            parent_dir = self.pkg_dir.joinpath(*parts[:-1]) if len(parts) > 1 else self.pkg_dir
            stem = parts[-1]
            for ext in (".py", ".pyc"):
                cand_mod = parent_dir / f"{stem}{ext}"
                if cand_mod.is_file():
                    return importlib.util.spec_from_file_location(fullname, str(cand_mod))
        return None


def _is_usable_pkg_dir(pkg_dir: Path) -> bool:
    return (pkg_dir / "__init__.py").is_file() or (pkg_dir / "__init__.pyc").is_file()


def read_package_version_from_dir(spec: PackageSpec, pkg_dir: Optional[Path]) -> str:
    if pkg_dir is None:
        return ""
    for rel in (spec.version_rel_path, "__init__.py"):
        ver_file = pkg_dir / rel
        if ver_file.is_file():
            try:
                txt = ver_file.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', txt)
                if m:
                    return m.group(1).strip()
            except Exception:
                pass
    return ""


def _load_state(rt_root: Path) -> Dict[str, Any]:
    sf = rt_root / "state.json"
    if sf.is_file():
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"last_check_ts": 0.0, "last_checked_version": "", "active_version": "", "failed_versions": {}}


def _save_state(rt_root: Path, state: Dict[str, Any]) -> None:
    try:
        sf = rt_root / "state.json"
        tmp = rt_root / "state.json.tmp"
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(sf))
    except Exception:
        pass


def _is_version_failed(state: Dict[str, Any], ver: str, now: Optional[float] = None) -> bool:
    if not ver:
        return False
    failed = state.get("failed_versions") or {}
    entry = failed.get(ver)
    if not entry:
        return False
    ts = float(entry.get("ts") or 0.0) if isinstance(entry, dict) else 0.0
    cur_t = time.time() if now is None else now
    return (cur_t - ts) < FAILED_RETRY_COOLDOWN_SEC


def _pkg_dir_inside_container(spec: PackageSpec, container_dir: Path) -> Path:
    return container_dir.joinpath(*spec.rel_path_parts)


def get_bundled_disk_pkg_dir(spec: PackageSpec) -> Optional[Path]:
    app_dir = get_app_dir()
    mod_dir = Path(__file__).resolve().parent
    seen: set[str] = set()
    for base in (app_dir, app_dir / "_internal", mod_dir, mod_dir / "_internal"):
        key = str(base).lower()
        if key in seen:
            continue
        seen.add(key)
        cand = base.joinpath(*spec.rel_path_parts)
        if _is_usable_pkg_dir(cand):
            return cand
    return None


def _try_promote_pending_unlocked(spec: PackageSpec, rt_root: Path) -> None:
    pending_dir = rt_root / "pending"
    meta_file = pending_dir / ".meta.json"
    pkg_dir = _pkg_dir_inside_container(spec, pending_dir)
    if not (_is_usable_pkg_dir(pkg_dir) and meta_file.is_file()):
        return
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not meta.get("validated"):
            shutil.rmtree(pending_dir, ignore_errors=True)
            return
        ver = str(meta.get("version") or "").strip()
        disk_ver = read_package_version_from_dir(spec, pkg_dir)
        state = _load_state(rt_root)
        if not disk_ver or disk_ver != ver or _is_version_failed(state, disk_ver):
            shutil.rmtree(pending_dir, ignore_errors=True)
            return
        cur_dir = rt_root / "current"
        bak_dir = rt_root / "backup"
        if bak_dir.exists():
            shutil.rmtree(bak_dir, ignore_errors=True)
        if cur_dir.exists():
            os.replace(str(cur_dir), str(bak_dir))
        os.replace(str(pending_dir), str(cur_dir))
        state["active_version"] = disk_ver
        _save_state(rt_root, state)
    except Exception:
        pass


def get_validated_runtime_pkg_dir(pkg_key: str, root: Optional[Path] = None) -> Optional[Path]:
    spec = PACKAGE_SPECS[pkg_key]
    rt_root = root or get_pkg_runtime_root(pkg_key)
    _try_promote_pending_unlocked(spec, rt_root)
    cur_dir = rt_root / "current"
    pkg_dir = _pkg_dir_inside_container(spec, cur_dir)
    meta_file = cur_dir / ".meta.json"
    if not ((pkg_dir / "__init__.py").is_file() and meta_file.is_file()):
        return None
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not meta.get("validated"):
            return None
        disk_ver = read_package_version_from_dir(spec, pkg_dir)
        meta_ver = str(meta.get("version") or "").strip()
        if not disk_ver or disk_ver != meta_ver:
            return None
        state = _load_state(rt_root)
        if _is_version_failed(state, disk_ver):
            return None
        return pkg_dir
    except Exception:
        return None


def resolve_best_package_dir(pkg_key: str) -> Tuple[Optional[Path], str, str]:
    """
    Pick highest-version valid package source:
    - validated runtime_auto (data/runtime_packages/<pkg>/current/...)
    - bundled_disk (_internal/... or app_dir/...)
    - environment (site-packages when non-frozen, or frozen PYZ fallback)
    """
    spec = PACKAGE_SPECS[pkg_key]
    candidates: List[Tuple[Tuple[int, ...], Path, str, str]] = []

    rt_pkg = get_validated_runtime_pkg_dir(pkg_key)
    if rt_pkg is not None:
        rt_ver = read_package_version_from_dir(spec, rt_pkg)
        if rt_ver:
            candidates.append((parse_ver_tuple(rt_ver), rt_pkg, "runtime_auto", rt_ver))

    bnd_pkg = get_bundled_disk_pkg_dir(spec)
    if bnd_pkg is not None:
        bnd_ver = read_package_version_from_dir(spec, bnd_pkg) or "0.0.0"
        candidates.append((parse_ver_tuple(bnd_ver), bnd_pkg, "bundled_disk", bnd_ver))

    env_ver_str = ""
    env_ver_tuple = (0,)
    if not getattr(sys, "frozen", False):
        try:
            env_ver_str = importlib.metadata.version(spec.pypi_name)
            env_ver_tuple = parse_ver_tuple(env_ver_str)
        except Exception:
            pass

    if candidates:
        candidates.sort(key=lambda item: (item[0], 1 if item[2] == "bundled_disk" else 0), reverse=True)
        best_tuple, best_dir, best_tag, best_ver = candidates[0]
        if getattr(sys, "frozen", False) or best_tuple >= env_ver_tuple or env_ver_tuple == (0,):
            return best_dir, best_tag, best_ver

    return None, "environment", env_ver_str


def _clear_sys_modules_for_pkg(import_name: str) -> None:
    prefix = import_name + "."
    for loaded_name in [k for k in list(sys.modules) if k == import_name or k.startswith(prefix)]:
        sys.modules.pop(loaded_name, None)
    if "." in import_name:
        parent_name, child_attr = import_name.rsplit(".", 1)
        parent_mod = sys.modules.get(parent_name)
        if parent_mod is not None and hasattr(parent_mod, child_attr):
            try:
                delattr(parent_mod, child_attr)
            except Exception:
                pass


def activate_package_from_dir(pkg_key: str, pkg_dir: Optional[Path]) -> None:
    spec = PACKAGE_SPECS[pkg_key]
    swap_lock = _get_pkg_lock(_PKG_SWAP_LOCKS, pkg_key)
    with swap_lock:
        _clear_sys_modules_for_pkg(spec.import_name)
        sys.meta_path[:] = [
            f for f in sys.meta_path if not (isinstance(f, DiskPackageFinder) and f.pkg_name == spec.import_name)
        ]
        if pkg_dir is not None:
            sys.meta_path.insert(0, DiskPackageFinder(spec.import_name, pkg_dir))


def _get_loaded_version(spec: PackageSpec) -> str:
    mod = sys.modules.get(spec.import_name)
    if mod is None:
        return ""
    ver = getattr(mod, "__version__", "")
    if not ver and spec.key == "yt_dlp":
        try:
            ver_mod = sys.modules.get("yt_dlp.version") or importlib.import_module("yt_dlp.version")
            ver = getattr(ver_mod, "__version__", "")
        except Exception:
            pass
    return str(ver or "")


def boot_activate_and_import(
    pkg_key: str,
    import_fn: Optional[Callable[[], Any]] = None,
) -> Tuple[Optional[Path], str, str]:
    """
    Resolve and activate the highest validated version of pkg_key at boot,
    execute import_fn (or import_module), and auto-rollback if runtime_auto fails boot import.
    """
    best_dir, source_tag, resolved_ver = resolve_best_package_dir(pkg_key)
    if best_dir is not None:
        activate_package_from_dir(pkg_key, best_dir)

    spec = PACKAGE_SPECS[pkg_key]
    try:
        if import_fn is not None:
            import_fn()
        else:
            importlib.import_module(spec.import_name)
        loaded_ver = _get_loaded_version(spec) or resolved_ver
        return best_dir, source_tag, loaded_ver
    except Exception as boot_err:
        if source_tag == "runtime_auto":
            print(f"[Runtime Auto-Updater] Boot import failed for {pkg_key} ({boot_err}); rolling back...")
            rollback_runtime_package(pkg_key, reason=f"boot_import_failed: {boot_err}")
            best_dir, source_tag, resolved_ver = resolve_best_package_dir(pkg_key)
            if import_fn is not None:
                import_fn()
            else:
                importlib.import_module(spec.import_name)
            loaded_ver = _get_loaded_version(spec) or resolved_ver
            return best_dir, source_tag, loaded_ver
        raise


def register_package_callbacks(
    pkg_key: str,
    can_hot_swap: Optional[Callable[[], bool]] = None,
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
    ssl_ctx: Optional[ssl.SSLContext] = None,
) -> None:
    if pkg_key not in PACKAGE_SPECS:
        return
    with _CALLBACKS_GUARD:
        entry = _PKG_CALLBACKS.setdefault(pkg_key, {})
        if can_hot_swap is not None:
            entry["can_hot_swap"] = can_hot_swap
        if on_activated is not None:
            entry["on_activated"] = on_activated
        if ssl_ctx is not None:
            entry["ssl_ctx"] = ssl_ctx


def apply_ssl_shield_to_edge_tts(ssl_ctx: Optional[ssl.SSLContext]) -> None:
    if ssl_ctx is None:
        return
    for mod_name in ("edge_tts.network", "edge_tts.communicate", "edge_tts.voices"):
        try:
            mod = __import__(mod_name, fromlist=["*"])
            if hasattr(mod, "SSL_CTX"):
                setattr(mod, "SSL_CTX", ssl_ctx)
            if hasattr(mod, "_SSL_CTX"):
                setattr(mod, "_SSL_CTX", ssl_ctx)
        except Exception:
            pass


def _build_strict_pypi_ssl_context() -> ssl.SSLContext:
    # Prefer our validated runtime/bundled certifi if resolvable
    try:
        best_dir, _, _ = resolve_best_package_dir("certifi")
        if best_dir is not None:
            ca = best_dir / "cacert.pem"
            if ca.is_file():
                return ssl.create_default_context(cafile=str(ca))
    except Exception:
        pass
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _python_requirement_satisfied(req_spec: str) -> bool:
    if not req_spec:
        return True
    cur = sys.version_info[:3]
    for raw_clause in str(req_spec).split(","):
        clause = raw_clause.strip()
        if not clause:
            continue
        m = re.match(r"^(<=|>=|==|!=|<|>)\s*(\d+(?:\.\d+)*)(?:\.\*)?$", clause)
        if not m:
            continue
        op, ver_s = m.group(1), m.group(2)
        target = parse_ver_tuple(ver_s)
        pad_len = max(len(cur), len(target))
        c_pad = cur + (0,) * (pad_len - len(cur))
        t_pad = target + (0,) * (pad_len - len(target))
        if op == ">=" and not (c_pad >= t_pad):
            return False
        if op == "<=" and not (c_pad <= t_pad):
            return False
        if op == ">" and not (c_pad > t_pad):
            return False
        if op == "<" and not (c_pad < t_pad):
            return False
        if op == "==" and c_pad[: len(target)] != target:
            return False
        if op == "!=" and c_pad[: len(target)] == target:
            return False
    return True


def _matches_wheel_target(spec: PackageSpec, filename: str) -> bool:
    fn = filename.lower()
    if not fn.endswith(".whl"):
        return False
    if spec.wheel_mode == "any":
        return fn.endswith("py3-none-any.whl") or fn.endswith("-any.whl")
    if spec.wheel_mode == "platform":
        if sys.platform == "win32":
            want = "win_amd64.whl" if sys.maxsize > 2**32 else "win32.whl"
            return fn.endswith(f"-{want}")
        mach = platform.machine().lower()
        if sys.platform == "darwin":
            arch_tok = "arm64" if "arm" in mach else "x86_64"
            return "macosx" in fn and (arch_tok in fn or "universal2" in fn)
        arch_tok = "aarch64" if "arm" in mach or "aarch64" in mach else "x86_64"
        return "manylinux" in fn and arch_tok in fn
    return False


def _fetch_latest_pypi_pkg(spec: PackageSpec, timeout: float = 12.0) -> Dict[str, Any]:
    ctx = _build_strict_pypi_ssl_context()
    pypi_url = f"https://pypi.org/pypi/{spec.pypi_name}/json"
    req = urllib.request.Request(
        pypi_url,
        headers={
            "Accept": "application/json",
            "User-Agent": "SN_TOOL_Runtime_AutoUpdater/2.0",
        },
    )
    last_err = None
    payload = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                time.sleep(0.5)
    if payload is None:
        raise last_err  # type: ignore[misc]

    info = payload.get("info") or {}
    latest_ver = str(info.get("version") or "").strip()
    if not is_stable_semver(latest_ver):
        return {"skip": True, "reason": f"non_stable_version:{latest_ver}", "version": latest_ver}

    if not _python_requirement_satisfied(str(info.get("requires_python") or "")):
        return {"skip": True, "reason": f"python_incompatible:{info.get('requires_python')}", "version": latest_ver}

    urls = (payload.get("releases") or {}).get(latest_ver) or payload.get("urls") or []
    wheel = None
    for item in urls:
        if item.get("yanked"):
            continue
        fn = str(item.get("filename") or "")
        if item.get("packagetype") == "bdist_wheel" and _matches_wheel_target(spec, fn):
            wheel = item
            break

    if not wheel:
        return {"skip": True, "reason": "no_compatible_wheel", "version": latest_ver}

    wheel_url = str(wheel.get("url") or "")
    sha256 = str((wheel.get("digests") or {}).get("sha256") or "").strip().lower()
    if not wheel_url.startswith(ALLOWED_WHEEL_PREFIX) or len(sha256) != 64:
        return {"skip": True, "reason": "invalid_wheel_metadata", "version": latest_ver}

    return {
        "skip": False,
        "version": latest_ver,
        "wheel_url": wheel_url,
        "sha256": sha256,
        "filename": wheel.get("filename", ""),
        "size": int(wheel.get("size") or 0),
    }


def _download_and_extract_wheel(
    spec: PackageSpec,
    wheel_url: str,
    expected_sha256: str,
    staging_dir: Path,
    expected_ver: str,
) -> Path:
    ctx = _build_strict_pypi_ssl_context()
    req = urllib.request.Request(wheel_url, headers={"User-Agent": "SN_TOOL_Runtime_AutoUpdater/2.0"})
    dl_timeout = 60.0 if spec.max_wheel_bytes > 20 * 1024 * 1024 else 25.0
    with urllib.request.urlopen(req, timeout=dl_timeout, context=ctx) as resp:
        data = resp.read(spec.max_wheel_bytes + 1)

    if len(data) > spec.max_wheel_bytes or len(data) < 2048:
        raise RuntimeError(f"Unexpected {spec.pypi_name} wheel size: {len(data)} bytes")

    actual_sha = hashlib.sha256(data).hexdigest().lower()
    if not hmac.compare_digest(actual_sha, expected_sha256.lower()):
        raise RuntimeError(f"SHA-256 mismatch ({actual_sha[:12]} != {expected_sha256[:12]})")

    staging_root = staging_dir.resolve()
    staging_root.mkdir(parents=True, exist_ok=True)
    extracted_count = 0

    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"Corrupted wheel entry: {bad}")
        for info in zf.infolist():
            norm_name = info.filename.replace("\\", "/")
            if info.is_dir() or not norm_name.startswith(spec.archive_prefix):
                continue
            rel_inside = norm_name[len(spec.archive_prefix) :]
            if any(rel_inside.startswith(sp) for sp in spec.skip_extract_subpaths):
                continue
            if not any(norm_name.lower().endswith(ext) for ext in spec.allowed_exts):
                continue
            target_p = (staging_root / norm_name).resolve()
            if staging_root not in target_p.parents:
                raise RuntimeError(f"Unsafe Zip-Slip path blocked: {norm_name}")
            target_p.parent.mkdir(parents=True, exist_ok=True)
            target_p.write_bytes(zf.read(info))
            extracted_count += 1

    staged_pkg = _pkg_dir_inside_container(spec, staging_root)
    if extracted_count < spec.min_files or not (staged_pkg / "__init__.py").is_file():
        raise RuntimeError(f"Incomplete {spec.key} package extracted ({extracted_count} files)")

    disk_ver = read_package_version_from_dir(spec, staged_pkg)
    if disk_ver != expected_ver:
        raise RuntimeError(f"Wheel version mismatch ({disk_ver} != {expected_ver})")

    return staged_pkg


def _static_audit_staged_package(spec: PackageSpec, staged_pkg: Path) -> None:
    """Compile all .py files and check runtime imports according to spec.audit_mode."""
    stdlib_names = getattr(sys, "stdlib_module_names", set())
    pkg_top = spec.import_name.split(".")[0]

    for py_file in sorted(staged_pkg.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8", errors="replace")
        compile(src, str(py_file), "exec")
        if spec.audit_mode == "compile_only":
            continue
        rel_str = py_file.relative_to(staged_pkg).as_posix()
        if py_file.name in spec.skip_audit_names or rel_str in spec.skip_audit_names or "/tests/" in f"/{rel_str}/":
            continue
        if py_file.name.startswith(("test_", "_test_")) or py_file.name == "conftest.py":
            continue

        tree = ast.parse(src, filename=str(py_file))
        nodes: Iterable[ast.AST] = ast.walk(tree) if spec.audit_mode == "strict_ast" else tree.body
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top and top not in stdlib_names and top != pkg_top:
                        if importlib.util.find_spec(top) is None:
                            raise RuntimeError(f"Missing runtime dependency '{top}' required by {rel_str}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top and top not in stdlib_names and top != pkg_top:
                    if importlib.util.find_spec(top) is None:
                        raise RuntimeError(f"Missing runtime dependency '{top}' required by {rel_str}")


def _run_coro_sync(coro_fn: Callable[[], Any], timeout_sec: float = 25.0) -> Any:
    try:
        asyncio.get_running_loop()
        has_loop = True
    except RuntimeError:
        has_loop = False
    if has_loop:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(coro_fn())).result(timeout=timeout_sec)
    return asyncio.run(coro_fn())


def _is_transient_network_err(err: Exception) -> bool:
    err_l = str(err).lower()
    return any(
        tok in err_l
        for tok in ("getaddrinfo", "timed out", "timeout", "cannot connect", "network is unreachable", "connection refused")
    )


def _smoke_edge_tts(
    spec: PackageSpec,
    staged_pkg: Path,
    expected_ver: str,
    ssl_ctx: Optional[ssl.SSLContext] = None,
    run_live_probe: bool = True,
) -> Tuple[bool, str, bool]:
    import edge_tts as staged_mod

    if getattr(staged_mod, "__version__", "") != expected_ver:
        return False, f"Imported version mismatch: {getattr(staged_mod, '__version__', '?')}", False
    if ssl_ctx is not None:
        apply_ssl_shield_to_edge_tts(ssl_ctx)
    for v_id in ("km-KH-SreymomNeural", "km-KH-PisethNeural"):
        staged_mod.Communicate(text="សួស្តី។", voice=v_id)

    if run_live_probe:
        async def _probe_live():
            last_exc = None
            for v_id in ("km-KH-PisethNeural", "km-KH-SreymomNeural"):
                try:
                    comm = staged_mod.Communicate(text="សួស្តី", voice=v_id)
                    total_bytes = 0
                    async for chunk in comm.stream():
                        if chunk.get("type") == "audio":
                            total_bytes += len(chunk.get("data") or b"")
                    if total_bytes > 500:
                        return total_bytes
                except Exception as ex:
                    last_exc = ex
            if last_exc:
                raise last_exc
            raise RuntimeError("Empty audio bytes in smoke probe")

        n_bytes = _run_coro_sync(_probe_live, timeout_sec=18.0)
        if n_bytes <= 500:
            return False, f"Live smoke probe produced too few audio bytes ({n_bytes})", False
    return True, f"Smoke-test passed (v{expected_ver})", False


def _smoke_yt_dlp(spec: PackageSpec, staged_pkg: Path, expected_ver: str, **_: Any) -> Tuple[bool, str, bool]:
    import yt_dlp as staged_mod
    import yt_dlp.version as staged_ver_mod

    got_ver = str(getattr(staged_ver_mod, "__version__", "") or "")
    if got_ver != expected_ver:
        return False, f"Imported yt_dlp version mismatch: {got_ver}", False
    if staged_pkg.resolve() not in Path(staged_mod.__file__).resolve().parents:
        return False, "yt_dlp did not import from staging directory", False
    ydl = staged_mod.YoutubeDL({"quiet": True, "no_warnings": True})
    try:
        ie_count = len(getattr(ydl, "_ies", []))
        if ie_count < 500:
            return False, f"Too few yt_dlp extractors loaded ({ie_count})", False
    finally:
        try:
            ydl.close()
        except Exception:
            pass
    return True, f"Smoke-test passed (yt_dlp {expected_ver}, {ie_count} extractors)", False


def _smoke_certifi(spec: PackageSpec, staged_pkg: Path, expected_ver: str, **_: Any) -> Tuple[bool, str, bool]:
    import certifi as staged_mod

    got_ver = str(getattr(staged_mod, "__version__", "") or "")
    if got_ver != expected_ver:
        return False, f"Imported certifi version mismatch: {got_ver}", False
    ca_path = Path(staged_mod.where()).resolve()
    if staged_pkg.resolve() not in ca_path.parents or not ca_path.is_file():
        return False, f"certifi.where() not in staged package: {ca_path}", False
    if ca_path.stat().st_size < 10000:
        return False, f"CA bundle too small: {ca_path.stat().st_size}", False
    ctx = ssl.create_default_context(cafile=str(ca_path))
    ca_count = int(ctx.cert_store_stats().get("x509_ca", 0))
    if ca_count < 50:
        return False, f"CA store count too small: {ca_count}", False
    return True, f"Smoke-test passed (certifi {expected_ver}, {ca_count} CAs)", False


def _smoke_faster_whisper(spec: PackageSpec, staged_pkg: Path, expected_ver: str, **_: Any) -> Tuple[bool, str, bool]:
    import faster_whisper as staged_mod
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    got_ver = str(getattr(staged_mod, "__version__", "") or "")
    if got_ver != expected_ver:
        return False, f"Imported faster_whisper version mismatch: {got_ver}", False
    if not callable(WhisperModel) or not callable(BatchedInferencePipeline):
        return False, "faster_whisper missing WhisperModel/BatchedInferencePipeline", False
    onnx_files = list((staged_pkg / "assets").glob("*.onnx")) if (staged_pkg / "assets").is_dir() else []
    if not onnx_files:
        return False, "faster_whisper missing Silero VAD .onnx assets", False
    return True, f"Smoke-test passed (faster_whisper {expected_ver}, {len(onnx_files)} VAD asset(s))", False


def _smoke_imageio_ffmpeg(spec: PackageSpec, staged_pkg: Path, expected_ver: str, **_: Any) -> Tuple[bool, str, bool]:
    import imageio_ffmpeg as staged_mod

    got_ver = str(getattr(staged_mod, "__version__", "") or "")
    if got_ver != expected_ver:
        return False, f"Imported imageio_ffmpeg version mismatch: {got_ver}", False
    exe_path = Path(staged_mod.get_ffmpeg_exe()).resolve()
    if staged_pkg.resolve() not in exe_path.parents or not exe_path.is_file():
        return False, f"ffmpeg binary not inside staged dir: {exe_path}", False
    kwargs: Dict[str, Any] = {"capture_output": True, "text": True, "timeout": 15}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.run([str(exe_path), "-filters"], **kwargs)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or not all(f in out for f in ("rubberband", "loudnorm", "atempo")):
        return False, f"FFmpeg smoke check failed (rc={proc.returncode})", False
    return True, f"Smoke-test passed (imageio_ffmpeg {expected_ver}, {exe_path.name})", False


def _smoke_google_genai(spec: PackageSpec, staged_pkg: Path, expected_ver: str, **_: Any) -> Tuple[bool, str, bool]:
    from google import genai as staged_mod
    from google.genai import types as staged_types

    got_ver = str(getattr(staged_mod, "__version__", "") or "")
    if got_ver != expected_ver:
        return False, f"Imported google.genai version mismatch: {got_ver}", False
    if staged_pkg.resolve() not in Path(staged_mod.__file__).resolve().parents:
        return False, "google.genai did not import from staging directory", False
    client = staged_mod.Client(api_key="AIzaSySmokeTestKey123")
    cfg = staged_types.GenerateContentConfig(temperature=0.2)
    if client is None or cfg is None:
        return False, "google.genai client/config construction failed", False
    return True, f"Smoke-test passed (google.genai {expected_ver})", False


_SMOKE_TESTERS: Dict[str, Callable[..., Tuple[bool, str, bool]]] = {
    "edge_tts": _smoke_edge_tts,
    "yt_dlp": _smoke_yt_dlp,
    "certifi": _smoke_certifi,
    "faster_whisper": _smoke_faster_whisper,
    "imageio_ffmpeg": _smoke_imageio_ffmpeg,
    "google_genai": _smoke_google_genai,
}


PACKAGE_SPECS: Dict[str, PackageSpec] = {
    "edge_tts": PackageSpec(
        key="edge_tts",
        pypi_name="edge-tts",
        import_name="edge_tts",
        archive_prefix="edge_tts/",
        rel_path_parts=("edge_tts",),
        version_rel_path="version.py",
        allowed_exts=(".py",),
        max_wheel_bytes=5 * 1024 * 1024,
        min_files=5,
        audit_mode="strict_ast",
        skip_audit_names=("cli.py", "__main__.py"),
        legacy_dir_name="tts_runtime",
    ),
    "yt_dlp": PackageSpec(
        key="yt_dlp",
        pypi_name="yt-dlp",
        import_name="yt_dlp",
        archive_prefix="yt_dlp/",
        rel_path_parts=("yt_dlp",),
        version_rel_path="version.py",
        allowed_exts=(".py", ".js"),
        max_wheel_bytes=15 * 1024 * 1024,
        min_files=200,
        audit_mode="compile_only",
    ),
    "certifi": PackageSpec(
        key="certifi",
        pypi_name="certifi",
        import_name="certifi",
        archive_prefix="certifi/",
        rel_path_parts=("certifi",),
        version_rel_path="__init__.py",
        allowed_exts=(".py", ".pem", ".typed"),
        max_wheel_bytes=5 * 1024 * 1024,
        min_files=3,
        audit_mode="strict_ast",
    ),
    "faster_whisper": PackageSpec(
        key="faster_whisper",
        pypi_name="faster-whisper",
        import_name="faster_whisper",
        archive_prefix="faster_whisper/",
        rel_path_parts=("faster_whisper",),
        version_rel_path="version.py",
        allowed_exts=(".py", ".onnx", ".json"),
        max_wheel_bytes=15 * 1024 * 1024,
        min_files=5,
        audit_mode="top_level_ast",
    ),
    "imageio_ffmpeg": PackageSpec(
        key="imageio_ffmpeg",
        pypi_name="imageio-ffmpeg",
        import_name="imageio_ffmpeg",
        archive_prefix="imageio_ffmpeg/",
        rel_path_parts=("imageio_ffmpeg",),
        version_rel_path="_definitions.py",
        allowed_exts=(".py", ".exe"),
        max_wheel_bytes=80 * 1024 * 1024,
        min_files=3,
        wheel_mode="platform",
        audit_mode="strict_ast",
    ),
    "google_genai": PackageSpec(
        key="google_genai",
        pypi_name="google-genai",
        import_name="google.genai",
        archive_prefix="google/genai/",
        rel_path_parts=("google", "genai"),
        version_rel_path="version.py",
        allowed_exts=(".py", ".typed"),
        max_wheel_bytes=15 * 1024 * 1024,
        min_files=20,
        audit_mode="top_level_ast",
        skip_audit_names=("cli.py", "__main__.py", "_local_tokenizer_loader.py", "local_tokenizer.py", "pytest_helper.py", "_test_api_client.py"),
        skip_extract_subpaths=("tests/", "_test_api_client.py"),
    ),
}


def _smoke_test_staged_package(
    spec: PackageSpec,
    staged_pkg: Path,
    expected_ver: str,
    **probe_kwargs: Any,
) -> Tuple[bool, str, bool]:
    try:
        _static_audit_staged_package(spec, staged_pkg)
    except Exception as e:
        return False, f"Static audit failed: {e}", False

    swap_lock = _get_pkg_lock(_PKG_SWAP_LOCKS, spec.key)
    with swap_lock:
        prefix = spec.import_name + "."
        saved_modules = {
            k: v for k, v in sys.modules.items() if k == spec.import_name or k.startswith(prefix)
        }
        saved_meta_path = list(sys.meta_path)
        parent_attr_restore = None
        if "." in spec.import_name:
            p_name, c_attr = spec.import_name.rsplit(".", 1)
            p_mod = sys.modules.get(p_name)
            if p_mod is not None and hasattr(p_mod, c_attr):
                parent_attr_restore = (p_mod, c_attr, getattr(p_mod, c_attr))

        try:
            _clear_sys_modules_for_pkg(spec.import_name)
            sys.meta_path[:] = [
                f for f in sys.meta_path if not (isinstance(f, DiskPackageFinder) and f.pkg_name == spec.import_name)
            ]
            sys.meta_path.insert(0, DiskPackageFinder(spec.import_name, staged_pkg))

            tester = _SMOKE_TESTERS[spec.key]
            return tester(spec, staged_pkg, expected_ver, **probe_kwargs)
        except Exception as e:
            return False, f"Smoke-test failed: {type(e).__name__}: {e}", _is_transient_network_err(e)
        finally:
            _clear_sys_modules_for_pkg(spec.import_name)
            sys.modules.update(saved_modules)
            if parent_attr_restore is not None:
                p_mod, c_attr, orig_val = parent_attr_restore
                setattr(p_mod, c_attr, orig_val)
            sys.meta_path[:] = saved_meta_path


def _promote_staged_to_current(
    spec: PackageSpec,
    rt_root: Path,
    staging_dir: Path,
    version: str,
    sha256: str,
) -> Tuple[Path, bool]:
    """
    Move staging_dir -> current/ (or pending/ if current/ is locked by an active binary).
    Returns (pkg_dir, is_active_immediately).
    """
    cur_dir = rt_root / "current"
    bak_dir = rt_root / "backup"
    pending_dir = rt_root / "pending"
    meta_file = staging_dir / ".meta.json"
    meta_file.write_text(
        json.dumps(
            {
                "version": version,
                "sha256": sha256,
                "installed_at": time.time(),
                "validated": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    try:
        if bak_dir.exists():
            shutil.rmtree(bak_dir, ignore_errors=True)
        if cur_dir.exists():
            os.replace(str(cur_dir), str(bak_dir))
        os.replace(str(staging_dir), str(cur_dir))
        return _pkg_dir_inside_container(spec, cur_dir), True
    except PermissionError:
        if pending_dir.exists():
            shutil.rmtree(pending_dir, ignore_errors=True)
        os.replace(str(staging_dir), str(pending_dir))
        return _pkg_dir_inside_container(spec, pending_dir), False


def rollback_runtime_package(
    pkg_key: str,
    reason: str = "runtime_failure",
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
) -> Dict[str, Any]:
    spec = PACKAGE_SPECS[pkg_key]
    upd_lock = _get_pkg_lock(_PKG_UPDATE_LOCKS, pkg_key)
    with upd_lock:
        rt_root = get_pkg_runtime_root(pkg_key)
        state = _load_state(rt_root)
        cur_dir = rt_root / "current"
        bak_dir = rt_root / "backup"
        pending_dir = rt_root / "pending"

        if pending_dir.exists():
            shutil.rmtree(pending_dir, ignore_errors=True)

        faulty_ver = ""
        cur_pkg = _pkg_dir_inside_container(spec, cur_dir)
        if cur_pkg.is_dir():
            faulty_ver = read_package_version_from_dir(spec, cur_pkg)
        if not faulty_ver and (cur_dir / ".meta.json").is_file():
            try:
                faulty_ver = str(json.loads((cur_dir / ".meta.json").read_text(encoding="utf-8")).get("version") or "")
            except Exception:
                pass

        if faulty_ver:
            failed = state.setdefault("failed_versions", {})
            failed[faulty_ver] = {"reason": str(reason)[:240], "ts": time.time()}

        if cur_dir.exists():
            shutil.rmtree(cur_dir, ignore_errors=True)

        restored_ver = ""
        restored_source = "bundled_disk"
        bnd_dir = get_bundled_disk_pkg_dir(spec)
        bnd_ver = read_package_version_from_dir(spec, bnd_dir) if bnd_dir else "0.0.0"

        bak_pkg = _pkg_dir_inside_container(spec, bak_dir)
        if (bak_pkg / "__init__.py").is_file() and (bak_dir / ".meta.json").is_file():
            try:
                b_meta = json.loads((bak_dir / ".meta.json").read_text(encoding="utf-8"))
                b_ver = read_package_version_from_dir(spec, bak_pkg)
                if (
                    b_meta.get("validated")
                    and b_ver
                    and b_ver != faulty_ver
                    and not _is_version_failed(state, b_ver)
                    and parse_ver_tuple(b_ver) >= parse_ver_tuple(bnd_ver)
                ):
                    os.replace(str(bak_dir), str(cur_dir))
                    restored_ver = b_ver
                    restored_source = "backup_runtime"
            except Exception:
                pass

        if not restored_ver:
            if bak_dir.exists():
                shutil.rmtree(bak_dir, ignore_errors=True)
            restored_ver = bnd_ver

        state["active_version"] = restored_ver if restored_source == "backup_runtime" else ""
        _save_state(rt_root, state)

        best_dir, best_tag, best_ver = resolve_best_package_dir(pkg_key)
        activate_package_from_dir(pkg_key, best_dir)
        cb = on_activated or _PKG_CALLBACKS.get(pkg_key, {}).get("on_activated")
        if cb:
            try:
                cb(best_dir, best_ver)
            except Exception:
                pass

        mem = _STATE_MEM.setdefault(pkg_key, {})
        mem["last_result"] = "rolled_back"
        mem["last_error"] = reason
        return {
            "success": True,
            "package": pkg_key,
            "rolled_back_from": faulty_ver,
            "restored_source": best_tag,
            "restored_version": best_ver,
            "reason": reason,
        }


def check_and_update_package(
    pkg_key: str,
    force: bool = False,
    check_interval_sec: float = DEFAULT_CHECK_INTERVAL_SEC,
    can_hot_swap: Optional[Callable[[], bool]] = None,
    on_activated: Optional[Callable[[Optional[Path], str], None]] = None,
    **probe_kwargs: Any,
) -> Dict[str, Any]:
    spec = PACKAGE_SPECS[pkg_key]
    upd_lock = _get_pkg_lock(_PKG_UPDATE_LOCKS, pkg_key)
    mem = _STATE_MEM.setdefault(pkg_key, {})

    cbs = _PKG_CALLBACKS.get(pkg_key, {})
    eff_hot_swap = can_hot_swap or cbs.get("can_hot_swap")
    eff_on_activated = on_activated or cbs.get("on_activated")
    if "ssl_ctx" not in probe_kwargs and cbs.get("ssl_ctx") is not None and pkg_key == "edge_tts":
        probe_kwargs["ssl_ctx"] = cbs["ssl_ctx"]

    with upd_lock:
        rt_root = get_pkg_runtime_root(pkg_key)
        state = _load_state(rt_root)
        now = time.time()

        _, cur_source, cur_ver = resolve_best_package_dir(pkg_key)
        if not cur_ver:
            cur_ver = _get_loaded_version(spec)
            if not cur_ver and not getattr(sys, "frozen", False):
                try:
                    cur_ver = importlib.metadata.version(spec.pypi_name)
                except Exception:
                    pass
            if not cur_ver:
                try:
                    importlib.import_module(spec.import_name)
                    cur_ver = _get_loaded_version(spec) or "0.0.0"
                except Exception:
                    cur_ver = "0.0.0"

        last_check = float(state.get("last_check_ts") or 0.0)
        if not force and (now - last_check) < check_interval_sec:
            return {
                "success": True,
                "package": pkg_key,
                "status": "skipped_cooldown",
                "current_version": cur_ver,
                "source": cur_source,
                "latest_version": state.get("last_checked_version") or cur_ver,
                "updated": False,
            }

        try:
            pypi = _fetch_latest_pypi_pkg(spec)
        except Exception as net_err:
            mem["last_result"] = "network_error"
            mem["last_error"] = str(net_err)
            return {
                "success": False,
                "package": pkg_key,
                "status": "network_error",
                "current_version": cur_ver,
                "source": cur_source,
                "error": str(net_err),
                "updated": False,
            }

        state["last_check_ts"] = now
        if pypi.get("skip"):
            state["last_checked_version"] = pypi.get("version") or ""
            _save_state(rt_root, state)
            mem["last_result"] = pypi.get("reason", "skipped")
            mem["last_error"] = None
            return {
                "success": True,
                "package": pkg_key,
                "status": pypi.get("reason", "skipped"),
                "current_version": cur_ver,
                "latest_version": pypi.get("version") or cur_ver,
                "source": cur_source,
                "updated": False,
            }

        latest_ver = pypi["version"]
        state["last_checked_version"] = latest_ver

        if parse_ver_tuple(latest_ver) <= parse_ver_tuple(cur_ver):
            _save_state(rt_root, state)
            mem["last_result"] = "up_to_date"
            mem["last_error"] = None
            return {
                "success": True,
                "package": pkg_key,
                "status": "up_to_date",
                "current_version": cur_ver,
                "latest_version": latest_ver,
                "source": cur_source,
                "updated": False,
            }

        if not force and _is_version_failed(state, latest_ver, now=now):
            _save_state(rt_root, state)
            mem["last_result"] = "skipped_failed_version"
            return {
                "success": True,
                "package": pkg_key,
                "status": "skipped_failed_version",
                "current_version": cur_ver,
                "latest_version": latest_ver,
                "source": cur_source,
                "updated": False,
            }

        staging_dir = rt_root / f"_staging_{int(now)}_{latest_ver}"
        try:
            staged_pkg = _download_and_extract_wheel(
                spec=spec,
                wheel_url=pypi["wheel_url"],
                expected_sha256=pypi["sha256"],
                staging_dir=staging_dir,
                expected_ver=latest_ver,
            )
            passed, msg, is_net_issue = _smoke_test_staged_package(
                spec=spec,
                staged_pkg=staged_pkg,
                expected_ver=latest_ver,
                **probe_kwargs,
            )
            if not passed:
                if not is_net_issue:
                    state.setdefault("failed_versions", {})[latest_ver] = {
                        "reason": msg[:240],
                        "ts": time.time(),
                    }
                _save_state(rt_root, state)
                mem["last_result"] = "smoke_test_deferred" if is_net_issue else "smoke_test_rejected"
                mem["last_error"] = msg
                return {
                    "success": False,
                    "package": pkg_key,
                    "status": mem["last_result"],
                    "current_version": cur_ver,
                    "latest_version": latest_ver,
                    "error": msg,
                    "updated": False,
                }

            # Optional defer while active work is running (e.g. synthesis or ffmpeg render)
            if eff_hot_swap is not None and not eff_hot_swap():
                meta_file = staging_dir / ".meta.json"
                meta_file.write_text(
                    json.dumps(
                        {
                            "version": latest_ver,
                            "sha256": pypi["sha256"],
                            "installed_at": time.time(),
                            "validated": True,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                pending_dir = rt_root / "pending"
                if pending_dir.exists():
                    shutil.rmtree(pending_dir, ignore_errors=True)
                os.replace(str(staging_dir), str(pending_dir))
                _save_state(rt_root, state)
                mem["last_result"] = "staged_pending_idle"
                mem["last_error"] = None
                return {
                    "success": True,
                    "package": pkg_key,
                    "status": "staged_pending_idle",
                    "previous_version": cur_ver,
                    "current_version": cur_ver,
                    "pending_version": latest_ver,
                    "latest_version": latest_ver,
                    "source": cur_source,
                    "updated": False,
                    "pending_restart_or_idle": True,
                }

            new_pkg_dir, active_now = _promote_staged_to_current(
                spec=spec,
                rt_root=rt_root,
                staging_dir=staging_dir,
                version=latest_ver,
                sha256=pypi["sha256"],
            )
            if not active_now:
                _save_state(rt_root, state)
                mem["last_result"] = "staged_pending_restart"
                mem["last_error"] = None
                return {
                    "success": True,
                    "package": pkg_key,
                    "status": "staged_pending_restart",
                    "previous_version": cur_ver,
                    "current_version": cur_ver,
                    "pending_version": latest_ver,
                    "latest_version": latest_ver,
                    "source": cur_source,
                    "updated": False,
                    "pending_restart_or_idle": True,
                }

            state["active_version"] = latest_ver
            state.get("failed_versions", {}).pop(latest_ver, None)
            _save_state(rt_root, state)

            best_dir, best_tag, best_ver = resolve_best_package_dir(pkg_key)
            activate_package_from_dir(pkg_key, best_dir)
            if eff_on_activated:
                eff_on_activated(best_dir, best_ver)

            mem["last_result"] = f"updated_{best_ver}"
            mem["last_error"] = None
            return {
                "success": True,
                "package": pkg_key,
                "status": "updated",
                "previous_version": cur_ver,
                "current_version": best_ver,
                "latest_version": latest_ver,
                "source": best_tag,
                "active_dir": str(best_dir or new_pkg_dir),
                "smoke_message": msg,
                "updated": True,
            }
        except Exception as e:
            mem["last_result"] = "update_error"
            mem["last_error"] = str(e)
            _save_state(rt_root, state)
            return {
                "success": False,
                "package": pkg_key,
                "status": "update_error",
                "current_version": cur_ver,
                "latest_version": latest_ver,
                "error": str(e),
                "updated": False,
            }
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)


def get_package_status(pkg_key: str) -> Dict[str, Any]:
    spec = PACKAGE_SPECS[pkg_key]
    rt_root = get_pkg_runtime_root(pkg_key)
    state = _load_state(rt_root)
    best_dir, best_source, best_ver = resolve_best_package_dir(pkg_key)
    loaded_ver = _get_loaded_version(spec)
    mem = _STATE_MEM.get(pkg_key, {})
    return {
        "package": pkg_key,
        "pypi_name": spec.pypi_name,
        "runtime_root": str(rt_root),
        "active_source": best_source,
        "resolved_version": best_ver or loaded_ver,
        "loaded_version": loaded_ver or best_ver,
        "active_dir": str(best_dir) if best_dir else None,
        "pending_version": _read_pending_ver(spec, rt_root),
        "last_check_ts": state.get("last_check_ts", 0.0),
        "last_checked_version": state.get("last_checked_version", ""),
        "failed_versions": state.get("failed_versions", {}),
        "last_result": mem.get("last_result"),
        "last_error": mem.get("last_error"),
    }


def _read_pending_ver(spec: PackageSpec, rt_root: Path) -> str:
    mf = rt_root / "pending" / ".meta.json"
    if not mf.is_file():
        return ""
    try:
        return str(json.loads(mf.read_text(encoding="utf-8")).get("version") or "")
    except Exception:
        return ""


def get_all_runtime_status() -> Dict[str, Any]:
    packages = {k: get_package_status(k) for k in PACKAGE_SPECS}
    return {
        "runtime_root": str(get_runtime_root()),
        "packages": packages,
        "summary": {
            k: {
                "version": v["loaded_version"] or v["resolved_version"],
                "source": v["active_source"],
                "last_result": v["last_result"],
            }
            for k, v in packages.items()
        },
        "non_hot_swappable_note": "Binary C++ extensions (ctranslate2, curl_cffi, aiohttp) update cleanly via local pip or SN TOOL app updates.",
    }


def check_and_update_all_runtime_packages(
    force: bool = False,
    packages: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    targets = [k for k in (packages or PACKAGE_SPECS.keys()) if k in PACKAGE_SPECS]
    results: Dict[str, Any] = {}
    updated_pkgs: List[str] = []
    # Check certifi first so PyPI & TLS benefit immediately for subsequent checks
    ordered = (["certifi"] if "certifi" in targets else []) + [k for k in targets if k != "certifi"]
    for pkg_key in ordered:
        probe_kw: Dict[str, Any] = {"run_live_probe": True} if pkg_key == "edge_tts" else {}
        res = check_and_update_package(pkg_key, force=force, **probe_kw)
        results[pkg_key] = res
        if res.get("updated"):
            updated_pkgs.append(pkg_key)
    return {
        "success": True,
        "updated_packages": updated_pkgs,
        "results": results,
    }


def start_background_runtime_auto_updates(
    delay_sec: float = 4.0,
    on_cycle_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> None:
    global _BG_STARTED
    with _BG_LOCK:
        if _BG_STARTED:
            return
        _BG_STARTED = True

    def _worker():
        if delay_sec > 0:
            time.sleep(delay_sec)
        try:
            summary = check_and_update_all_runtime_packages(force=False)
            for pkg_key, res in (summary.get("results") or {}).items():
                if res.get("updated"):
                    print(
                        f"[Runtime Auto-Updater] Upgraded {pkg_key} {res.get('previous_version')} -> "
                        f"{res.get('current_version')} (SHA-256 verified & smoke-tested)."
                    )
            if on_cycle_done:
                try:
                    on_cycle_done(summary)
                except Exception:
                    pass
        except Exception as e:
            print(f"[Runtime Auto-Updater] Background check note: {e}")

    threading.Thread(target=_worker, name="RuntimeAutoUpdater", daemon=True).start()


def iter_runtime_sync_packages(include_binary_packages: bool = True):
    """
    Yield (import_name, rel_parts, allowed_exts, skip_dirs, pkg_root_dir, version_str)
    for packaging/local-sync scripts from a single canonical specification.
    """
    sync_entries = [
        ("edge_tts", ("edge_tts",), (".py",), (), False),
        ("certifi", ("certifi",), (".py", ".pem", ".typed"), (), False),
        ("yt_dlp", ("yt_dlp",), (".py", ".js"), (), False),
        ("faster_whisper", ("faster_whisper",), (".py", ".onnx", ".json"), (), False),
        ("imageio_ffmpeg", ("imageio_ffmpeg",), (".py", ".exe"), (), True),
        ("google.genai", ("google", "genai"), (".py", ".typed"), ("tests",), False),
        ("httpx2", ("httpx2",), (".py", ".typed"), (), False),
        ("httpcore2", ("httpcore2",), (".py", ".typed"), (), False),
        ("truststore", ("truststore",), (".py", ".typed"), (), False),
    ]
    for mod_name, rel_parts, exts, skip_dirs, has_bin in sync_entries:
        if has_bin and not include_binary_packages:
            continue
        try:
            mod = importlib.import_module(mod_name)
            pkg_dir = Path(mod.__file__).resolve().parent
            ver = str(getattr(mod, "__version__", "") or "")
            if not ver and mod_name == "yt_dlp":
                try:
                    ver = str(getattr(importlib.import_module("yt_dlp.version"), "__version__", "") or "")
                except Exception:
                    pass
            yield mod_name, rel_parts, exts, skip_dirs, pkg_dir, ver or "?"
        except Exception:
            continue
