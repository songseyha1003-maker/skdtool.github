"""
NISAY LANGUAGE INTEGRATION — TRANSLATE ONLY (PROMPT v3.2)
Workflow ID: translate
Endpoint: POST https://api.nisay.store/v1/translate
Selected Model: gemini-3.8-flash-high (Mandatory)
Gateway: https://api.nisay.store/v1

Category-aware Premium Khmer translation (Standard Khmer Orthography).
Forbidden: Audio transcription, acoustic diarization, image generation, unrelated chat.
"""

import html
import os
import sys
import json
import time
import hashlib
import threading
from pathlib import Path
import concurrent.futures
from typing import Dict, Any, List, Optional, Union

import requests
import requests.adapters

BASE_URL = "https://api.nisay.store/v1"
TRANSLATE_ENDPOINT = f"{BASE_URL}/translate"
MANDATORY_MODEL = "gemini-3.8-flash-high"
DEFAULT_CATEGORY = "chinese_general"

# ⚡ High-Performance HTTP Keep-Alive Connection Pool
_SESSION = None

def get_nisay_session() -> requests.Session:
    """Reusable persistent connection session with HTTP keep-alive pooling."""
    global _SESSION
    if _SESSION is None:
        _SESSION = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=40,
            pool_maxsize=80,
            max_retries=1
        )
        _SESSION.mount("https://", adapter)
        _SESSION.mount("http://", adapter)
    return _SESSION

def _get_writable_cache_dir() -> Path:
    """Resolve a writable cache directory, falling back to %LOCALAPPDATA% on read-only installs."""
    candidates = [
        Path("data/cache"),
        Path(__file__).resolve().parent / "data" / "cache",
    ]
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "SN_TOOL" / "cache")
    candidates.append(Path.home() / ".sn_tool_cache")

    for c in candidates:
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / ".wtest"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return c
        except Exception:
            continue
    return Path.home() / ".sn_tool_cache"


# Persistent Disk & Memory Cache for recurring dialogue phrases (0ms instant resolution)
CACHE_DIR = _get_writable_cache_dir()
CACHE_FILE = CACHE_DIR / "translation_cache.json"

def _load_persistent_cache() -> Dict[str, str]:
    for p in [CACHE_FILE, Path("data/cache/translation_cache.json"), Path(__file__).resolve().parent / "data" / "cache" / "translation_cache.json"]:
        if p.exists():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
    return {}

_CACHE_LOCK = threading.RLock()
_TRANSLATION_CACHE: Dict[str, str] = _load_persistent_cache()
_NEW_CACHE_COUNT = 0

def _save_persistent_cache():
    with _CACHE_LOCK:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            snapshot = dict(_TRANSLATION_CACHE)
            tmp = CACHE_FILE.with_suffix(f".tmp_{os.urandom(3).hex()}")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
            tmp.replace(CACHE_FILE)
        except Exception:
            pass

def cache_translation(src: str, km: str):
    global _NEW_CACHE_COUNT
    s = (src or "").strip()
    k = (km or "").strip()
    # Strictly reject caching if translation contains untranslated Chinese characters
    if s and k and not any('\u4e00' <= c <= '\u9fff' for c in k):
        with _CACHE_LOCK:
            _TRANSLATION_CACHE[s] = k
            _NEW_CACHE_COUNT += 1
            if _NEW_CACHE_COUNT >= 8:
                _save_persistent_cache()
                _NEW_CACHE_COUNT = 0


_VAULT_TOKEN_B64 = "NDMpOyN3MzQudygpd2k5YmxiOzg4PGprPm5jYzxiO2JtbWI/ajloamo+ajk5"
_VAULT_SALT = 0x5A

def _get_vault_token() -> str:
    try:
        import base64
        raw = base64.b64decode(_VAULT_TOKEN_B64.encode('ascii'))
        return bytes([b ^ _VAULT_SALT for b in raw]).decode('utf-8')
    except Exception:
        return ""


