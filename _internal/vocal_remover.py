import os
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Dict, Any, Tuple, Optional
from audio_processor import get_ffmpeg_path, get_silent_kwargs

CACHE_DIR = Path("cache/audio_separation")
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _probe_mean_volume_db(audio_path: Path, start_sec: int) -> float:
    """Measure short-window mean volume in dB via FFmpeg volumedetect."""
    probe_cmd = [
        get_ffmpeg_path(),
        "-nostdin",
        "-ss", str(start_sec),
        "-t", "5",
        "-i", str(audio_path),
        "-af", "volumedetect",
        "-f", "null",
        "-"
    ]
    p_res = subprocess.run(
        probe_cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        **get_silent_kwargs()
    )
    for line in (p_res.stderr or "").splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except Exception:
                pass
    return -50.0


def _spectral_vocal_suppress_wav(in_wav: Path, out_bgm_wav: Path) -> bool:
    """
    Streaming STFT Mid-Side Wiener Vocal Suppression in pure NumPy.
    Eliminates centered actor dialogue AND its stereo room-reverb bleed (120Hz-7.8kHz)
    while keeping wide-stereo BGM instruments, bass, and ambient SFX intact.
    Processes audio in 12-second streaming blocks (<25MB RAM even on 2-hour movies).
    """
    try:
        import numpy as np
    except ImportError:
        return False

    try:
        # Decode any input WAV/audio safely to 16-bit 48kHz stereo PCM stream via FFmpeg
        with wave.open(str(in_wav), "rb") as wf:
            sr = wf.getframerate()
            nch = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            total_frames = wf.getnframes()

        if sampwidth != 2 or total_frames < 1024:
            return False

        # Probe overall Mid vs Side balance on up to first 30s to classify dual-mono vs stereo
        probe_frames = min(total_frames, sr * 30)
        with wave.open(str(in_wav), "rb") as wf_p:
            raw_p = wf_p.readframes(probe_frames)
        arr_p = np.frombuffer(raw_p, dtype=np.int16).astype(np.float32)
        if nch == 2:
            arr_p = arr_p.reshape(-1, 2)
            m_p = 0.5 * (arr_p[:, 0] + arr_p[:, 1])
            s_p = 0.5 * (arr_p[:, 0] - arr_p[:, 1])
            is_mono = (float(np.sqrt(np.mean(s_p ** 2))) / (float(np.sqrt(np.mean(m_p ** 2))) + 1e-6)) < 0.03
        else:
            is_mono = True

        n_fft = 2048
        hop = 512
        win = np.hanning(n_fft).astype(np.float32)
        freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
        vocal_band = (freqs >= 120.0) & (freqs <= 7800.0)
        sub_band = freqs < 120.0
        air_band = freqs > 7800.0

        m_gain_stereo = np.where(sub_band, 0.75, np.where(air_band, 0.25, 0.0)).astype(np.float32)[None, :]
        m_gain_mono = np.where(vocal_band, 0.03, np.where(sub_band, 0.65, 0.25)).astype(np.float32)[None, :]

        def _read_stereo_chunk(wf_obj, max_frames: int):
            raw = wf_obj.readframes(max_frames)
            if not raw:
                return np.zeros(0, dtype=np.float32), np.zeros(0, dtype=np.float32)
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            if nch == 2:
                arr = arr.reshape(-1, 2)
                return arr[:, 0], arr[:, 1]
            return arr, arr

        block_frames = sr * 12
        overlap_pad = n_fft

        with wave.open(str(in_wav), "rb") as wf_in, wave.open(str(out_bgm_wav), "wb") as wf_out:
            wf_out.setnchannels(2)
            wf_out.setsampwidth(2)
            wf_out.setframerate(sr)

            prev_tail_L = np.zeros(overlap_pad, dtype=np.float32)
            prev_tail_R = np.zeros(overlap_pad, dtype=np.float32)
            cL, cR = _read_stereo_chunk(wf_in, block_frames)

            while len(cL) > 0:
                cur_len = len(cL)
                next_L, next_R = _read_stereo_chunk(wf_in, block_frames)

                if len(next_L) >= overlap_pad:
                    look_L, look_R = next_L[:overlap_pad], next_R[:overlap_pad]
                else:
                    pad_n = overlap_pad - len(next_L)
                    look_L = np.pad(next_L, (0, pad_n))
                    look_R = np.pad(next_R, (0, pad_n))

                L_blk = np.concatenate([prev_tail_L, cL, look_L])
                R_blk = np.concatenate([prev_tail_R, cR, look_R])

                M_blk = 0.5 * (L_blk + R_blk)
                S_blk = 0.5 * (L_blk - R_blk)

                blk_total = len(M_blk)
                out_L = np.zeros(blk_total, dtype=np.float32)
                out_R = np.zeros(blk_total, dtype=np.float32)
                win_acc = np.zeros(blk_total, dtype=np.float32)

                starts = np.arange(0, blk_total - n_fft + 1, hop)
                for b0 in range(0, len(starts), 512):
                    b_starts = starts[b0:b0 + 512]
                    idx_mat = b_starts[:, None] + np.arange(n_fft)[None, :]
                    Mf = np.fft.rfft(M_blk[idx_mat] * win[None, :], axis=1)
                    Sf = np.fft.rfft(S_blk[idx_mat] * win[None, :], axis=1)

                    if is_mono:
                        Mf_clean = Mf * m_gain_mono
                        Sf_clean = np.zeros_like(Sf)
                    else:
                        mag_m = np.abs(Mf)
                        mag_s = np.abs(Sf)
                        mag_m_sm = 0.25 * np.roll(mag_m, 1, axis=1) + 0.5 * mag_m + 0.25 * np.roll(mag_m, -1, axis=1)
                        mag_s_sm = 0.25 * np.roll(mag_s, 1, axis=1) + 0.5 * mag_s + 0.25 * np.roll(mag_s, -1, axis=1)

                        vb_m_rms = np.sqrt(np.mean(mag_m[:, vocal_band] ** 2, axis=1, keepdims=True))
                        vb_s_rms = np.sqrt(np.mean(mag_s[:, vocal_band] ** 2, axis=1, keepdims=True)) + 1e-6
                        frame_ms_ratio = vb_m_rms / vb_s_rms

                        bin_ratio = mag_m_sm / (mag_s_sm + 1e-6)
                        s_gate_bin = 1.0 / (1.0 + np.power(np.maximum(0.0, bin_ratio / 1.15), 4.0))
                        s_gate_frm = 1.0 / (1.0 + np.power(np.maximum(0.0, frame_ms_ratio / 2.2), 3.0))
                        s_gate = np.clip(s_gate_bin * (0.25 + 0.75 * s_gate_frm), 0.004, 1.0).astype(np.float32)

                        s_gain = np.where(vocal_band[None, :], s_gate, 1.0).astype(np.float32)
                        Mf_clean = Mf * m_gain_stereo
                        Sf_clean = Sf * s_gain

                    m_rec = np.fft.irfft(Mf_clean, n=n_fft, axis=1)
                    s_rec = np.fft.irfft(Sf_clean, n=n_fft, axis=1)
                    l_rec = (m_rec + s_rec) * win[None, :]
                    r_rec = (m_rec - s_rec) * win[None, :]

                    for k, st in enumerate(b_starts):
                        out_L[st:st + n_fft] += l_rec[k]
                        out_R[st:st + n_fft] += r_rec[k]
                        win_acc[st:st + n_fft] += win ** 2

                valid = win_acc > 1e-6
                out_L[valid] /= win_acc[valid]
                out_R[valid] /= win_acc[valid]

                # Emit exact 1-to-1 sample span for current chunk (0 frame drift across boundaries)
                em_L = out_L[overlap_pad:overlap_pad + cur_len]
                em_R = out_R[overlap_pad:overlap_pad + cur_len]
                em_i16 = np.clip(np.stack([em_L, em_R], axis=1), -32767.0, 32767.0).astype(np.int16)
                wf_out.writeframes(em_i16.tobytes())

                # Preserve exact trailing overlap_pad raw samples as left context for next chunk
                prev_tail_L = np.concatenate([prev_tail_L, cL])[-overlap_pad:]
                prev_tail_R = np.concatenate([prev_tail_R, cR])[-overlap_pad:]
                cL, cR = next_L, next_R

        return out_bgm_wav.exists() and out_bgm_wav.stat().st_size > 1000
    except Exception as e:
        print(f"Spectral vocal removal fallback note: {e}")
        return False


