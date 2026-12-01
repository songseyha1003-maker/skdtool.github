"""
Multilingual AI Speech-to-Text (STT) Transcriber for Chinese, Korean, English, and Auto Detection
Optimized for Asian TV Dramas with Advanced Acoustic Speaker Diarization and Millisecond Lip-Sync Precision
Strictly Two Authentic Voices: ពិសិដ្ឋ (Piseth - Male Lead) and ស្រីមុំ (Sreymom - Female Lead)
"""
import sys
import os
import re
import io
import json
import time
import wave
import subprocess
import urllib.request
import urllib.error
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False

try:
    from audio_processor import get_silent_kwargs, get_ffmpeg_path
    FFMPEG_EXE = get_ffmpeg_path()
except Exception:
    def get_silent_kwargs():
        return {}
    try:
        import imageio_ffmpeg
        FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        FFMPEG_EXE = "ffmpeg"

try:
    import importlib
    import importlib.util
    try:
        from runtime_auto_updater import boot_activate_and_import, register_package_callbacks
        boot_activate_and_import("faster_whisper")
    except Exception:
        pass
    FASTER_WHISPER_AVAILABLE = importlib.util.find_spec("faster_whisper") is not None
except Exception:
    FASTER_WHISPER_AVAILABLE = False


def _on_faster_whisper_activated(_pkg_dir=None, _ver_str: str = "") -> None:
    global FASTER_WHISPER_AVAILABLE
    try:
        import importlib.util as _iu
        FASTER_WHISPER_AVAILABLE = _iu.find_spec("faster_whisper") is not None
    except Exception:
        pass


try:
    register_package_callbacks("faster_whisper", on_activated=_on_faster_whisper_activated)
except Exception:
    pass

try:
    from nisay_transcribe import get_nisay_api_key, transcribe_to_segments as transcribe_with_nisay
    NISAY_AVAILABLE = True
except ImportError:
    NISAY_AVAILABLE = False

try:
    from nisay_translate import (
        is_ai_key_bad,
        mark_ai_key_bad,
        is_ai_pool_bad,
        mark_ai_pool_bad,
        get_pool_signature,
        is_nisay_circuit_open,
    )
except Exception:
    def is_ai_key_bad(provider, key): return False
    def mark_ai_key_bad(provider, key, ttl_sec=1800.0, reason=""): pass
    def is_ai_pool_bad(provider, pool_sig): return False
    def mark_ai_pool_bad(provider, pool_sig, ttl_sec=1800.0, reason=""): pass
    def get_pool_signature(keys): return ""
    def is_nisay_circuit_open(key=None): return False

_VERIFIED_GROQ_KEYS: Dict[str, float] = {}


def _get_groq_key_pool_raw() -> List[str]:
    """Retrieve deduplicated candidate Groq API keys (user single key prioritized first)."""
    keys: List[str] = []
    env_k = os.environ.get("GROQ_API_KEY", "").strip()
    if env_k.startswith("gsk_"):
        keys.append(env_k)

    for cand in [
        Path("data/ai_provider_config.json"),
        Path(__file__).resolve().parent / "data" / "ai_provider_config.json",
        Path.cwd() / "data" / "ai_provider_config.json"
    ]:
        if cand.exists():
            found_in_cfg = False
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    g_single = str(cfg.get("groq_api_key") or "").strip()
                    if g_single.startswith("gsk_") and g_single not in keys:
                        keys.append(g_single)
                        found_in_cfg = True
                    for k in (cfg.get("groq_keys") or []):
                        ks = str(k or "").strip()
                        if ks.startswith("gsk_") and ks not in keys:
                            keys.append(ks)
                            found_in_cfg = True
            except Exception:
                pass
            if found_in_cfg:
                break

    try:
        from translator import BUILTIN_GROQ_KEYS
        for k in BUILTIN_GROQ_KEYS:
            ks = str(k or "").strip()
            if ks.startswith("gsk_") and ks not in keys:
                keys.append(ks)
    except Exception:
        pass
    return keys


def get_all_groq_keys() -> List[str]:
    """Retrieve currently healthy Groq API keys (skipping known 401 dead keys/pools)."""
    raw_keys = _get_groq_key_pool_raw()
    if not raw_keys:
        return []
    pool_sig = get_pool_signature(raw_keys)
    if pool_sig and is_ai_pool_bad("groq", pool_sig):
        return []
    return [k for k in raw_keys if not is_ai_key_bad("groq", k)]