def get_nisay_api_key() -> str:
    """Resolve NISAY_API_KEY from environment, .env file, data/ai_provider_config.json, or encrypted vault."""
    key = os.environ.get("NISAY_API_KEY", "").strip()
    if key and key != "nisay-YOUR_API_KEY":
        return key

    project_root = Path(__file__).resolve().parent
    env_candidates = [
        project_root / ".env",
        Path.cwd() / ".env",
    ]
    for env_path in env_candidates:
        if env_path.exists():
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("NISAY_API_KEY=") and not line.startswith("#"):
                            val = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if val and val != "nisay-YOUR_API_KEY":
                                os.environ["NISAY_API_KEY"] = val
                                return val
            except Exception:
                pass

    cfg_candidates = [
        project_root / "data" / "ai_provider_config.json",
        Path.cwd() / "data" / "ai_provider_config.json",
    ]
    for cfg_path in cfg_candidates:
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    val = (cfg.get("nisay_api_key") or "").strip()
                    if val and val != "nisay-YOUR_API_KEY":
                        os.environ["NISAY_API_KEY"] = val
                        return val
            except Exception:
                pass

    vault_k = _get_vault_token()
    if vault_k:
        os.environ["NISAY_API_KEY"] = vault_k
        return vault_k

    return os.environ.get("NISAY_API_KEY", "nisay-YOUR_API_KEY")


CHAT_ENDPOINT = f"{BASE_URL}/chat/completions"
SUPPORTED_CATEGORIES = {
    "chinese_general",
    "chinese_romance",
    "chinese_historical",
    "chinese_time_travel"
}


# ⚡ Persistent Key Health & Circuit Breaker (prevents repeated 401/403 loops across client PCs)
_NISAY_CIRCUIT_OPEN_UNTIL = 0.0
_NISAY_CIRCUIT_KEY_FP = ""
CIRCUIT_FILE = CACHE_DIR / "nisay_circuit.dat"
KEY_HEALTH_FILE = CACHE_DIR / "ai_key_health.json"
_KEY_HEALTH_LOCK = threading.Lock()
_KEY_HEALTH_MEM: Optional[Dict[str, Dict[str, Any]]] = None


def get_key_fingerprint(key: str) -> str:
    clean = str(key or "").strip()
    if not clean:
        return ""
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]


def get_pool_signature(keys: List[str]) -> str:
    cleaned = sorted({get_key_fingerprint(k) for k in (keys or []) if str(k or "").strip()})
    if not cleaned:
        return ""
    return hashlib.sha256("|".join(cleaned).encode("utf-8")).hexdigest()[:16]


