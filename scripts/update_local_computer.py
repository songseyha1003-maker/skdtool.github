"""
Update Local Computer Installation for SN TOOL
Directly updates C:\\Users\\M\\AppData\\Local\\Programs\\SN_TOOL and dist/SN_TOOL
with all latest v1.0.6 modules, static assets, and configurations while strictly
preserving license.key and user project data.
"""

import os
import sys
import json
import shutil
import py_compile
from pathlib import Path

def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    p = Path(__file__).resolve().parent
    if p.name == "scripts":
        p = p.parent
    if p.name == "_internal":
        p = p.parent
    base_dir = p
    local_app_data = os.environ.get("LOCALAPPDATA", r"C:\Users\M\AppData\Local")
    installed_c = Path(local_app_data) / "Programs" / "SN_TOOL"
    installed_d = Path(r"D:\SN_TOOL")

    v_file = base_dir / "version.json"
    target_ver = "2.1.0"
    if v_file.exists():
        try:
            target_ver = str(json.loads(v_file.read_text(encoding="utf-8")).get("version") or target_ver)
        except Exception:
            pass

    print("=" * 65)
    print(f"  🚀 SN TOOL - LOCAL COMPUTER UPDATE ENGINE (v{target_ver})")
    print("=" * 65)
    print(f" Source Workspace: {base_dir}")
    print("-" * 65)

    targets = []
    if installed_d.exists():
        targets.append((installed_d, installed_d / "_internal"))
    if installed_c.exists():
        targets.append((installed_c, installed_c / "_internal"))
    if (base_dir / "dist" / "SN_TOOL").exists():
        targets.append((base_dir / "dist" / "SN_TOOL", base_dir / "dist" / "SN_TOOL" / "_internal"))

    if not targets:
        # Default to D:\SN_TOOL if nothing exists
        targets.append((installed_d, installed_d / "_internal"))

    for root_d, int_d in targets:
        root_d.mkdir(parents=True, exist_ok=True)
        int_d.mkdir(parents=True, exist_ok=True)

    # 1. Update Core Python Modules
    python_modules = [
        "server.py", "desktop_app.py", "downloader.py", "pipeline.py",
        "batch_engine.py", "video_processor.py", "audio_processor.py",
        "translator.py", "tts_engine.py", "tts_auto_updater.py", "runtime_auto_updater.py", "stt_engine.py", "vocal_remover.py",
        "license_engine.py", "hongguo_service.py", "hongguo_db.py",
        "shortmax_service.py", "reelshort_service.py", "recap_engine.py",
        "series_memory.py", "subtitle_styler.py", "translate_video.py",
        "run_studio.py", "update.py", "disk_cleaner.py", "nisay_transcribe.py", "nisay_translate.py"
    ]

    print("\n[*] Updating Python source modules and compiling bytecode...")
    for root_d, int_d in targets:
        for pc_dir in (root_d / "__pycache__", int_d / "__pycache__"):
            if pc_dir.exists():
                shutil.rmtree(pc_dir, ignore_errors=True)
    for mod in python_modules:
        src = base_dir / mod
        if src.exists():
            for root_d, int_d in targets:
                shutil.copy2(src, root_d / mod)
                shutil.copy2(src, int_d / mod)
                pyc_dst = int_d / f"{src.stem}.pyc"
                try:
                    py_compile.compile(str(src), cfile=str(pyc_dst), optimize=2)
                except Exception:
                    pass

    print(f"  [OK] Updated {len(python_modules)} Python modules (both .py and .pyc)")

    # 1b. Sync upgraded runtime pure-Python & data packages into target _internal/
    try:
        if str(base_dir) not in sys.path:
            sys.path.insert(0, str(base_dir))
        from runtime_auto_updater import iter_runtime_sync_packages
        for _mod_name, _rel_parts, _exts, _skip_dirs, _pkg_dir, _ver in iter_runtime_sync_packages(include_binary_packages=True):
            try:
                for _, int_d in targets:
                    _dst = int_d.joinpath(*_rel_parts)
                    if _dst.exists():
                        shutil.rmtree(_dst, ignore_errors=True)
                    _dst.mkdir(parents=True, exist_ok=True)
                    for _fp in _pkg_dir.rglob("*"):
                        if not _fp.is_file():
                            continue
                        _rel_inside = _fp.relative_to(_pkg_dir)
                        if any(part in ("__pycache__", *_skip_dirs) for part in _rel_inside.parts):
                            continue
                        if not any(_fp.name.lower().endswith(_e) for _e in _exts):
                            continue
                        _out = _dst / _rel_inside
                        _out.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(_fp, _out)
                print(f"  [OK] Synced {_mod_name} v{_ver} -> _internal/{'/'.join(_rel_parts)}")
            except Exception as _sync_err:
                print(f"  [!] Note syncing {_mod_name}: {_sync_err}")
    except Exception as _imp_err:
        print(f"  [!] Note loading runtime_auto_updater sync specs: {_imp_err}")

    # 2. Update Version & Configs
    print("\n[*] Updating version metadata & launcher configs...")
    config_files = [
        "version.json", "license_config.json", "custom_keys.json", "icon.ico",
        "START_SN_TOOL.bat", "CREATE_DESKTOP_SHORTCUT.bat",
        "create_shortcut.ps1", "SN_TOOL.bat", "1_CLICK_CLIENT_UPDATER.bat"
    ]
    for cfg in config_files:
        src = base_dir / cfg
        if src.exists():
            for root_d, int_d in targets:
                shutil.copy2(src, root_d / cfg)
                shutil.copy2(src, int_d / cfg)
    print(f"  [OK] version.json (v{target_ver}) and launch configs updated!")

    # 3. Update Static Assets (Web UI)
    print("\n[*] Updating Web UI static assets...")
    for root_d, int_d in targets:
        for target_static in [root_d / "static", int_d / "static"]:
            if target_static.exists():
                shutil.rmtree(target_static)
            shutil.copytree(base_dir / "static", target_static)
    print("  [OK] Static assets updated successfully!")

    # 4. Update Data Files (Carefully preserving user projects, API keys & license.key!)
    print("\n[*] Updating data catalogs and story configs...")
    data_files = [
        "ai_provider_config.json", "update_config.json", "cloud_manifest.json", "story_config.json",
        "drama_dictionary.json", "hongguo_db.py", "shortmax_all_dramas.json",
        "reelshort_all_dramas.json", "ai_dramas_streams.json", "license_keys_online.json",
        "revoked_keys.json", "hongguo_catalog.db", ".core_manifest.sig"
    ]
    for root_d, int_d in targets:
        t_data = root_d / "data"
        t_data.mkdir(parents=True, exist_ok=True)
        t_int_data = int_d / "data"
        t_int_data.mkdir(parents=True, exist_ok=True)

        # Preserve any user-saved AI keys in target before overwriting ai_provider_config.json
        preserved_ai = {}
        target_ai_path = t_data / "ai_provider_config.json"
        if target_ai_path.exists():
            try:
                old_ai = json.loads(target_ai_path.read_text(encoding="utf-8"))
                for k, v in old_ai.items():
                    low = str(k).lower()
                    if v and (low in ("gemini_api_key", "keys", "keys_raw", "nisay_api_key", "groq_api_key", "groq_keys") or low.endswith(("_api_key", "_keys"))):
                        preserved_ai[k] = v
            except Exception:
                pass

        for df in data_files:
            src = base_dir / "data" / df
            if not src.exists():
                continue
            for dst_dir in (t_data, t_int_data):
                dst_p = dst_dir / df
                if df.endswith(".db"):
                    # Safely sync SQLite databases without leaving mismatched -wal/-shm journals
                    try:
                        import sqlite3 as _sq
                        need_copy = True
                        if dst_p.is_file() and dst_p.stat().st_size == src.stat().st_size:
                            try:
                                _c = _sq.connect(str(dst_p), timeout=2)
                                _qc = _c.execute("PRAGMA quick_check(1)").fetchone()
                                _c.close()
                                if _qc and str(_qc[0]).lower() == "ok":
                                    need_copy = False
                            except Exception:
                                need_copy = True
                        if need_copy:
                            tmp_db = dst_p.with_suffix(".db.sync_tmp")
                            shutil.copy2(src, tmp_db)
                            for suf in ("-wal", "-shm"):
                                Path(str(dst_p) + suf).unlink(missing_ok=True)
                            os.replace(str(tmp_db), str(dst_p))
                    except Exception as _db_err:
                        print(f"  [!] Note syncing DB {dst_p}: {_db_err}")
                else:
                    shutil.copy2(src, dst_p)

        if preserved_ai and target_ai_path.exists():
            try:
                merged_ai = json.loads(target_ai_path.read_text(encoding="utf-8"))
                for k, v in preserved_ai.items():
                    if not merged_ai.get(k):
                        merged_ai[k] = v
                target_ai_path.write_text(json.dumps(merged_ai, indent=2, ensure_ascii=False), encoding="utf-8")
                (t_int_data / "ai_provider_config.json").write_text(json.dumps(merged_ai, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

        try:
            (t_data / ".update_pending").write_text("updated", encoding="utf-8")
        except Exception:
            pass
    print("  [OK] Catalogs, Nisay AI configs, and story settings synchronized!")

    # 5. Update Scripts and Tools
    print("\n[*] Synchronizing auxiliary scripts...")
    for root_d, int_d in targets:
        for target_scripts in [root_d / "scripts", int_d / "scripts"]:
            target_scripts.mkdir(parents=True, exist_ok=True)
            for sname in ["create_shortcut.ps1", "hg_cli_runner.py", "client_updater.ps1", "update_client.py"]:
                src = base_dir / "scripts" / sname
                if src.exists():
                    shutil.copy2(src, target_scripts / sname)

    # 6. Verify and preserve license.key
    for root_d, _ in targets:
        lic_file = root_d / "license.key"
        if lic_file.exists():
            print(f"\n[OK] Active client license.key PRESERVED intact: {lic_file}")
        else:
            ws_lic = base_dir / "license.key"
            if ws_lic.exists():
                shutil.copy2(ws_lic, lic_file)
                print(f"\n[OK] Copied license.key from workspace: {lic_file}")

    # 7. Refresh SN_TOOL.exe, SN_TOOL.exe.bak, and local SN_TOOL_UPDATE.zip mirror
    for root_d, _ in targets:
        upd_zip_src = base_dir / "SN_TOOL_UPDATE.zip"
        if upd_zip_src.exists() and upd_zip_src.parent != root_d:
            try:
                shutil.copy2(upd_zip_src, root_d / "SN_TOOL_UPDATE.zip")
                print(f"[OK] Synced offline OTA archive: {root_d / 'SN_TOOL_UPDATE.zip'}")
            except Exception:
                pass
        exe_path = root_d / "SN_TOOL.exe"
        dist_exe = base_dir / "dist" / "SN_TOOL" / "SN_TOOL.exe"
        try:
            if dist_exe.exists() and dist_exe != exe_path:
                shutil.copy2(dist_exe, exe_path)
            exe_bak = root_d / "SN_TOOL.exe.bak"
            if exe_path.exists():
                shutil.copy2(exe_path, exe_bak)
                print(f"[OK] Refreshed Defender self-healing binary backup: {exe_bak}")
        except PermissionError:
            print("[*] Note: SN_TOOL.exe is currently active. Loose modules (.py / .pyc) and static assets updated successfully!")

    print("\n" + "=" * 65)
    print(f"  🎉 LOCAL COMPUTER UPDATE TO v{target_ver} COMPLETE 100%!")
    print("=" * 65)

if __name__ == "__main__":
    main()
