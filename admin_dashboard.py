"""
👑 SN TOOL - LICENSE ADMIN CONTROL CENTER (PORT 8888)
Dedicated, standalone, isolated Admin Control Center.
Completely separated from the customer-facing Studio Tool (Port 8000).
"""
import sys
import os
import json
import time
import threading
import urllib.request
import webbrowser
from pathlib import Path
from flask import Flask, request, jsonify, send_file, send_from_directory

# Base directory
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
os.chdir(str(BASE_DIR))

# Safe stdout / stderr encoding
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from license_engine import (
    generate_license_key,
    verify_license_key,
    register_custom_key,
    revoke_license_key,
    unrevoke_license_key,
    delete_license_key_record,
    clear_all_admin_keys,
    get_revoked_keys,
    is_license_required,
    set_license_required,
    get_machine_hwid,
    calculate_key_live_status,
    sync_and_load_admin_history,
    sync_online_keys,
    extend_license_key,
    update_license_expiry,
    push_online_registry,
    push_online_registry_async,
    ADMIN_HISTORY_FILE,
    GENERATED_KEYS_LOG,
    CUSTOM_KEYS_FILE,
    REVOKED_KEYS_FILE,
    get_heartbeat_config,
    save_heartbeat_config,
    push_all_to_cloud_sheet,
    generate_server_lease_token,
    get_server_lease_status,
    clear_server_active_devices,
)

admin_app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="")
admin_app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