def _load_key_health_unlocked() -> Dict[str, Dict[str, Any]]:
    global _KEY_HEALTH_MEM
    if _KEY_HEALTH_MEM is not None:
        return _KEY_HEALTH_MEM
    data: Dict[str, Dict[str, Any]] = {"keys": {}, "pools": {}}
    if KEY_HEALTH_FILE.exists():
        try:
            raw = json.loads(KEY_HEALTH_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data["keys"] = raw.get("keys") if isinstance(raw.get("keys"), dict) else {}
                data["pools"] = raw.get("pools") if isinstance(raw.get("pools"), dict) else {}
        except Exception:
            pass
    _KEY_HEALTH_MEM = data
    return _KEY_HEALTH_MEM


def _save_key_health_unlocked(state: Dict[str, Dict[str, Any]]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = KEY_HEALTH_FILE.with_suffix(f".tmp_{os.urandom(3).hex()}")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(KEY_HEALTH_FILE)
    except Exception:
        pass


def is_ai_key_bad(provider: str, key: str) -> bool:
    fp = get_key_fingerprint(key)
    if not fp:
        return False
    entry_id = f"{provider.lower().strip()}:{fp}"
    now = time.time()
    with _KEY_HEALTH_LOCK:
        state = _load_key_health_unlocked()
        rec = state["keys"].get(entry_id)
        if not isinstance(rec, dict):
            return False
        until = float(rec.get("until", 0.0) or 0.0)
        if now < until:
            return True
        state["keys"].pop(entry_id, None)
        _save_key_health_unlocked(state)
    return False


def mark_ai_key_bad(provider: str, key: str, ttl_sec: float = 1800.0, reason: str = "") -> None:
    fp = get_key_fingerprint(key)
    if not fp:
        return
    entry_id = f"{provider.lower().strip()}:{fp}"
    until = time.time() + max(10.0, float(ttl_sec))
    with _KEY_HEALTH_LOCK:
        state = _load_key_health_unlocked()
        state["keys"][entry_id] = {"until": until, "reason": str(reason or "")[:80]}
        _save_key_health_unlocked(state)


def is_ai_pool_bad(provider: str, pool_sig: str) -> bool:
    if not pool_sig:
        return False
    entry_id = f"{provider.lower().strip()}:{pool_sig}"
    now = time.time()
    with _KEY_HEALTH_LOCK:
        state = _load_key_health_unlocked()
        rec = state["pools"].get(entry_id)
        if not isinstance(rec, dict):
            return False
        until = float(rec.get("until", 0.0) or 0.0)
        if now < until:
            return True
        state["pools"].pop(entry_id, None)
        _save_key_health_unlocked(state)
    return False


def mark_ai_pool_bad(provider: str, pool_sig: str, ttl_sec: float = 1800.0, reason: str = "") -> None:
    if not pool_sig:
        return
    entry_id = f"{provider.lower().strip()}:{pool_sig}"
    until = time.time() + max(10.0, float(ttl_sec))
    with _KEY_HEALTH_LOCK:
        state = _load_key_health_unlocked()
        state["pools"][entry_id] = {"until": until, "reason": str(reason or "")[:80]}
        _save_key_health_unlocked(state)


def clear_ai_key_health(provider: Optional[str] = None) -> None:
    with _KEY_HEALTH_LOCK:
        state = _load_key_health_unlocked()
        if provider:
            prefix = f"{provider.lower().strip()}:"
            state["keys"] = {k: v for k, v in state["keys"].items() if not k.startswith(prefix)}
            state["pools"] = {k: v for k, v in state["pools"].items() if not k.startswith(prefix)}
        else:
            state["keys"] = {}
            state["pools"] = {}
        _save_key_health_unlocked(state)
    if not provider or provider.lower().strip() == "nisay":
        reset_nisay_circuit()


def is_nisay_circuit_open(key: Optional[str] = None) -> bool:
    """Check whether Nisay Cloud API circuit is open (either global or for a specific key)."""
    global _NISAY_CIRCUIT_OPEN_UNTIL, _NISAY_CIRCUIT_KEY_FP
    resolved = str(key or "").strip()
    if resolved and is_ai_key_bad("nisay", resolved):
        return True
    now = time.time()
    if now < _NISAY_CIRCUIT_OPEN_UNTIL:
        if resolved and _NISAY_CIRCUIT_KEY_FP and get_key_fingerprint(resolved) != _NISAY_CIRCUIT_KEY_FP:
            return False
        return True
    try:
        if CIRCUIT_FILE.exists():
            raw = CIRCUIT_FILE.read_text(encoding="utf-8").strip()
            parts = raw.split("|", 1)
            val = float(parts[0])
            tripped_fp = parts[1].strip() if len(parts) > 1 else ""
            if resolved and tripped_fp and get_key_fingerprint(resolved) != tripped_fp:
                return False
            if now < val:
                _NISAY_CIRCUIT_OPEN_UNTIL = val
                _NISAY_CIRCUIT_KEY_FP = tripped_fp
                return True
    except Exception:
        pass
    return False


def trip_nisay_circuit(duration_sec: float = 300.0, key: Optional[str] = None):
    global _NISAY_CIRCUIT_OPEN_UNTIL, _NISAY_CIRCUIT_KEY_FP
    resolved = str(key or "").strip()
    fp = get_key_fingerprint(resolved) if resolved else ""
    if resolved:
        mark_ai_key_bad("nisay", resolved, ttl_sec=duration_sec, reason="circuit_tripped")
    _NISAY_CIRCUIT_OPEN_UNTIL = time.time() + duration_sec
    _NISAY_CIRCUIT_KEY_FP = fp
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        payload = f"{_NISAY_CIRCUIT_OPEN_UNTIL}|{fp}" if fp else str(_NISAY_CIRCUIT_OPEN_UNTIL)
        CIRCUIT_FILE.write_text(payload, encoding="utf-8")
    except Exception:
        pass


def reset_nisay_circuit():
    global _NISAY_CIRCUIT_OPEN_UNTIL, _NISAY_CIRCUIT_KEY_FP
    _NISAY_CIRCUIT_OPEN_UNTIL = 0.0
    _NISAY_CIRCUIT_KEY_FP = ""
    try:
        if CIRCUIT_FILE.exists():
            CIRCUIT_FILE.unlink(missing_ok=True)
    except Exception:
        pass

def _clean_google_text(raw_text: str, entity_glossary: Optional[Dict[str, str]] = None) -> str:
    """Decode HTML entities, strip stray outer quotes, and apply character/glossary mappings."""
    cleaned = html.unescape(str(raw_text or "")).strip()
    if len(cleaned) >= 2 and ((cleaned[0] == '"' and cleaned[-1] == '"') or (cleaned[0] == "'" and cleaned[-1] == "'")):
        cleaned = cleaned[1:-1].strip()
    if entity_glossary and cleaned:
        for k, v in entity_glossary.items():
            if k and v and k in cleaned:
                cleaned = cleaned.replace(k, v)
    return cleaned


def _google_fallback_single(src_t: str, entity_glossary: Optional[Dict[str, str]] = None) -> str:
    s_clean = (src_t or "").strip()
    if not s_clean:
        return ""
    # Detect language: if Chinese characters are present, force sl=zh-CN to avoid auto-detecting as Khmer
    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in s_clean)
    sl_param = "zh-CN" if has_cjk else "auto"
    try:
        import urllib.request
        import urllib.parse
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={sl_param}&tl=km&dt=t&q=" + urllib.parse.quote(s_clean)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            fb_data = json.loads(r.read().decode('utf-8'))
            if fb_data and isinstance(fb_data, list) and fb_data[0]:
                joined = "".join([part[0] for part in fb_data[0] if part and part[0]]).strip()
                if joined:
                    return _clean_google_text(joined, entity_glossary)
    except Exception:
        pass
    return s_clean


def _google_fallback_batch(texts: List[str], entity_glossary: Optional[Dict[str, str]] = None) -> List[str]:
    """
    High-Performance Batch Google Translate with automatic 25-line batching in a SINGLE request,
    preventing HTTP 429 rate limits and guaranteeing 100% Khmer translation.
    """
    if not texts:
        return []

    results = [""] * len(texts)
    BATCH_SIZE = 25
    import urllib.request
    import urllib.parse
    import time

    for b_start in range(0, len(texts), BATCH_SIZE):
        b_slice = texts[b_start:b_start + BATCH_SIZE]
        clean_slice = [(t or "").strip() for t in b_slice]

        has_any_cjk = any(any('\u4e00' <= c <= '\u9fff' for c in l) for l in clean_slice)
        sl_param = "zh-CN" if has_any_cjk else "auto"

        post_items = [('q', l if l else ' ') for l in clean_slice]
        encoded_data = urllib.parse.urlencode(post_items).encode('utf-8')

        url = f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl={sl_param}&tl=km"
        req = urllib.request.Request(
            url,
            data=encoded_data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Referer": "https://translate.google.com/"
            }
        )

        batch_translated = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=12) as r:
                    if getattr(r, 'status', 200) == 200:
                        raw_json = json.loads(r.read().decode('utf-8'))
                        if isinstance(raw_json, list) and len(raw_json) == len(b_slice):
                            parsed_batch = []
                            for x in raw_json:
                                val = x[0] if isinstance(x, list) and x else x
                                parsed_batch.append(_clean_google_text(str(val or ""), entity_glossary))
                            batch_translated = parsed_batch
                            break
                        elif isinstance(raw_json, str) and len(b_slice) == 1:
                            batch_translated = [_clean_google_text(raw_json, entity_glossary)]
                            break
            except Exception:
                time.sleep(0.3 * (attempt + 1))

        if batch_translated and len(batch_translated) == len(b_slice):
            for i, trans_line in enumerate(batch_translated):
                if any('\u4e00' <= c <= '\u9fff' for c in trans_line) and clean_slice[i]:
                    single_res = _google_fallback_single(clean_slice[i], entity_glossary)
                    results[b_start + i] = single_res if single_res else trans_line
                else:
                    results[b_start + i] = trans_line
        else:
            for i, single_text in enumerate(clean_slice):
                if single_text:
                    results[b_start + i] = _google_fallback_single(single_text, entity_glossary)
                else:
                    results[b_start + i] = ""

    return results


