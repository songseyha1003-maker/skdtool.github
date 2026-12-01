"""
Build and Package Official SN TOOL v2.0.6 Portable Distribution
Directly creates standalone, ready-for-sale SN_TOOL_Portable.zip (v2.0.6)
and synchronizes READY_FOR_GOOGLE_DRIVE.
"""

import os
import sys
import json
import shutil
import zipfile
import py_compile
from pathlib import Path

def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    print("=" * 70)
    print("  🚀 BUILDING OFFICIAL SN TOOL v2.0.6 PORTABLE RELEASE")
    print("=" * 70)

    src_sn_tool = Path(r"D:\Sal\SN_TOOL")
    installed_d = Path(r"D:\SN_TOOL")
    dist_dirs = [
        Path(r"D:\Sal\SN\dist"),
        Path(r"D:\Sal\SN_TOOL\dist")
    ]

    # Verify source exists
    if not installed_d.exists():
        print(f"[-] Error: {installed_d} not found!")
        return

    # 1. Update/compile any fresh Python modules from src_sn_tool to D:\SN_TOOL
    py_modules = [
        "server.py", "desktop_app.py", "downloader.py", "pipeline.py",
        "batch_engine.py", "video_processor.py", "audio_processor.py",
        "translator.py", "tts_engine.py", "tts_auto_updater.py", "runtime_auto_updater.py", "stt_engine.py", "vocal_remover.py",
        "license_engine.py", "hongguo_service.py", "hongguo_db.py",
        "shortmax_service.py", "reelshort_service.py", "recap_engine.py",
        "series_memory.py", "subtitle_styler.py", "translate_video.py",
        "run_studio.py", "update.py", "nisay_transcribe.py", "nisay_translate.py"
    ]

    print("[*] Synchronizing latest v2.0.5 Python modules to D:\\SN_TOOL...")
    for mod in py_modules:
        src_m = src_sn_tool / mod
        if src_m.exists():
            dst_m = installed_d / mod
            shutil.copy2(src_m, dst_m)
            # also copy to _internal and compile
            dst_int = installed_d / "_internal" / mod
            shutil.copy2(src_m, dst_int)
            try:
                pyc_dest = installed_d / "_internal" / f"{src_m.stem}.pyc"
                py_compile.compile(str(src_m), cfile=str(pyc_dest), doraise=True)
            except Exception:
                pass

    # Synchronize all runtime pure-Python & data packages cleanly into _internal/
    try:
        from runtime_auto_updater import iter_runtime_sync_packages
        for _mod_name, _rel_parts, _exts, _skip_dirs, _pkg_dir, _ in iter_runtime_sync_packages(include_binary_packages=True):
            _dst = installed_d / "_internal"
            _dst = _dst.joinpath(*_rel_parts)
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
    except Exception:
        pass

    # Ensure version.json is synced
    vjson_src = src_sn_tool / "version.json"
    shutil.copy2(vjson_src, installed_d / "version.json")
    if (installed_d / "_internal").exists():
        shutil.copy2(vjson_src, installed_d / "_internal" / "version.json")

    # Launchers & helper batch files to include for clients
    client_launchers = [
        "START_SN_TOOL.bat",
        "SN_TOOL.bat",
        "1_CLICK_CLIENT_UPDATER.bat",
        "CREATE_DESKTOP_SHORTCUT.bat",
        "icon.ico",
        "version.json",
        "custom_keys.json",
        "license_config.json",
        "create_shortcut.ps1"
    ]

    for fname in client_launchers:
        s_file = src_sn_tool / fname
        if s_file.exists():
            shutil.copy2(s_file, installed_d / fname)

    # Also sync static UI, safe data manifests/configs, and client updater scripts to D:\SN_TOOL
    print("[*] Synchronizing static UI, cloud configs, and scripts to D:\\SN_TOOL...")
    for dst_static in [installed_d / "static", installed_d / "_internal" / "static"]:
        if dst_static.exists():
            shutil.rmtree(dst_static, ignore_errors=True)
        shutil.copytree(src_sn_tool / "static", dst_static, dirs_exist_ok=True)

    sync_data_files = [
        "cloud_manifest.json", "update_config.json", "story_config.json",
        "drama_dictionary.json", "hongguo_db.py", "shortmax_all_dramas.json",
        "reelshort_all_dramas.json", "ai_dramas_streams.json",
        "license_keys_online.json", "revoked_keys.json"
    ]
    for data_dir in [installed_d / "data", installed_d / "_internal" / "data"]:
        data_dir.mkdir(parents=True, exist_ok=True)
        for df in sync_data_files:
            src_df = src_sn_tool / "data" / df
            if src_df.exists():
                shutil.copy2(src_df, data_dir / df)

    for scripts_dir in [installed_d / "scripts", installed_d / "_internal" / "scripts"]:
        scripts_dir.mkdir(parents=True, exist_ok=True)
        for sf in ["client_updater.ps1", "create_shortcut.ps1", "hg_cli_runner.py", "update_client.py"]:
            src_sf = src_sn_tool / "scripts" / sf
            if src_sf.exists():
                shutil.copy2(src_sf, scripts_dir / sf)

    # 2. Package standalone zip directly from D:\SN_TOOL
    for dist_dir in dist_dirs:
        dist_dir.mkdir(parents=True, exist_ok=True)
        gdrive_dir = dist_dir / "READY_FOR_GOOGLE_DRIVE"
        gdrive_dir.mkdir(parents=True, exist_ok=True)

        target_zip = dist_dir / "SN_TOOL_Portable.zip"
        temp_zip = dist_dir / "SN_TOOL_Portable.tmp.zip"

        print(f"\n[*] Packaging standalone portable zip: {target_zip}...")
        if temp_zip.exists():
            temp_zip.unlink(missing_ok=True)

        # Files and directories to EXCLUDE from client portable distribution:
        EXCLUDE_EXACT = {
            "license.key",
            "admin_key_history.json",
            "ADMIN_KEY_GENERATOR.py",
            "ADMIN_KEY_GENERATOR_LAUNCHER.bat",
            "START_ADMIN_KEY_GENERATOR.bat",
            "admin_dashboard.py",
            "generated_keys_log.txt",
            "unins000.dat",
            "unins000.exe",
            "SN_TOOL_UPDATE.zip",
            "admin_private_key.pem",
            ".sys_anchor",
            "deleted_keys.json",
            "security_audit.log",
            "google_apps_script_v2.js"
        }

        EXCLUDE_DIRS = {"cache", "logs", "projects", "uploads", "exports", "series_bibles", "tts_runtime", "runtime_packages", "__pycache__", ".git", "scratch"}

        file_count = 0
        with zipfile.ZipFile(temp_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=4) as zf:
            for root, dirs, files in os.walk(installed_d):
                # Filter out excluded directories in-place
                dirs[:] = [d for d in dirs if d.lower() not in EXCLUDE_DIRS]

                rel_root = Path(root).relative_to(installed_d)
                # Skip any root within excluded dirs
                if any(p.lower() in EXCLUDE_DIRS for p in rel_root.parts):
                    continue

                for f in files:
                    if f in EXCLUDE_EXACT or f.lower() in EXCLUDE_EXACT:
                        continue
                    if f.endswith(('.tmp', '.log', '.bak')):
                        if f != "SN_TOOL.exe.bak":  # Keep SN_TOOL.exe.bak as defender auto-heal
                            continue

                    full_path = Path(root) / f
                    rel_path = full_path.relative_to(installed_d)
                    archive_name = f"SN_TOOL/{str(rel_path).replace(chr(92), '/')}"
                    if f == "ai_provider_config.json":
                        try:
                            with open(full_path, "r", encoding="utf-8") as jf:
                                cfg = json.load(jf)
                            cfg["gemini_api_key"] = ""
                            cfg["keys"] = []
                            cfg["keys_raw"] = ""
                            zf.writestr(archive_name, json.dumps(cfg, indent=2, ensure_ascii=False).encode("utf-8"))
                            file_count += 1
                            continue
                        except Exception:
                            pass
                    zf.write(full_path, archive_name)
                    file_count += 1

        if target_zip.exists():
            target_zip.unlink(missing_ok=True)
        temp_zip.rename(target_zip)

        size_mb = target_zip.stat().st_size / (1024 * 1024)
        print(f"[OK] Successfully built {target_zip.name} ({size_mb:.2f} MB, {file_count} files)")

        # Copy to READY_FOR_GOOGLE_DRIVE
        print(f"[*] Copying to READY_FOR_GOOGLE_DRIVE ({gdrive_dir})...")
        shutil.copy2(target_zip, gdrive_dir / "SN_TOOL_Portable.zip")

        # Copy companion update and manifest files to READY_FOR_GOOGLE_DRIVE
        for item in ["1_CLICK_CLIENT_UPDATER.bat", "version.json"]:
            if (src_sn_tool / item).exists():
                shutil.copy2(src_sn_tool / item, gdrive_dir / item)

        if (src_sn_tool / "data" / "cloud_manifest.json").exists():
            shutil.copy2(src_sn_tool / "data" / "cloud_manifest.json", gdrive_dir / "cloud_manifest.json")

        if (src_sn_tool / "SN_TOOL_UPDATE.zip").exists():
            shutil.copy2(src_sn_tool / "SN_TOOL_UPDATE.zip", gdrive_dir / "SN_TOOL_UPDATE.zip")

        # Archive or isolate old obsolete setup exe if it exists
        old_setup = gdrive_dir / "SN_TOOL_Setup.exe"
        if old_setup.exists():
            archive_folder = gdrive_dir / "old_archive_v1"
            archive_folder.mkdir(exist_ok=True)
            shutil.move(str(old_setup), str(archive_folder / "SN_TOOL_Setup_v1.1.6_obsolete.exe"))
            print(f"[!] Archived obsolete 10/22/2026 setup into {archive_folder.name}/")

    print("\n" + "=" * 70)
    print("  🎉 ALL v2.0.6 RELEASES PACKAGED & READY FOR GOOGLE DRIVE 100%!")
    print("=" * 70)

if __name__ == "__main__":
    main()