@admin_app.after_request
def add_no_cache_headers(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '-1'
    return response

@admin_app.route("/")
@admin_app.route("/admin")
def serve_admin_page():
    return send_from_directory(str(STATIC_DIR), "admin.html")

@admin_app.route("/api/license/status")
def admin_license_status():
    lease_info = get_server_lease_status()
    return jsonify({
        "success": True,
        "hwid": get_machine_hwid(),
        "require_license": is_license_required(),
        "lease_signing_ready": lease_info.get("signing_key_ready", False),
        "active_lease_keys": lease_info.get("active_lease_keys", 0),
        "active_lease_devices": lease_info.get("active_lease_devices", 0),
    })

@admin_app.route("/api/admin/keys", methods=["GET"])
def admin_keys_list():
    try:
        keys = sync_and_load_admin_history()
        return jsonify({"success": True, "keys": keys})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@admin_app.route("/api/admin/export-txt", methods=["GET"])
def admin_export_txt():
    if not GENERATED_KEYS_LOG.exists():
        GENERATED_KEYS_LOG.write_text("# SN STUDIO - Generated Keys Log\n", encoding="utf-8")
    return send_file(str(GENERATED_KEYS_LOG.resolve()), as_attachment=True, download_name="SN_STUDIO_Generated_Keys.txt")

def _get_json_body() -> dict:
    """Safely parse JSON request body without raising on malformed or empty payloads."""
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


def _parse_nonneg_int(raw_value, default: int = 0):
    """Parse non-negative integer inputs safely for license duration/day fields."""
    if raw_value in (None, ""):
        return default
    try:
        val = int(raw_value)
        return val if val >= 0 else None
    except (TypeError, ValueError):
        return None


@admin_app.route("/api/admin/generate-key", methods=["POST"])
def admin_generate_key():
    data = _get_json_body()
    client_name = str(data.get("client_name") or "").strip() or "Customer"
    duration_days = _parse_nonneg_int(data.get("duration_days"), default=0)
    if duration_days is None:
        return jsonify({"success": False, "error": "Invalid duration_days value"}), 400
    hwid = str(data.get("hwid") or "").strip() or None
    plan = str(data.get("plan") or "PRO").strip() or "PRO"
    custom_key = str(data.get("custom_key") or "").strip()

    if custom_key:
        record = register_custom_key(custom_key, client_name=client_name, duration_days=duration_days, hwid=hwid, plan=plan)
    else:
        record = generate_license_key(client_name=client_name, duration_days=duration_days, hwid=hwid, plan=plan)

    # Immediately push to GitHub registry so remote users can verify instantly
    try:
        push_online_registry_async()
    except Exception:
        pass

    enriched = calculate_key_live_status(record)
    return jsonify({"success": True, "key_record": enriched})

@admin_app.route("/api/admin/custom-key", methods=["POST"])
def admin_custom_key():
    data = _get_json_body()
    custom_key = str(data.get("custom_key") or "").strip()
    if not custom_key:
        return jsonify({"success": False, "error": "Please enter Custom Key"}), 400
    client_name = str(data.get("client_name") or "").strip() or "Customer"
    duration_days = _parse_nonneg_int(data.get("duration_days"), default=0)
    if duration_days is None:
        return jsonify({"success": False, "error": "Invalid duration_days value"}), 400
    hwid = str(data.get("hwid") or "").strip() or None
    plan = str(data.get("plan") or "CUSTOM").strip() or "CUSTOM"
    rec = register_custom_key(custom_key, client_name, duration_days, hwid, plan)
    try:
        push_online_registry_async()
    except Exception:
        pass
    enriched = calculate_key_live_status(rec)
    return jsonify({"success": True, "key_record": enriched})

@admin_app.route("/api/admin/license-config", methods=["GET", "POST"])
def admin_license_config():
    if request.method == "POST":
        data = _get_json_body()
        req = bool(data.get("require_license", True))
        set_license_required(req)
        return jsonify({"success": True, "require_license": req})
    return jsonify({"success": True, "require_license": is_license_required()})

@admin_app.route("/api/admin/revoke-key", methods=["POST"])
def admin_revoke_key():
    data = _get_json_body()
    key = str(data.get("license_key") or "").strip()
    reason = str(data.get("reason") or "Admin manual revoke")
    if not key:
        return jsonify({"success": False, "error": "Please enter Key"}), 400
    ok, msg = revoke_license_key(key, reason)
    return jsonify({"success": ok, "message": msg})

@admin_app.route("/api/admin/unrevoke-key", methods=["POST"])
def admin_unrevoke_key():
    data = _get_json_body()
    key = str(data.get("license_key") or "").strip()
    if not key:
        return jsonify({"success": False, "error": "Please enter Key"}), 400
    ok, msg = unrevoke_license_key(key)
    return jsonify({"success": ok, "message": msg})

@admin_app.route("/api/admin/delete-key", methods=["POST"])
def admin_delete_key():
    data = _get_json_body()
    key = str(data.get("license_key") or "").strip()
    if not key:
        return jsonify({"success": False, "error": "Please enter Key"}), 400
    ok, msg = delete_license_key_record(key)
    return jsonify({"success": ok, "message": msg})

@admin_app.route("/api/admin/clear-all-keys", methods=["POST"])
def admin_clear_all_keys():
    try:
        ok, msg = clear_all_admin_keys()
        return jsonify({"success": ok, "message": msg})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

def _handle_expiry_update_request(default_mode: str = "add"):
    """Shared handler for extending, reducing, or setting exact license expiration."""
    data = _get_json_body()
    key = str(data.get("license_key", "")).strip()
    if not key:
        return jsonify({"success": False, "error": "Please enter License Key"}), 400

    mode = str(data.get("mode") or default_mode).strip().lower()
    raw_days = data.get("days", data.get("additional_days", 0))
    try:
        days = int(raw_days) if raw_days not in (None, "") else 0
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Invalid days value"}), 400

    exact_date = data.get("exact_date")
    plan = data.get("plan")
    auto_push = bool(data.get("auto_push", True))

    if mode == "add" and "mode" not in data:
        ok, msg, enriched = extend_license_key(key, additional_days=days, plan=plan)
    else:
        ok, msg, enriched = update_license_expiry(
            key, mode=mode, days=days, exact_date=exact_date, plan=plan
        )

    cloud_synced = False
    cloud_message = ""
    if ok and auto_push:
        cloud_synced, cloud_message = push_online_registry(wait=True)

    return jsonify({
        "success": ok,
        "message": msg,
        "key_record": enriched,
        "cloud_synced": cloud_synced,
        "cloud_message": cloud_message,
    })


@admin_app.route("/api/admin/extend-key", methods=["POST"])
def admin_extend_key():
    return _handle_expiry_update_request(default_mode="add")


@admin_app.route("/api/admin/update-expiry", methods=["POST"])
def admin_update_expiry():
    return _handle_expiry_update_request(default_mode="set_days")

@admin_app.route("/api/admin/sync-online", methods=["POST", "GET"])
def admin_sync_online():
    try:
        keys = sync_online_keys()
        return jsonify({
            "success": True,
            "message": f"Successfully synced {len(keys)} keys to Online Registry!",
            "count": len(keys)
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@admin_app.route("/api/admin/heartbeat-config", methods=["GET", "POST"])
def admin_heartbeat_config():
    if request.method == "POST":
        data = _get_json_body()
        cfg = {
            "enabled": bool(data.get("enabled", True)),
            "webhook_url": str(data.get("webhook_url", "")).strip()
        }
        ok = save_heartbeat_config(cfg)
        return jsonify({"success": ok, "config": cfg})
    return jsonify({"success": True, "config": get_heartbeat_config()})


@admin_app.route("/api/admin/test-heartbeat", methods=["POST"])
def admin_test_heartbeat():
    data = _get_json_body()
    url = str(data.get("webhook_url", "")).strip()
    if not url:
        cfg = get_heartbeat_config()
        url = cfg.get("webhook_url", "").strip()
    if not url:
        return jsonify({"success": False, "error": "No Webhook URL configured"}), 400

    try:
        import urllib.request
        delimiter = "&" if "?" in url else "?"
        req_url = f"{url}{delimiter}action=ping"
        req = urllib.request.Request(req_url, headers={"User-Agent": "SN_TOOL_Admin_Test/2.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read().decode("utf-8")
            return jsonify({
                "success": True,
                "message": "Successfully reached Cloud Webhook endpoint!",
                "raw_response": raw[:200]
            })
    except Exception as e:
        return jsonify({"success": False, "error": f"Connection test failed: {e}"}), 500



@admin_app.route("/api/admin/cloud-sync-push", methods=["POST"])
def admin_cloud_sync_push():
    ok, msg, count = push_all_to_cloud_sheet()
    return jsonify({"success": ok, "message": msg, "count": count})


@admin_app.route("/api/admin/cloud-sync-pull", methods=["POST"])
def admin_cloud_sync_pull():
    records = sync_and_load_admin_history()
    return jsonify({
        "success": True,
        "message": f"Successfully synchronized {len(records)} records from Cloud Sheet!",
        "count": len(records),
        "records": records
    })

ADMIN_PORT = 8888
ADMIN_URL = f"http://127.0.0.1:{ADMIN_PORT}/admin"

def is_admin_server_running() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{ADMIN_PORT}/api/license/status", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False

def open_browser_when_ready():
    for _ in range(30):
        if is_admin_server_running():
            print(f"\n[OK] Admin Dashboard is ready! Opening browser: {ADMIN_URL}")
            try:
                webbrowser.open(ADMIN_URL)
            except Exception:
                pass
            return
        time.sleep(0.2)
    try:
        webbrowser.open(ADMIN_URL)
    except Exception:
        pass

def main():
    print("=" * 68)
    print(" 👑 SN TOOL - LICENSE ADMIN CONTROL CENTER (ISOLATED)")
    print(f" 🌐 Dedicated Admin Address: {ADMIN_URL}")
    print(" 🛡️  Port: 8888 (Dedicated Admin Control Center - Isolated from Port 8000)")
    print("=" * 68)

    if is_admin_server_running():
        print(f"[OK] Admin Server is already running on Port {ADMIN_PORT}.")
        print(f"[OK] Opening browser: {ADMIN_URL}")
        webbrowser.open(ADMIN_URL)
        return

    threading.Thread(target=open_browser_when_ready, daemon=True).start()

    import logging
    log = logging.getLogger('werkzeug')
    log.setLevel(logging.ERROR)
    print(f"[OK] Admin Server started on http://127.0.0.1:{ADMIN_PORT}")
    print("👉 Admin Dashboard is ready for key management! (Press Ctrl+C to stop)")
    try:
        admin_app.run(host="127.0.0.1", port=ADMIN_PORT, debug=False, use_reloader=False)
    except KeyboardInterrupt:
        print("\nAdmin Server stopped.")

@admin_app.route("/api/admin/lease-status", methods=["GET"])
def admin_lease_status():
    key = str(request.args.get("license_key") or "").strip().upper() or None
    info = get_server_lease_status(license_key=key)
    return jsonify({"success": True, **info})


@admin_app.route("/api/admin/lease-release", methods=["POST"])
def admin_lease_release():
    data = _get_json_body()
    key = str(data.get("license_key") or "").strip().upper() or None
    cleared = clear_server_active_devices(license_key=key)
    scope = f"Key {key}" if key else "all keys"
    return jsonify({
        "success": True,
        "cleared_devices": cleared,
        "message": f"Released {cleared} active device lock(s) for {scope}.",
    })


@admin_app.route("/api/server/authorize-lease", methods=["POST"])
def server_authorize_lease():
    data = _get_json_body()
    key = str(data.get("license_key") or "").strip().upper()
    hwid = str(data.get("hwid") or "").strip().upper()
    plan = str(data.get("plan") or "PRO").strip() or "PRO"

    if not key or not hwid:
        return jsonify({"success": False, "error": "Missing license_key or hwid"}), 400

    revoked_set = {str(k).strip().upper() for k in (get_revoked_keys() or [])}
    if key in revoked_set:
        return jsonify({"success": False, "error": "License key revoked by administrator"}), 403

    is_valid, msg, rec = verify_license_key(key, hwid)
    if not is_valid:
        return jsonify({"success": False, "error": msg}), 403

    resolved_plan = str((rec or {}).get("plan") or plan).strip() or "PRO"
    res = generate_server_lease_token(key, hwid, plan=resolved_plan)
    if not res.get("success"):
        err_msg = str(res.get("error") or "Lease authorization failed")
        err_lower = err_msg.lower()
        if "rate limit" in err_lower:
            status_code = 429
        elif "private key" in err_lower or "signing failure" in err_lower:
            status_code = 503
        else:
            status_code = 403
        return jsonify(res), status_code
    return jsonify(res)

if __name__ == "__main__":
    main()