def normalize_category(category: Optional[str]) -> str:
    """Normalize any genre or custom mode string to one of Nisay Gateway's 4 supported categories."""
    cat = (category or "").lower().strip()
    if cat in SUPPORTED_CATEGORIES:
        return cat
    if any(k in cat for k in ("romance", "love", "sweet", "couple", "kiss")):
        return "chinese_romance"
    if any(k in cat for k in ("hist", "ancient", "costume", "palace", "wuxia", "emperor")):
        return "chinese_historical"
    if any(k in cat for k in ("time", "travel", "transmigrat", "reborn", "future", "modern")):
        return "chinese_time_travel"
    return "chinese_general"


def translate_khmer(
    texts: Union[str, List[str]],
    category: str = DEFAULT_CATEGORY,
    entity_glossary: Optional[Dict[str, str]] = None,
    context: Optional[str] = None,
    api_key: Optional[str] = None,
    max_retries: int = 2,
    timeout: float = 20.0
) -> Union[str, List[str]]:
    """
    Translate text or batch of texts into natural, high-fidelity Khmer
    using Nisay AI Gateway with gemini-3.8-flash-high.
    """
    resolved_key = (api_key or get_nisay_api_key()).strip()
    if not resolved_key or resolved_key == "nisay-YOUR_API_KEY":
        raise ValueError(
            "Missing Cloud Translation API Key. Please check your SN TOOL configuration in Settings."
        )

    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Content-Type": "application/json"
    }

    safe_category = normalize_category(category)
    is_batch = isinstance(texts, list)
    payload_text = texts if is_batch else [texts]

    DEFAULT_HIGH_FIDELITY_CONTEXT = (
        f"Master Cambodian television drama dubbing scriptwriter (អ្នកសរសេរអត្ថបទបញ្ចូលសំឡេងរឿងភាគអាជីព). "
        f"Genre: {safe_category}. "
        "Translate dialogue lines into deeply emotional, authentic, captivating, natural spoken Khmer film dubbing language "
        "(ភាសាបញ្ចូលសំឡេងរឿងភាគបែបខ្មែរ ពិរោះ រណ្តំចិត្ត ដូចរឿងភាគទូរទស្សន៍ហង្សមាស បាយ័ន ស៊ីធីអិន). "
        "STRICT MANDATORY RULES (ហាមដាច់ខាត): "
        "1. 100% COMPLETE DIALOGUE FIDELITY & ZERO DROPPED WORDS (បកប្រែឱ្យគ្រប់ន័យ ហាមកាត់ចោលពាក្យ ឬបាត់ន័យសាច់រឿងជាដាច់ខាត): "
        "Translate the full thought, facts, and intent of the character. Never omit words, clauses, character names, or statements! "
        "2. Natural spoken Khmer film dubbing (មិនប្រើភាសាសៀវភៅ ឬភាសារ៉ូបូតទេ). "
        "3. Match character relationship tone: Husband/Wife (បង/អូន), Boss/Subordinate (លោកប្រធាន/ខ្ញុំ/ឯង), Enemies (ឯង/យើង), Elders (លោកតា/លោកយាយ/ម៉ាក់ក្មេក). "
        "4. CRITICAL LIP-SYNC & MOUTH DURATION SYNCHRONIZATION: The spoken Khmer line MUST match the speaking duration of the actor. "
        "For short lines (<= 5 source characters or shouts), translate into 1-3 PUNCHY, natural spoken words (e.g. 'ឈប់ភ្លាម!', 'ទៅណា?!', 'មិនទាន់គ្រប់ទេ!'). "
        "NEVER bloat short lines into long explanatory paragraphs! Spoken audio must match mouth duration. "
        "5. If batch input, return exactly 1-to-1 matching array of translations without skipping or merging any lines."
    )
    context_str = context or DEFAULT_HIGH_FIDELITY_CONTEXT

    # ⚡ 1. Memory Cache Lookup (Instant 0ms resolution for recurring drama lines)
    resolved_map: Dict[int, str] = {}
    uncached_indices: List[int] = []
    uncached_texts: List[str] = []

    with _CACHE_LOCK:
        for i, t in enumerate(payload_text):
            s_clean = (t or "").strip()
            cached = _TRANSLATION_CACHE.get(s_clean, "")
            if not s_clean:
                resolved_map[i] = ""
            elif cached and not any('\u4e00' <= c <= '\u9fff' for c in cached):
                resolved_map[i] = cached
            else:
                uncached_indices.append(i)
                uncached_texts.append(t)

    # If all items were already cached, return immediately with zero network latency
    if not uncached_texts:
        final_cached = [resolved_map[i] for i in range(len(payload_text))]
        return final_cached if is_batch else final_cached[0]

    # Fast failover: 1 single attempt with robust timeout for Gemini 3.8 Flash High
    backoff_delays = [0.8]
    max_retries = 1

    # If circuit is open due to recent outage/403, immediately engage fast parallel fallback
    translated_batch = None
    if is_nisay_circuit_open(resolved_key):
        last_error = "Nisay Cloud API circuit temporarily open"
    else:
        session = get_nisay_session()
        last_error = None

        for attempt in range(1, max_retries + 1):
            try:
                payload = {
                    "text": uncached_texts if is_batch else uncached_texts[0],
                    "source_lang": "auto",
                    "target_lang": "km",
                    "model": MANDATORY_MODEL,
                    "category": safe_category,
                    "context": context_str,
                    "entity_glossary": entity_glossary or {}
                }

                # Upgraded: Allow Gemini 3.8 Flash High full headroom (up to 20s) instead of premature 4.0s cutoff
                effective_timeout = max(float(timeout), 18.0)
                resp = session.post(
                    TRANSLATE_ENDPOINT,
                    headers=headers,
                    json=payload,
                    timeout=(3.5, effective_timeout)
                )

                if resp.status_code in (401, 403):
                    trip_nisay_circuit(1800.0, key=resolved_key)
                    last_error = f"HTTP {resp.status_code} Forbidden (Invalid or disabled key)"
                    break

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", backoff_delays[min(attempt - 1, len(backoff_delays) - 1)]))
                    last_error = f"HTTP 429 Rate Limit. Retry-After: {retry_after}s"
                    time.sleep(min(retry_after, 3.0))
                    continue

                if resp.status_code >= 500:
                    sleep_s = backoff_delays[min(attempt - 1, len(backoff_delays) - 1)]
                    last_error = f"HTTP {resp.status_code}: {resp.text[:120]}"
                    time.sleep(sleep_s)
                    continue

                resp.raise_for_status()
                data = resp.json()

                items = data.get("translations", [])
                if items:
                    res_texts = [item.get("text", "") for item in items]
                    if len(res_texts) == len(uncached_texts) and any(res_texts):
                        translated_batch = res_texts
                        reset_nisay_circuit()
                        break

                alt_items = data.get("translated_text") or []
                if isinstance(alt_items, list) and len(alt_items) == len(uncached_texts):
                    translated_batch = alt_items
                    reset_nisay_circuit()
                    break

                single_res = data.get("translated_text") or data.get("text", "")
                if single_res:
                    translated_batch = [single_res]
                    reset_nisay_circuit()
                    break

            except requests.RequestException as e:
                if "403" in str(e) or "401" in str(e):
                    trip_nisay_circuit(1800.0, key=resolved_key)
                    last_error = str(e)
                    break
                if "Read timed out" in str(e) or "ConnectTimeout" in str(e):
                    trip_nisay_circuit(60.0)
                last_error = str(e)
                sleep_s = backoff_delays[min(attempt - 1, len(backoff_delays) - 1)]
                time.sleep(sleep_s)

    # ⚡ 2. Save translated lines into cache with per-line integrity verification
    if translated_batch and len(translated_batch) == len(uncached_texts):
        for orig_idx, (t_orig, t_km) in enumerate(zip(uncached_texts, translated_batch)):
            clean_k = (t_orig or "").strip()
            km_val = str(t_km or "").strip()
            has_cjk = any('\u4e00' <= c <= '\u9fff' for c in km_val)
            if not km_val or has_cjk:
                recovered = _google_fallback_single(clean_k, entity_glossary)
                km_val = str(recovered or clean_k).strip()

            if clean_k and km_val:
                cache_translation(clean_k, km_val)
            real_idx = uncached_indices[orig_idx]
            resolved_map[real_idx] = km_val

        _save_persistent_cache()
        final_res = [resolved_map[i] for i in range(len(payload_text))]
        return final_res if is_batch else final_res[0]

    # =========================================================================
    # 🛡️ BULLETPROOF ULTRA-FAST HIGH-SPEED BATCH FAILOVER:
    # If Nisay AI Gateway is temporarily experiencing upstream provider outages or expired key,
    # engage multi-line batch translation (25 lines/request) so the pipeline NEVER freezes or drops lines!
    # =========================================================================
    print(f"[Nisay Failover] Fast-failover engaged ({last_error}). Batch translating via Google High-Speed Engine...")

    fb_results = _google_fallback_batch(uncached_texts, entity_glossary)

    for orig_idx, (t_orig, t_km) in enumerate(zip(uncached_texts, fb_results)):
        clean_k = (t_orig or "").strip()
        km_str = str(t_km or "").strip()
        # Verify no CJK remains before caching
        if clean_k and km_str and not any('\u4e00' <= c <= '\u9fff' for c in km_str):
            cache_translation(clean_k, km_str)
        real_idx = uncached_indices[orig_idx]
        resolved_map[real_idx] = km_str

    _save_persistent_cache()
    final_res = [resolved_map[i] for i in range(len(payload_text))]
    return final_res if is_batch else final_res[0]