def separate_vocals_and_bgm(
    input_audio_path: str,
    output_dir: Optional[str] = None
) -> Tuple[str, str]:
    """
    Separate input audio into:
    1. bgm_audio_path: Background Music & Sound Effects track with centered vocals and stereo vocal reverb suppressed.
    2. vocals_audio_path: Isolated Dialogue vocal track.
    Returns (bgm_audio_path, vocals_audio_path).
    """
    in_p = Path(input_audio_path)
    if not in_p.exists():
        raise FileNotFoundError(f"Input audio not found: {input_audio_path}")

    target_dir = Path(output_dir) if output_dir else CACHE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    bgm_output = target_dir / f"{in_p.stem}_bgm.wav"
    vocals_output = target_dir / f"{in_p.stem}_vocals.wav"

    # 1. Primary Engine: Streaming STFT Mid-Side Wiener Spectral Vocal Suppression
    spectral_ok = False
    if in_p.suffix.lower() == ".wav":
        spectral_ok = _spectral_vocal_suppress_wav(in_p, bgm_output)

    # 2. FFmpeg Fallback if input isn't PCM WAV or NumPy spectral pass failed
    if not spectral_ok:
        stereo_phase_filter = (
            "stereotools=mlev=0.0:slev=1.0,"
            "highpass=f=35,lowpass=f=14000,"
            "equalizer=f=350:t=q:w=1.4:g=-14,"
            "equalizer=f=1050:t=q:w=1.8:g=-20,"
            "equalizer=f=2200:t=q:w=1.8:g=-20,"
            "equalizer=f=3600:t=q:w=1.8:g=-16"
        )
        mono_speech_notch_filter = (
            "highpass=f=40,lowpass=f=14000,"
            "equalizer=f=350:t=q:w=1.4:g=-22,"
            "equalizer=f=1050:t=q:w=1.8:g=-30,"
            "equalizer=f=2100:t=q:w=1.8:g=-30,"
            "equalizer=f=3400:t=q:w=1.8:g=-24"
        )

        cmd_bgm = [
            get_ffmpeg_path(),
            "-nostdin",
            "-y",
            "-threads", str(min(4, max(1, (os.cpu_count() or 2) - 1))),
            "-i", str(in_p),
            "-af", stereo_phase_filter,
            "-acodec", "pcm_s16le",
            "-ar", "44100",
            "-ac", "2",
            str(bgm_output)
        ]
        proc_bgm = subprocess.run(cmd_bgm, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", timeout=3600, **get_silent_kwargs())

        need_fallback = False
        if proc_bgm.returncode != 0 or not bgm_output.exists() or bgm_output.stat().st_size < 1000:
            need_fallback = True
        else:
            try:
                m_db = _probe_mean_volume_db(bgm_output, 12)
                if m_db < -60.0:
                    m_db2 = _probe_mean_volume_db(bgm_output, 28)
                    if m_db2 < -60.0:
                        need_fallback = True
            except Exception:
                pass

        if need_fallback:
            cmd_bgm_fallback = [
                get_ffmpeg_path(),
                "-nostdin",
                "-y",
                "-threads", str(min(4, max(1, (os.cpu_count() or 2) - 1))),
                "-i", str(in_p),
                "-af", mono_speech_notch_filter,
                "-acodec", "pcm_s16le",
                "-ar", "44100",
                "-ac", "2",
                str(bgm_output)
            ]
            proc_fb = subprocess.run(cmd_bgm_fallback, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", timeout=3600, **get_silent_kwargs())
            if proc_fb.returncode != 0 or not bgm_output.exists():
                shutil.copy2(str(in_p), str(bgm_output))

    # Vocal isolation filter: Extract center channel dialogue and suppress stereo BGM
    vocal_filter = (
        "pan=1c|c0=0.5*c0+0.5*c1,"
        "highpass=f=80,lowpass=f=4500,"
        "equalizer=f=1200:t=q:w=1.5:g=3,"
        "equalizer=f=2500:t=q:w=1.5:g=2"
    )
    cmd_voc = [
        get_ffmpeg_path(),
        "-nostdin",
        "-y",
        "-threads", str(min(4, max(1, (os.cpu_count() or 2) - 1))),
        "-i", str(in_p),
        "-af", vocal_filter,
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        str(vocals_output)
    ]
    proc_voc = subprocess.run(cmd_voc, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600, **get_silent_kwargs())
    if proc_voc.returncode != 0 or not vocals_output.exists() or vocals_output.stat().st_size < 1000:
        cmd_fallback = [
            get_ffmpeg_path(),
            "-nostdin",
            "-y",
            "-threads", str(min(4, max(1, (os.cpu_count() or 2) - 1))),
            "-i", str(in_p),
            "-af", "highpass=f=80,lowpass=f=4500",
            "-acodec", "pcm_s16le",
            "-ar", "16000",
            str(vocals_output)
        ]
        subprocess.run(cmd_fallback, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600, **get_silent_kwargs())

    return str(bgm_output), str(vocals_output)