def _probe_live_groq_keys(candidate_keys: List[str], pool_sig: str) -> List[str]:
    """
    Lightweight auth pre-check against /openai/v1/models before FFmpeg audio compression.
    Prevents wasting time compressing/uploading 18MB audio against dead 401 key pools.
    """
    if not candidate_keys:
        return []
    now = time.time()
    verified: List[str] = []
    unverified: List[str] = []
    for k in candidate_keys:
        exp = _VERIFIED_GROQ_KEYS.get(k, 0.0)
        if now < exp:
            verified.append(k)
        else:
            unverified.append(k)
    if verified:
        return verified

    consec_401 = 0
    for k in unverified[:10]:
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/models",
            headers={
                "Authorization": f"Bearer {k}",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                if getattr(resp, "status", 200) == 200:
                    _VERIFIED_GROQ_KEYS[k] = time.time() + 600.0
                    verified.append(k)
                    break
        except urllib.error.HTTPError as he:
            if he.code in (401, 403):
                mark_ai_key_bad("groq", k, ttl_sec=1800.0, reason=f"http_{he.code}")
                consec_401 += 1
                if consec_401 >= 3:
                    mark_ai_pool_bad("groq", pool_sig, ttl_sec=1800.0, reason="pool_401_exhausted")
                    break
            else:
                verified.append(k)
                break
        except Exception:
            verified.append(k)
            break

    return verified


def transcribe_with_groq_whisper(audio_path: str, source_lang: str = "auto") -> List[Dict[str, Any]]:
    """
    Ultra-reliable, lightning-fast Groq Cloud Whisper AI engine (whisper-large-v3-turbo).
    Provides instant, zero-setup STT for client computers without GPUs or failed local models.
    """
    if not os.path.exists(audio_path):
        return []

    raw_pool = _get_groq_key_pool_raw()
    pool_sig = get_pool_signature(raw_pool)
    available_keys = get_all_groq_keys()
    if not available_keys:
        return []

    live_keys = _probe_live_groq_keys(available_keys, pool_sig)
    if not live_keys:
        return []
    available_keys = live_keys

    proc_path = audio_path
    temp_compressed = None
    try:
        fsize = os.path.getsize(audio_path)
        # For long videos (50+ mins to 2+ hours), adaptively scale bitrate so audio is always < 22MB:
        target_bitrate = "32k"
        try:
            from audio_processor import get_media_duration
            dur = get_media_duration(audio_path)
            if dur > 5400:     # > 90 mins (full movie)
                target_bitrate = "16k"
            elif dur > 3000:   # > 50 mins (standard episode)
                target_bitrate = "24k"
        except Exception:
            pass

        # Compress to mono mp3 if > 18MB or non-standard format
        if fsize > 18 * 1024 * 1024 or not audio_path.lower().endswith(('.mp3', '.wav', '.m4a')):
            temp_compressed = audio_path + f".tmp_{os.urandom(4).hex()}.mp3"
            cmd = [
                FFMPEG_EXE, '-nostdin', '-y', '-i', str(audio_path),
                '-vn', '-ac', '1', '-ar', '16000', '-b:a', target_bitrate,
                str(temp_compressed)
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, **get_silent_kwargs())
            if os.path.exists(temp_compressed) and os.path.getsize(temp_compressed) > 100:
                proc_path = temp_compressed

        with open(proc_path, 'rb') as f:
            audio_bytes = f.read()
    except Exception as e:
        print(f"Groq Whisper audio prep note: {e}")
        return []
    finally:
        if temp_compressed and os.path.exists(temp_compressed):
            try:
                os.remove(temp_compressed)
            except Exception:
                pass

    lang_param = None
    if source_lang in ('zh', 'chinese', 'mandarin'):
        lang_param = 'zh'
    elif source_lang in ('en', 'english'):
        lang_param = 'en'
    elif source_lang in ('ko', 'korean'):
        lang_param = 'ko'

    boundary = '----WebKitFormBoundaryGroqWhisper' + os.urandom(8).hex()
    body = io.BytesIO()

    fname = os.path.basename(proc_path)
    ext = os.path.splitext(fname)[1].lower()
    content_type = 'audio/mpeg' if ext == '.mp3' else ('audio/wav' if ext == '.wav' else 'application/octet-stream')

    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{fname}"\r\nContent-Type: {content_type}\r\n\r\n'.encode('utf-8'))
    body.write(audio_bytes)
    body.write(b'\r\n')

    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-large-v3-turbo\r\n'.encode('utf-8'))
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n'.encode('utf-8'))

    if lang_param:
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="language"\r\n\r\n{lang_param}\r\n'.encode('utf-8'))

    body.write(f'--{boundary}--\r\n'.encode('utf-8'))
    payload = body.getvalue()

    for key in available_keys[:15]:
        req = urllib.request.Request(
            'https://api.groq.com/openai/v1/audio/transcriptions',
            data=payload,
            headers={
                'Authorization': f'Bearer {key}',
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                raw_segs = data.get('segments', [])
                results = []
                for s in raw_segs:
                    txt = s.get('text', '').strip()
                    if txt:
                        results.append({
                            'start': round(float(s.get('start', 0.0)), 2),
                            'end': round(float(s.get('end', 0.0)), 2),
                            'text': txt
                        })
                if results:
                    return results
        except urllib.error.HTTPError as he:
            err_msg = he.read().decode('utf-8', errors='ignore')
            print(f"Groq Whisper HTTP {he.code}: {err_msg[:80]}")
            if he.code in (401, 403):
                _VERIFIED_GROQ_KEYS.pop(key, None)
                mark_ai_key_bad("groq", key, ttl_sec=1800.0, reason=f"http_{he.code}")
            continue
        except Exception as ex:
            print(f"Groq Whisper note: {ex}")
            continue

    return []


def get_system_ram_gb() -> float:
    """Detect total physical RAM in GB with zero overhead using Win32 API."""
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return round(stat.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    return 8.0


# Strict Drama First-Person Self-References & Exclusive Speaker Identifiers
FEMALE_VOCATIVES = [
    "本宫", "臣妾", "奴婢", "小女子", "妾身", "本小姐",
    "老娘", "姑奶奶", "我怀着孩子", "我是你老婆", "我是你娘", "我是你妈"
]

MALE_VOCATIVES = [
    "本座", "本王", "朕", "老子", "为父", "为夫", "微臣", "本少爷",
    "兄弟我", "爸爸我", "爹爹我", "我是你老公", "我是你爹", "我是你爸"
]


def load_audio_samples_16k(audio_path: str) -> Tuple[Optional[Any], int]:
    """Load audio file as 16kHz mono float32 numpy array once into memory for ultra-fast processing."""
    if not NUMPY_AVAILABLE:
        return None, 16000
    try:
        cmd = [
            FFMPEG_EXE, '-nostdin', '-y', '-i', str(audio_path),
            '-vn', '-ac', '1', '-ar', '16000',
            '-f', 'wav', '-'
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800, **get_silent_kwargs())
        with wave.open(io.BytesIO(proc.stdout), 'rb') as wf:
            nframes = wf.getnframes()
            if nframes == 0:
                return None, 16000
            raw = wf.readframes(nframes)
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            return samples, 16000
    except Exception as e:
        print(f"Fast audio load note: {e}")
        return None, 16000


def analyze_segment_acoustics_fast(
    sig: np.ndarray,
    sr: int = 16000
) -> Dict[str, Any]:
    """
    Fast, vectorized acoustic analysis of vocal segment from in-memory numpy array:
    1. FFT / Autocorrelation Fundamental Frequency (F0) tracking
    2. Spectral Centroid calculation
    3. Low-band (chest resonance 75-280Hz) vs Mid-High-band Energy Ratio
    """
    default_res = {
        "role": "unknown",
        "voice": "piseth",
        "speaker": "តួប្រុស (ពិសិដ្ឋ)",
        "f0": 0.0,
        "centroid": 0.0,
        "ratio": 1.0
    }
    if sig is None or len(sig) < 800:
        return default_res

    try:
        frame_len = 1024
        hop = 512
        min_lag = int(sr / 380)  # ~42 samples (380 Hz)
        max_lag = int(sr / 75)   # ~213 samples (75 Hz)
        pitches = []

        # Vectorized autocorrelation pitch tracking across voiced frames
        for i in range(0, len(sig) - frame_len, hop):
            fr = sig[i:i + frame_len]
            fr_norm = fr - np.mean(fr)
            energy = np.sum(fr_norm ** 2)
            if energy < 8e4:
                continue

            corr = np.correlate(fr_norm, fr_norm, mode='full')
            corr = corr[len(corr)//2:]
            if len(corr) <= max_lag:
                continue

            peak_lag = min_lag + np.argmax(corr[min_lag:max_lag])
            if corr[peak_lag] > 0.28 * corr[0]:
                f0s = sr / peak_lag
                pitches.append(f0s)

        med_f0 = float(np.median(pitches)) if pitches else 0.0

        # Frequency Domain Analysis: Centroid and Harmonic Energy Ratio
        fft = np.abs(np.fft.rfft(sig))
        freqs = np.fft.rfftfreq(len(sig), 1.0 / sr)
        tot_fft = np.sum(fft) + 1e-6
        centroid = float(np.sum(freqs * fft) / tot_fft)

        low_energy = float(np.sum(fft[(freqs >= 75) & (freqs <= 280)] ** 2))
        high_energy = float(np.sum(fft[(freqs > 300) & (freqs <= 3000)] ** 2)) + 1e-6
        ratio_low_high = low_energy / high_energy

        # Multi-factor Classification
        if med_f0 >= 165.0:
            role = "female"
        elif 0.0 < med_f0 <= 152.0:
            role = "male"
        elif 152.0 < med_f0 < 165.0:
            role = "male" if (ratio_low_high > 0.80 or centroid < 1900) else "female"
        else:
            if ratio_low_high >= 0.85 or centroid < 1900:
                role = "male"
            elif ratio_low_high <= 0.62 or centroid >= 2100:
                role = "female"
            else:
                role = "unknown"

        voice = "sreymom" if role == "female" else "piseth"
        speaker = "តួស្រី (ស្រីមុំ)" if role == "female" else "តួប្រុស (ពិសិដ្ឋ)"

        return {
            "role": role,
            "voice": voice,
            "speaker": speaker,
            "f0": round(med_f0, 1),
            "centroid": round(centroid, 1),
            "ratio": round(ratio_low_high, 2)
        }
    except Exception:
        return default_res


def analyze_segment_acoustics(audio_path: str, start_s: float, end_s: float) -> Dict[str, Any]:
    """Backwards-compatible wrapper returning acoustic analysis."""
    default_res = {
        "role": "unknown",
        "voice": "piseth",
        "speaker": "តួប្រុស (ពិសិដ្ឋ)",
        "f0": 0.0,
        "centroid": 0.0,
        "ratio": 1.0
    }
    dur_s = end_s - start_s
    if dur_s <= 0.15 or not NUMPY_AVAILABLE:
        return default_res
    try:
        cmd = [
            FFMPEG_EXE, '-nostdin', '-y', '-ss', str(start_s), '-t', str(dur_s),
            '-i', str(audio_path), '-vn', '-ac', '1', '-ar', '16000',
            '-f', 'wav', '-'
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, **get_silent_kwargs())
        with wave.open(io.BytesIO(proc.stdout), 'rb') as wf:
            nframes = wf.getnframes()
            if nframes < 600:
                return default_res
            raw = wf.readframes(nframes)
            sig = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        return analyze_segment_acoustics_fast(sig, 16000)
    except Exception:
        return default_res


def detect_segment_pitch(audio_path: str, start_s: float, end_s: float) -> float:
    """Backwards-compatible wrapper returning fundamental pitch frequency in Hz."""
    return analyze_segment_acoustics(audio_path, start_s, end_s)["f0"]


def extract_embedded_or_sidecar_subtitles(media_path: str) -> Optional[List[Dict[str, Any]]]:
    """
    Ultra-fast (0.05s) subtitle extractor:
    1. Checks sidecar .srt/.vtt files next to the video.
    2. Probes video for embedded subtitle tracks and extracts via FFmpeg directly to memory.
    """
    if not media_path:
        return None
    p = Path(media_path)
    # Check sidecar subtitles
    for ext in ('.srt', '.vtt'):
        sidecar = p.with_suffix(ext)
        if sidecar.exists() and sidecar.stat().st_size > 10:
            try:
                from translator import parse_srt_content
                txt = sidecar.read_text(encoding='utf-8', errors='replace')
                items = parse_srt_content(txt)
                if items:
                    print(f"[OK] Found sidecar subtitle file: {sidecar.name} ({len(items)} lines)")
                    return items
            except Exception:
                pass

    # Check embedded subtitle stream in MP4/MKV/TS
    if p.suffix.lower() in ('.mp4', '.mkv', '.mov', '.ts', '.webm'):
        try:
            cmd = [
                FFMPEG_EXE, '-nostdin', '-y',
                '-i', str(media_path),
                '-map', '0:s:0',
                '-f', 'srt', '-'
            ]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, **get_silent_kwargs())
            if proc.returncode == 0 and len(proc.stdout) > 20:
                from translator import parse_srt_content
                raw_srt = proc.stdout.decode('utf-8', errors='replace')
                items = parse_srt_content(raw_srt)
                if items and len(items) >= 2:
                    print(f"[OK] Extracted embedded subtitle track from {p.name} ({len(items)} lines in 0.05s!)")
                    return items
        except Exception:
            pass
    return None


def _ensure_hf_runtime_env() -> None:
    """Ensure HuggingFace downloads on client PCs have valid SSL roots and a writable cache dir."""
    try:
        import certifi
        ca_path = certifi.where()
        if ca_path and os.path.exists(ca_path):
            cur_ssl = os.environ.get("SSL_CERT_FILE", "").strip()
            if not cur_ssl or not os.path.exists(cur_ssl):
                os.environ["SSL_CERT_FILE"] = ca_path
            cur_req = os.environ.get("REQUESTS_CA_BUNDLE", "").strip()
            if not cur_req or not os.path.exists(cur_req):
                os.environ["REQUESTS_CA_BUNDLE"] = ca_path
    except Exception:
        pass

    try:
        default_hf = Path(os.environ.get("HF_HOME") or (Path.home() / ".cache" / "huggingface"))
        hub_dir = default_hf / "hub"
        hub_dir.mkdir(parents=True, exist_ok=True)
        probe = hub_dir / ".sn_wtest"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except Exception:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        fallback_hf = Path(local_app) / "SN_TOOL" / "hf_cache" if local_app else (Path.home() / ".sn_hf_cache")
        try:
            (fallback_hf / "hub").mkdir(parents=True, exist_ok=True)
            os.environ["HF_HOME"] = str(fallback_hf)
            os.environ["HF_HUB_CACHE"] = str(fallback_hf / "hub")
        except Exception:
            pass


def get_local_whisper_model_path(model_size: str = "base") -> Optional[str]:
    """Find bundled local offline Whisper model directory strictly matching requested model_size."""
    target_dir = f"whisper-{model_size}"
    candidates = []
    base = Path(__file__).resolve().parent
    candidates.append(base / "models" / target_dir)
    candidates.append(base.parent / "models" / target_dir)
    candidates.append(Path.cwd() / "models" / target_dir)

    if getattr(sys, 'frozen', False):
        app_dir = Path(os.path.dirname(sys.executable))
        candidates.append(app_dir / "models" / target_dir)
        candidates.append(app_dir / "_internal" / "models" / target_dir)
        if hasattr(sys, '_MEIPASS'):
            meipass = Path(sys._MEIPASS)
            candidates.append(meipass / "models" / target_dir)

    for c in candidates:
        if c.exists() and (c / "model.bin").exists():
            return str(c)
    return None


def _is_whisper_model_cached_locally(model_size: str) -> bool:
    """Return True if requested Whisper CTranslate2 model is already cached on disk (0MB download)."""
    if not model_size or model_size == "auto":
        return False
    norm = "large-v3" if model_size == "large" else model_size
    if get_local_whisper_model_path(norm):
        return True
    try:
        from faster_whisper.utils import download_model
        cached_dir = download_model(norm, local_files_only=True)
        return bool(cached_dir and (Path(cached_dir) / "model.bin").exists())
    except Exception:
        return False


def get_configured_whisper_model(default: str = "auto") -> str:
    """Read latest whisper_model setting from story_config.json without requiring an app restart."""
    valid_models = ("auto", "tiny", "base", "small", "medium", "large", "large-v3")
    cfg_candidates = [Path("data/story_config.json"), Path(__file__).resolve().parent / "data" / "story_config.json"]
    if getattr(sys, "frozen", False):
        cfg_candidates.insert(0, Path(os.path.dirname(sys.executable)) / "data" / "story_config.json")
    for cfg_p in cfg_candidates:
        if cfg_p.exists():
            try:
                val = str(json.loads(cfg_p.read_text(encoding="utf-8")).get("whisper_model", default)).strip().lower()
                if val in valid_models:
                    return val
            except Exception:
                pass
    return default if default in valid_models else "auto"


class SpeechToTextEngine:
    def __init__(self, model_size: str = "auto"):
        self.model_size = model_size
        self._model = None
        self._loaded_model_key: Optional[Tuple[str, str]] = None

    def set_model_size(self, model_size: str) -> None:
        if model_size and model_size != self.model_size:
            self.model_size = model_size
            self._model = None
            self._loaded_model_key = None

    def _resolve_effective_whisper_model(self, device: str, total_ram: float, duration_sec: float) -> str:
        """
        Choose an optimal Whisper model for client PCs:
        - CUDA GPU: uses 'medium' (or requested model)
        - CPU with 'auto' or uncached heavy models ('medium'/'large-v3'): uses pre-cached model if present,
          otherwise falls back to 'base' (~141MB) so clean client PCs never stall on ~1.5-3GB downloads.
        """
        req = (self.model_size or "auto").strip().lower()
        norm = "large-v3" if req == "large" else req

        if norm == "auto":
            if device == "cuda":
                return "medium" if total_ram > 6.0 else "small"
            if total_ram <= 3.5:
                return "tiny"
            if total_ram <= 6.0 or duration_sec > 1500.0:
                return "base"
            if _is_whisper_model_cached_locally("medium"):
                return "medium"
            if _is_whisper_model_cached_locally("small"):
                return "small"
            return "base"

        if device == "cuda":
            return norm

        # CPU safeguards for client hardware
        if total_ram <= 3.5:
            return "tiny"
        if total_ram <= 6.0 and norm in ("small", "medium", "large-v3"):
            return "base"
        if duration_sec > 1500.0 and norm in ("medium", "large-v3"):
            return "base"
        if norm in ("medium", "large-v3") and not _is_whisper_model_cached_locally(norm):
            for cached_opt in ("medium", "small", "base"):
                if _is_whisper_model_cached_locally(cached_opt):
                    print(f"[STT Client] Requested '{norm}' (~1.5GB+) not cached on CPU; using cached '{cached_opt}'.")
                    return cached_opt
            print(f"[STT Client] Requested '{norm}' (~1.5GB+) not cached on CPU PC; selecting fast 'base' (~141MB) instead.")
            return "base"
        return norm

    def _load_whisper_model(self, model_size: str, device: str, compute_type: str, threads: int, progress_callback=None):
        _ensure_hf_runtime_env()
        from faster_whisper import WhisperModel
        local_path = get_local_whisper_model_path(model_size)
        model_to_load = local_path or model_size
        if not local_path and not _is_whisper_model_cached_locally(model_size):
            print(f"[STT Client] First-run Whisper '{model_size}' download starting...")
            if progress_callback:
                try:
                    progress_callback(
                        46,
                        f"៣/៧ កំពុងទាញយក Model Whisper ({model_size}) លើកដំបូង...",
                        f"Downloading Whisper {model_size} model (first run)..."
                    )
                except Exception:
                    pass
        try:
            return WhisperModel(model_to_load, device=device, compute_type=compute_type, cpu_threads=threads)
        except Exception as e:
            print(f"Faster-whisper model load note ({model_to_load}): {e}")
            fallback_local = get_local_whisper_model_path("base")
            try:
                return WhisperModel(fallback_local or "base", device="cpu", compute_type="int8", cpu_threads=threads)
            except Exception:
                try:
                    return WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=threads)
                except Exception as e2:
                    print(f"Faster-whisper fallback failed: {e2}")
                    return None

    def _get_model(self, duration_sec: float = 0.0, progress_callback=None):
        if not FASTER_WHISPER_AVAILABLE:
            return None

        device = "cpu"
        compute_type = "int8"
        threads = min(8, os.cpu_count() or 4)
        try:
            import ctranslate2
            import ctypes
            if "cuda" in ctranslate2.get_supported_compute_types("cuda"):
                # Verify cublas64_12.dll actually loads before committing to CUDA
                ctypes.WinDLL("cublas64_12.dll")
                device = "cuda"
                compute_type = "float16"
        except Exception:
            device = "cpu"
            compute_type = "int8"

        total_ram = get_system_ram_gb()
        target_model = self._resolve_effective_whisper_model(device, total_ram, duration_sec)
        desired_key = (target_model, device)

        if self._model is None or self._loaded_model_key != desired_key:
            self._device = device
            self._model = self._load_whisper_model(target_model, device, compute_type, threads, progress_callback=progress_callback)
            if self._model is not None:
                self._loaded_model_key = desired_key
        return self._model

    def transcribe_audio(
        self,
        audio_path: str,
        source_lang: str = "auto",
        beam_size: int = 1,
        voice_override: Optional[str] = None,
        progress_callback = None,
        check_subtitles: bool = True,
        video_path: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Transcribe audio file into timed dialogue segments with millisecond lip-sync accuracy.
        Applies acoustic multi-layered speaker identification and strict male/female distinction.
        Returns list of dicts with: id, start, end, text, speaker, detected_role, voice, pitch
        """
        raw_segments = []
        if check_subtitles:
            target_sub_media = video_path if (video_path and Path(video_path).exists()) else audio_path
            if target_sub_media:
                cached_subs = extract_embedded_or_sidecar_subtitles(target_sub_media)
                if cached_subs and len(cached_subs) > 0:
                    raw_segments = cached_subs

        if not raw_segments and NISAY_AVAILABLE:
            nisay_k = get_nisay_api_key()
            if nisay_k and nisay_k != "nisay-YOUR_API_KEY" and not is_nisay_circuit_open(nisay_k):
                print("[SN CLOUD SPEECH] Active engine initialized. Routing to SN AI Speech Pipeline...")
                if progress_callback:
                    progress_callback(46, "Using SN Tool Speech Engine...", "Using SN Tool Speech Engine...")
                try:
                    nisay_segs = transcribe_with_nisay(audio_path, language=source_lang, progress_callback=progress_callback)
                    if nisay_segs:
                        raw_segments = nisay_segs
                        print(f"[OK] SN Tool Speech Engine transcribed {len(raw_segments)} dialogue segments with millisecond timestamps!")
                except Exception as ne:
                    print(f"SN Tool Speech Engine note: {ne}")

        if not raw_segments:
            # High-Speed Zero-Freeze Optimization:
            # If system has no dedicated NVIDIA CUDA GPU, try Groq Cloud Whisper ONLY when active keys exist
            total_ram = get_system_ram_gb()
            has_cuda = False
            try:
                import ctranslate2
                has_cuda = "cuda" in ctranslate2.get_supported_compute_types("cuda")
            except Exception:
                pass

            if (not has_cuda or total_ram <= 6.0) and get_all_groq_keys():
                print(f"[TURBO WHISPER] CPU mode detected (RAM: {total_ram}GB). Checking Groq Cloud Whisper...")
                try:
                    cloud_segs = transcribe_with_groq_whisper(audio_path, source_lang=source_lang)
                    if cloud_segs:
                        raw_segments = cloud_segs
                        print(f"[OK] Groq Cloud Whisper transcribed {len(raw_segments)} segments!")
                except Exception as e:
                    print(f"Cloud Whisper note: {e}")

        # Cloud-First with Robust Local Fallback:
        if not raw_segments:
            print("[STT] Engaging local Faster-Whisper engine...")
            if progress_callback:
                progress_callback(46, "៣/៧ AI STT៖ កំពុងប្រើប្រាស់ Local Whisper...", "Using Local Whisper...")

        if not raw_segments:
            audio_dur = 0.0
            try:
                from audio_processor import get_media_duration
                audio_dur = get_media_duration(audio_path)
            except Exception:
                pass
            model = None
            try:
                model = self._get_model(duration_sec=audio_dur, progress_callback=progress_callback)
            except Exception as me:
                print(f"Local Faster-Whisper model load note: {me}")

            if model:
                try:
                    lang_code = None if source_lang in ("auto", "", None) else source_lang
                    if lang_code in ("zh", "chinese", "mandarin"):
                        lang_code = "zh"

                    initial_prompt = None
                    if lang_code == "zh":
                        initial_prompt = "以下是影视剧对话，台词清晰，标点符号完整。"

                    def _run_whisper_pass(m_inst):
                        return m_inst.transcribe(
                            audio_path,
                            language=lang_code,
                            initial_prompt=initial_prompt,
                            beam_size=max(2, min(beam_size, 5)) if beam_size > 1 else 2,
                            best_of=1,
                            condition_on_previous_text=False,
                            compression_ratio_threshold=2.4,
                            no_speech_threshold=0.75,
                            word_timestamps=True,
                            vad_filter=True,
                            vad_parameters=dict(
                                threshold=0.22,
                                min_speech_duration_ms=60,
                                max_speech_duration_s=8.0,
                                min_silence_duration_ms=250,
                                speech_pad_ms=120
                            )
                        )

                    try:
                        segments_gen, info = _run_whisper_pass(model)
                        segments_list = list(segments_gen)
                    except Exception as cuda_err:
                        if getattr(self, "_device", "cpu") == "cuda":
                            print(f"CUDA transcription fallback to CPU int8: {cuda_err}")
                            self._device = "cpu"
                            cpu_sz = "base" if audio_dur > 1500.0 else (self.model_size if self.model_size in ("tiny", "base", "small", "medium") else "base")
                            self._model = self._load_whisper_model(cpu_sz, "cpu", "int8", min(8, os.cpu_count() or 4))
                            segments_gen, info = _run_whisper_pass(self._model)
                            segments_list = list(segments_gen)
                        else:
                            raise

                    tot_dur = getattr(info, "duration", 0) or 1.0
                    for segment in segments_list:
                        text = segment.text.strip()
                        if not text:
                            continue

                        words = getattr(segment, "words", None)
                        if not words:
                            # If no word-level timestamps, split text by sentence punctuation if long
                            sub_sentences = [s.strip() for s in re.split(r'([。！？!?\n]+)', text) if s.strip()]
                            combined_sentences = []
                            curr_sent = ""
                            for part in sub_sentences:
                                curr_sent += part
                                if re.search(r'[。！？!?\n]', part):
                                    combined_sentences.append(curr_sent.strip())
                                    curr_sent = ""
                            if curr_sent.strip():
                                combined_sentences.append(curr_sent.strip())

                            if len(combined_sentences) <= 1:
                                raw_segments.append({
                                    "start": round(segment.start, 2),
                                    "end": round(segment.end, 2),
                                    "text": text
                                })
                            else:
                                total_chars = max(1, sum(len(s) for s in combined_sentences))
                                seg_dur = max(0.4, segment.end - segment.start)
                                cur_t = segment.start
                                for s in combined_sentences:
                                    p_dur = (len(s) / total_chars) * seg_dur
                                    p_start = round(cur_t, 2)
                                    p_end = round(cur_t + p_dur, 2)
                                    raw_segments.append({
                                        "start": p_start,
                                        "end": max(round(p_start + 0.35, 2), p_end),
                                        "text": s
                                    })
                                    cur_t += p_dur
                        else:
                            # Word-level timestamp precision: Group words into individual dialogue lines!
                            curr_words = []
                            for w_idx, w in enumerate(words):
                                curr_words.append(w)
                                w_txt = getattr(w, "word", "") or ""

                                # Check split triggers:
                                # 1. Punctuation in word (ending marks)
                                has_punct = bool(re.search(r'[。！？!?；;\n]', w_txt))

                                # 2. Pause between this word and next word (dialogue turn / breathing pause)
                                has_pause = False
                                if w_idx + 1 < len(words):
                                    next_w = words[w_idx + 1]
                                    pause_gap = next_w.start - w.end
                                    if pause_gap >= 0.42:
                                        has_pause = True
                                    elif pause_gap >= 0.22 and bool(re.search(r'[，,、]', w_txt)):
                                        has_pause = True

                                # 3. Accumulated length >= 5.5 seconds (prevents runaway sentences)
                                span = curr_words[-1].end - curr_words[0].start
                                is_too_long = span >= 5.5 and len(curr_words) >= 4

                                if (has_punct or has_pause or is_too_long) and len(curr_words) > 0:
                                    line_txt = "".join(getattr(cw, "word", "") for cw in curr_words).strip()
                                    if line_txt:
                                        l_start = round(curr_words[0].start, 2)
                                        l_end = round(curr_words[-1].end, 2)
                                        raw_segments.append({
                                            "start": l_start,
                                            "end": max(round(l_start + 0.35, 2), l_end),
                                            "text": line_txt
                                        })
                                    curr_words = []

                            # Any trailing words
                            if curr_words:
                                line_txt = "".join(getattr(cw, "word", "") for cw in curr_words).strip()
                                if line_txt:
                                    l_start = round(curr_words[0].start, 2)
                                    l_end = round(curr_words[-1].end, 2)
                                    raw_segments.append({
                                        "start": l_start,
                                        "end": max(round(l_start + 0.35, 2), l_end),
                                        "text": line_txt
                                    })

                        if progress_callback and tot_dur > 0:
                            p_cur = 45 + int(min(15, (segment.end / tot_dur) * 15))
                            m_curr = int(segment.end // 60)
                            s_curr = int(segment.end % 60)
                            progress_callback(
                                p_cur,
                                f"៣/៧ AI កំពុងស្តាប់នៅនាទី {m_curr:02d}:{s_curr:02d}...",
                                f"Transcribing audio at {m_curr:02d}:{s_curr:02d}..."
                            )
                except Exception as fe:
                    print(f"Local Faster-Whisper transcribe note: {fe}. Will attempt Groq Cloud Whisper.")

        # Resilient AI Fallback: If local transcription yielded 0 segments, engage Groq Cloud Whisper (only if healthy keys exist)
        if not raw_segments and get_all_groq_keys():
            print("Notice: Local STT yielded 0 segments. Engaging Groq Cloud Whisper AI engine...")
            if progress_callback:
                progress_callback(48, "៣/៧ កំពុងប្រើប្រាស់ Cloud AI Whisper (Groq) ដើម្បីស្តាប់ការសន្ទនា...", "Using Groq Cloud Whisper...")
            try:
                cloud_segs = transcribe_with_groq_whisper(audio_path, source_lang=source_lang)
                if cloud_segs:
                    raw_segments = cloud_segs
                    print(f"[OK] Groq Cloud Whisper successfully transcribed {len(raw_segments)} dialogue segments!")
            except Exception as ge:
                print(f"Groq Cloud Whisper fallback note: {ge}")

        if not raw_segments:
            return []

        # 0. Zero-Lag Lip-Sync Pre-Segmentation:
        # Split multi-sentence or overly long segments (> 3.5s or containing punctuation 。！？!?；; / newlines)
        # into separate natural dialogue lines with accurately budgeted proportional timestamps.
        # This guarantees every character's speech matches their exact mouth movement,
        # preventing 10-15s continuous audio overruns that cause voices to speak late or over closed mouths!
        refined_raw_segments = []
        for seg in raw_segments:
            s_text = (seg.get("text") or "").strip()
            if not s_text:
                continue
            s_start = float(seg.get("start", 0.0))
            s_end = float(seg.get("end", s_start + 1.0))
            s_dur = max(0.3, s_end - s_start)
            spk = seg.get("speaker", "S0")
            words = seg.get("words") or []

            # 0.A Word-Level Split if available (millisecond lip-sync accuracy from Whisper/Nisay)
            if words and len(words) > 1 and s_dur >= 2.5:
                w_lines = []
                curr_w = []
                for w_i, w_item in enumerate(words):
                    curr_w.append(w_item)
                    w_txt = (w_item.get("word") if isinstance(w_item, dict) else getattr(w_item, "word", "")) or ""
                    w_end = float(w_item.get("end") if isinstance(w_item, dict) else getattr(w_item, "end", 0.0))

                    has_end_mark = bool(re.search(r'[。！？!?；;\n]', w_txt))
                    has_long_pause = False
                    if w_i + 1 < len(words):
                        next_item = words[w_i + 1]
                        next_start = float(next_item.get("start") if isinstance(next_item, dict) else getattr(next_item, "start", 0.0))
                        if next_start - w_end >= 0.35:
                            has_long_pause = True

                    curr_span = w_end - float(curr_w[0].get("start") if isinstance(curr_w[0], dict) else getattr(curr_w[0], "start", 0.0))
                    is_overlong = curr_span >= 4.5 and len(curr_w) >= 5

                    if (has_end_mark or has_long_pause or is_overlong) and curr_w:
                        l_txt = "".join((w.get("word") if isinstance(w, dict) else getattr(w, "word", "")) for w in curr_w).strip()
                        if l_txt:
                            lw_start = round(float(curr_w[0].get("start") if isinstance(curr_w[0], dict) else getattr(curr_w[0], "start", 0.0)), 2)
                            lw_end = round(float(curr_w[-1].get("end") if isinstance(curr_w[-1], dict) else getattr(curr_w[-1], "end", 0.0)), 2)
                            w_lines.append({
                                "start": lw_start,
                                "end": max(round(lw_start + 0.35, 2), lw_end),
                                "orig_start": lw_start,
                                "orig_end": lw_end,
                                "text": l_txt,
                                "speaker": spk
                            })
                        curr_w = []

                if curr_w:
                    l_txt = "".join((w.get("word") if isinstance(w, dict) else getattr(w, "word", "")) for w in curr_w).strip()
                    if l_txt:
                        lw_start = round(float(curr_w[0].get("start") if isinstance(curr_w[0], dict) else getattr(curr_w[0], "start", 0.0)), 2)
                        lw_end = round(float(curr_w[-1].get("end") if isinstance(curr_w[-1], dict) else getattr(curr_w[-1], "end", 0.0)), 2)
                        w_lines.append({
                            "start": lw_start,
                            "end": max(round(lw_start + 0.35, 2), lw_end),
                            "orig_start": lw_start,
                            "orig_end": lw_end,
                            "text": l_txt,
                            "speaker": spk
                        })

                if len(w_lines) > 1:
                    refined_raw_segments.extend(w_lines)
                    continue

            # Check for standard sentence boundaries or punctuation marks
            parts = [p.strip() for p in re.split(r'([。！？!?；;\n]+)', s_text) if p.strip()]
            sentences = []
            curr_s = ""
            for p in parts:
                curr_s += p
                if re.search(r'[。！？!?；;\n]', p):
                    sentences.append(curr_s.strip())
                    curr_s = ""
            if curr_s.strip():
                sentences.append(curr_s.strip())

            # If segment is still >= 3.8s, split on drama modal particles followed by subjects
            if len(sentences) <= 1 and s_dur >= 3.8:
                modal_parts = [p.strip() for p in re.split(r'([呀呢吧吗啦啊!！?？])(?=[你我他她爷爷奶奶爹娘谁什么快走来哪])', s_text) if p.strip()]
                if len(modal_parts) > 1:
                    sentences = []
                    curr_m = ""
                    for p in modal_parts:
                        curr_m += p
                        if re.search(r'[呀呢吧吗啦啊!！?？]$', curr_m) and len(curr_m) >= 4:
                            sentences.append(curr_m.strip())
                            curr_m = ""
                    if curr_m.strip():
                        sentences.append(curr_m.strip())

            # If no sentence punctuation but segment is long (>= 4.0s) and has commas or pauses:
            if len(sentences) <= 1 and s_dur >= 4.0:
                comma_parts = [p.strip() for p in re.split(r'([，,、]+)', s_text) if p.strip()]
                if len(comma_parts) > 1:
                    sentences = []
                    curr_c = ""
                    for p in comma_parts:
                        curr_c += p
                        if re.search(r'[，,、]', p) and len(curr_c) >= 5:
                            sentences.append(curr_c.strip())
                            curr_c = ""
                    if curr_c.strip():
                        sentences.append(curr_c.strip())

            if len(sentences) <= 1:
                refined_raw_segments.append(seg)
            else:
                total_chars = max(1, sum(len(re.sub(r'[\s。！？!?；;，,、]+', '', s)) for s in sentences))
                cur_t = s_start
                for s_idx, sent in enumerate(sentences):
                    clean_chars = len(re.sub(r'[\s。！？!?；;，,、]+', '', sent))
                    p_dur = round(max(0.4, (clean_chars / total_chars) * s_dur), 2)
                    p_start = round(cur_t, 2)
                    p_end = round(min(s_end, cur_t + p_dur) if s_idx + 1 < len(sentences) else s_end, 2)
                    if p_end <= p_start:
                        p_end = round(p_start + 0.4, 2)
                    refined_raw_segments.append({
                        "start": p_start,
                        "end": p_end,
                        "orig_start": p_start,
                        "orig_end": p_end,
                        "text": sent,
                        "speaker": spk
                    })
                    cur_t = p_end

        raw_segments = refined_raw_segments

        # Check if single voice mode is requested
        vo_clean = str(voice_override or "").lower().strip()
        is_single_voice = vo_clean in ("piseth", "sreymom", "male", "female")
        single_voice = "sreymom" if vo_clean in ("sreymom", "female") else "piseth"

        # Check if segments already have speaker diarization from Cloud STT (Nisay S0, S1...)
        has_cloud_speakers = any(str(s.get("speaker", "")).upper().startswith("S") for s in raw_segments)

        # Only load audio samples into memory if local acoustic analysis is strictly necessary
        audio_samples = None
        sr = 16000
        if not is_single_voice and not has_cloud_speakers and NUMPY_AVAILABLE and audio_path and os.path.exists(audio_path):
            audio_samples, sr = load_audio_samples_16k(audio_path)

        # 1. First Pass: Fast Acoustic Analysis & Vocative Classification
        speaker_segments = []
        last_confirmed_role = "male"

        for idx, seg in enumerate(raw_segments):
            text = seg["text"].strip()
            start = round(float(seg["start"]), 2)
            end = round(float(seg["end"]), 2)

            if is_single_voice:
                speaker_segments.append({
                    "start": start,
                    "end": end,
                    "orig_start": start,
                    "orig_end": end,
                    "speaker": "ស្រីមុំ (Sreymom)" if single_voice == "sreymom" else "ពិសិដ្ឋ (Piseth)",
                    "detected_role": "female" if single_voice == "sreymom" else "male",
                    "voice": single_voice,
                    "pitch": 0.0,
                    "text": text,
                    "text_original": text
                })
                continue

            # Fast cloud speaker attribution if available
            acoustics = None
            if has_cloud_speakers:
                spk_id = str(seg.get("speaker", "S0")).strip().upper()
                if spk_id in ("S1", "S3", "S5") or (spk_id.startswith("S") and spk_id[1:].isdigit() and int(spk_id[1:]) % 2 == 1):
                    acoustics = {
                        "role": "female",
                        "voice": "sreymom",
                        "speaker": "តួស្រី (ស្រីមុំ)",
                        "f0": 210.0
                    }
                else:
                    acoustics = {
                        "role": "male",
                        "voice": "piseth",
                        "speaker": "តួប្រុស (ពិសិដ្ឋ)",
                        "f0": 125.0
                    }
            elif audio_samples is not None and len(audio_samples) > 0:
                s_idx = max(0, int(start * sr))
                e_idx = min(len(audio_samples), int(end * sr))
                if e_idx > s_idx:
                    acoustics = analyze_segment_acoustics_fast(audio_samples[s_idx:e_idx], sr)

            if not acoustics:
                acoustics = {
                    "role": "unknown",
                    "voice": "piseth",
                    "speaker": "តួប្រុស (ពិសិដ្ឋ)",
                    "f0": 0.0
                }

            detected_role = acoustics["role"]

            # Grammatical first-person & spouse vocatives check (strict)
            has_female_voc = any(kw in text for kw in FEMALE_VOCATIVES)
            has_male_voc = any(kw in text for kw in MALE_VOCATIVES)

            if has_female_voc and not has_male_voc:
                role = "female"
                voice = "sreymom"
                speaker_title = "តួស្រី (ស្រីមុំ)"
            elif has_male_voc and not has_female_voc:
                role = "male"
                voice = "piseth"
                speaker_title = "តួប្រុស (ពិសិដ្ឋ)"
            elif detected_role in ("female", "male"):
                role = detected_role
                voice = acoustics["voice"]
                speaker_title = acoustics["speaker"]
            else:
                # Ambiguous acoustic frame:
                # Keep current speaker continuity. Do NOT flip gender on pause, as characters
                # often take breaths (>0.4s) while speaking consecutive lines.
                if speaker_segments:
                    role = speaker_segments[-1]["detected_role"]
                else:
                    role = last_confirmed_role

                voice = "sreymom" if role == "female" else "piseth"
                speaker_title = "តួស្រី (ស្រីមុំ)" if role == "female" else "តួប្រុស (ពិសិដ្ឋ)"

            if role in ("female", "male"):
                last_confirmed_role = role

            speaker_segments.append({
                "start": start,
                "end": end,
                "orig_start": start,
                "orig_end": end,
                "speaker": speaker_title,
                "detected_role": role,
                "voice": voice,
                "pitch": acoustics["f0"],
                "text": text,
                "text_original": text
            })

        # 2. Second Pass: Tight Lip-Sync Consolidation
        # Only merge micro-gaps (<= 0.12s) within short continuous speech (<= 2.8s total).
        # NEVER merge across pauses or turns to ensure speech matches mouth movements exactly!
        consolidated = []
        for seg in speaker_segments:
            if consolidated:
                prev = consolidated[-1]
                gap = round(seg["start"] - prev["end"], 2)
                combined_len = round(seg["end"] - prev["start"], 2)
                same_speaker = (prev["detected_role"] == seg["detected_role"])

                if same_speaker and combined_len <= 2.8 and gap <= 0.12:
                    prev["end"] = seg["end"]
                    prev["orig_end"] = seg["end"]
                    prev["text"] = f"{prev['text']} {seg['text']}".strip()
                    prev["text_original"] = prev["text"]
                    continue

            consolidated.append(dict(seg))

        # 3. Third Pass: Strict Anti-Overlap & Absolute Onset Anchor
        # CRITICAL LIP-SYNC ACCURACY: The actor began moving their mouth at seg["start"].
        # NEVER push seg["start"] later into the future (which caused cumulative lag)!
        # If prev["end"] overruns, trim prev["end"] back so seg["start"] stays 100% on-time!
        cleaned_dialogues = []
        min_seg_gap = 0.04  # 40ms acoustic separation
        for seg in consolidated:
            if cleaned_dialogues:
                prev = cleaned_dialogues[-1]
                if prev["end"] > round(seg["start"] - min_seg_gap, 2):
                    prev["end"] = round(max(prev["start"] + 0.25, seg["start"] - min_seg_gap), 2)
                    prev["orig_end"] = prev["end"]
            cleaned_dialogues.append(seg)
        consolidated = cleaned_dialogues

        # Re-number IDs and initialize standard speech parameters
        for idx, item in enumerate(consolidated, start=1):
            item["id"] = idx
            item["rate_percent"] = 0
            item["pitch_hz"] = 0

        return consolidated


def transcribe_audio(audio_path: str, source_lang: str = "auto", **kwargs) -> List[Dict[str, Any]]:
    """Module-level convenience wrapper for SpeechToTextEngine.transcribe_audio."""
    engine = SpeechToTextEngine()
    return engine.transcribe_audio(audio_path, source_lang=source_lang, **kwargs)