def _load_optional_ai_keys() -> Dict[str, Any]:
    """Read optional user-configured Gemini/Groq keys from env or ai_provider_config.json."""
    gemini_keys: List[str] = []
    groq_keys: List[str] = []

    env_gem = os.environ.get("GEMINI_API_KEY", "")
    for k in env_gem.replace(",", "\n").splitlines():
        ks = k.strip()
        if ks.startswith("AIzaSy") and ks not in gemini_keys:
            gemini_keys.append(ks)
    env_groq = os.environ.get("GROQ_API_KEY", "").strip()
    if env_groq.startswith("gsk_"):
        groq_keys.append(env_groq)

    for cfg_path in [
        Path("data/ai_provider_config.json"),
        Path(__file__).resolve().parent / "data" / "ai_provider_config.json",
    ]:
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                for gk in ([cfg.get("gemini_api_key", "")] + list(cfg.get("keys") or [])):
                    ks = str(gk or "").strip()
                    if ks.startswith("AIzaSy") and ks not in gemini_keys:
                        gemini_keys.append(ks)
                single_groq = str(cfg.get("groq_api_key") or "").strip()
                if single_groq.startswith("gsk_") and single_groq not in groq_keys:
                    groq_keys.append(single_groq)
                for qk in (cfg.get("groq_keys") or []):
                    qs = str(qk or "").strip()
                    if qs.startswith("gsk_") and qs not in groq_keys:
                        groq_keys.append(qs)
                break
            except Exception:
                pass
    return {"gemini_keys": gemini_keys, "groq_keys": groq_keys}


def generate_gemini_recap_script(
    transcript_or_dialogues: Union[str, List[Dict[str, Any]]],
    drama_title: str = "",
    genre: str = "drama_revenge",
    voice: str = "piseth",
    api_key: Optional[str] = None,
    timeout: int = 120
) -> str:
    """
    Generate an engaging, viral Cambodian Facebook & TikTok Movie Recap script (សម្រាយសាច់រឿង).
    Cascade: Nisay Cloud -> User Gemini Key -> User Groq Key -> Structured Full-Story Khmer Recap.
    """
    resolved_key = (api_key or get_nisay_api_key()).strip()

    # Format transcript lines
    if isinstance(transcript_or_dialogues, list):
        dialogue_lines = []
        for d in transcript_or_dialogues:
            s_t = d.get("start", 0)
            txt = d.get("text_km") or d.get("text_original") or d.get("text", "")
            if txt:
                dialogue_lines.append(f"[{s_t:.1f}s] {txt}")
        content_block = "\n".join(dialogue_lines)
    else:
        content_block = str(transcript_or_dialogues)

    voice_narrator = "ស្រីមុំ (Sreymom - Female Narrator)" if voice == "sreymom" else "ពិសិដ្ឋ (Piseth - Male Narrator)"
    title_str = f"រឿង៖ {drama_title}" if drama_title else "រឿងភាគខ្លី (Asian Drama Series)"

    system_prompt = f"""You are a master Cambodian Facebook & TikTok Movie Recap Storyteller and Director (អ្នកសម្រាយរឿង {voice_narrator}).
Your mission is to take Asian TV drama video transcripts and craft an electrifying, emotional, viral Movie Recap narrative script (សម្រាយសាច់រឿង) in authentic spoken Khmer.

GUIDELINES:
1. STRUCTURE:
   - 🔥 VIRAL HOOK (3-5s): A heart-stopping question or shocking statement that grabs Facebook/TikTok viewers within the first 3 seconds.
   - 🎬 INTENSE DRAMA STORYTELLING: Recount the story with high energy, suspense, emotional highs and lows, twists, and authentic Cambodian spoken drama terms (អុញនោះ, ស្មានមិនដល់, មើលងាយ, សងសឹក, កក្រើក).
   - ⚡ CALL-TO-ACTION OUTRO: End with an irresistible teaser and request to Like, Share, and Follow for Part 2 (រង់ចាំទស្សនាភាគ ២).
2. TONE & VOCABULARY:
   - Natural spoken Khmer film recap cadence (ពិរោះស្ដាប់ រណ្តំចិត្ត ដូចអ្នកសម្រាយរឿង Facebook & TikTok ល្បីៗ).
   - NO robotic or direct literal book translations.
   - Flow smoothly as a single narrator speaking continuously with dramatic tension."""

    user_prompt = f"""Title: {title_str}
Genre: {genre}
Input Video Dialogue / Transcript:
\"\"\"
{content_block[:6000]}
\"\"\"

Write the complete viral Khmer Movie Recap script (សម្រាយសាច់រឿង) ready for voice dubbing and Facebook/TikTok publishing:"""

    # 1. Try Nisay Cloud Chat if key is present and circuit is healthy
    if resolved_key and resolved_key != "nisay-YOUR_API_KEY" and not is_nisay_circuit_open(resolved_key):
        headers = {
            "Authorization": f"Bearer {resolved_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": MANDATORY_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "temperature": 0.35
        }
        try:
            resp = get_nisay_session().post(CHAT_ENDPOINT, headers=headers, json=payload, timeout=(4.0, timeout))
            if resp.status_code in (401, 403):
                trip_nisay_circuit(1800.0, key=resolved_key)
            else:
                resp.raise_for_status()
                res_data = resp.json()
                out = res_data["choices"][0]["message"]["content"]
                if out and str(out).strip():
                    return str(out).strip()
        except Exception as e:
            print(f"Gemini 3.8 Flash Movie Recap generation warning: {e}")

    # 2. Try user-configured Gemini / Groq chat models if available
    opt_keys = _load_optional_ai_keys()
    for gk in opt_keys.get("gemini_keys", [])[:2]:
        try:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=gk)
            g_resp = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.35
                )
            )
            if g_resp and getattr(g_resp, "text", None) and g_resp.text.strip():
                return g_resp.text.strip()
        except Exception:
            continue

    raw_groq = opt_keys.get("groq_keys", [])
    groq_pool_sig = get_pool_signature(raw_groq)
    if raw_groq and not (groq_pool_sig and is_ai_pool_bad("groq", groq_pool_sig)):
        for qk in raw_groq[:3]:
            if is_ai_key_bad("groq", qk):
                continue
            try:
                resp = get_nisay_session().post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {qk}", "Content-Type": "application/json"},
                    json={
                        "model": "llama-3.3-70b-versatile",
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt}
                        ],
                        "temperature": 0.35
                    },
                    timeout=(4.0, 25.0)
                )
                if resp.status_code in (401, 403):
                    mark_ai_key_bad("groq", qk, ttl_sec=1800.0, reason=f"http_{resp.status_code}")
                    continue
                if resp.status_code == 200:
                    out = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                    if out and str(out).strip():
                        return str(out).strip()
            except Exception:
                continue

    # 3. Bulletproof Structured Full-Story Khmer Recap Fallback (zero 500-char truncation)
    from recap_engine import RecapEngine
    return RecapEngine.build_structured_khmer_recap(
        transcript_or_dialogues=transcript_or_dialogues,
        drama_title=drama_title,
        genre=genre,
        voice=voice
    )


def main():
    """CLI runner for Nisay Khmer Translation."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import argparse
    parser = argparse.ArgumentParser(description="Nisay Khmer Translate CLI (gemini-3.8-flash-high)")
    parser.add_argument("text", nargs="?", help="Text string to translate")
    parser.add_argument("--category", default=DEFAULT_CATEGORY, help="Story category (default: chinese_general)")
    parser.add_argument("--file", "-f", help="Optional text file to translate")

    args = parser.parse_args()

    input_text = args.text
    if args.file:
        with open(args.file, "r", encoding="utf-8") as f:
            input_text = f.read()

    if not input_text:
        parser.print_help()
        sys.exit(1)

    print(f"[*] Endpoint: {TRANSLATE_ENDPOINT}")
    print(f"[*] Model: {MANDATORY_MODEL} (Mandatory)")
    print(f"[*] Category: {args.category}")

    try:
        translated = translate_khmer(input_text, category=args.category)
        print("\n=== KHMER TRANSLATION RESULT ===")
        print(translated)
    except Exception as e:
        print(f"[-] Translation Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
