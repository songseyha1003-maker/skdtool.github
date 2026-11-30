"""
AI Viral Facebook & TikTok Movie Recap Engine & Storyteller Hook Generator
"""
import re
import random
from typing import List, Dict, Any, Optional

VIRAL_KHMER_HOOKS = {
    "drama_revenge": [
        "កុំទាន់អាលរំលង! រឿងរ៉ាវរបស់យុវជនម្នាក់នេះនឹងធ្វើឱ្យអ្នកស្មានមិនដល់...",
        "មនុស្សគ្រប់គ្នាមើលងាយគាត់ថាជាអ្នកក្រ ប៉ុន្តែការពិតគាត់គឺជាមហាសេដ្ឋីលាក់មុខ!",
        "៣ ឆ្នាំក្រោយមក គាត់បានត្រលប់មកវិញជាមួយអំណាច និងការសងសឹកដ៏កក្រើក!"
    ],
    "romance_emotional": [
        "រឿងស្នេហាដ៏កម្សត់មួយនេះ បានធ្វើឱ្យមនុស្សរាប់លាននាក់ស្រក់ទឹកភ្នែក...",
        "ទោះបីជាពិភពលោកទាំងមូលប្រឆាំង ក៏បងនៅតែជ្រើសរើសការពារអូនជានិច្ច!",
        "តើអ្នកធ្លាប់ស្រលាញ់មនុស្សម្នាក់ដែលមិនអាចនៅក្បែរគ្នាបានដែរទេ?"
    ],
    "action_suspense": [
        "ត្រៀមខ្លួនឱ្យហើយ! នេះគឺជាឈុតឆាកប្រយុទ្ធដ៏រំភើបញាប់ញ័រដែលអ្នកមិនដែលបានឃើញពីមុនមក!",
        "ពេលវេលានៅសល់តែ ៦០ វិនាទីប៉ុណ្ណោះ តើពួកគេអាចគេចផុតពីគ្រោះថ្នាក់នេះបានដែរឬទេ?",
        "កុំភ្លេចដកដង្ហើម ព្រោះសាច់រឿងបន្ទាប់ពីនេះនឹងធ្វើឱ្យអ្នករំភើបស្ទើរគាំងបេះដូង!"
    ],
    "comedy_funny": [
        "ធានាថាមើលហើយមិនសើច មិនយកលុយទេបងប្អូន!",
        "គ្រាន់តែជួបគ្នាថ្ងៃដំបូងសោះ តួឯកប្រុសស្រីរបស់យើងបានបង្កភាពចលាចលពេញក្រុង!",
        "តោះមកមើលរឿងកំប្លែងសើចចុកពោះប្រចាំថ្ងៃទាំងអស់គ្នា!"
    ]
}

VIRAL_KHMER_OUTROS = [
    "តើអ្នកទាំងអស់គ្នាគិតថាតួឯករបស់យើងនឹងដោះស្រាយរឿងនេះយ៉ាងណា? កុំភ្លេចចុច Like & Follow ដើម្បីរង់ចាំទស្សនាភាគ ២ ទាំងអស់គ្នា!",
    "សាច់រឿងភាគទីមួយត្រូវបានបញ្ចប់ត្រឹមនេះ! សូមជួយចុច Share ម្នាក់មួយដើម្បីទទួលបានភាគបន្តភ្លាមៗ!",
    "តើអ្នកយល់យ៉ាងណាដែរចំពោះរឿងមួយនេះ? សូមបញ្ចេញមតិនៅខាងក្រោម!"
]


class RecapEngine:
    @staticmethod
    def get_hooks(genre: str = "drama_revenge") -> List[str]:
        """Get pre-curated viral hooks for selected genre."""
        return VIRAL_KHMER_HOOKS.get(genre, VIRAL_KHMER_HOOKS["drama_revenge"])

    @staticmethod
    def inject_viral_hook(dialogues: List[Dict[str, Any]], hook_text: str, voice: str = "piseth") -> List[Dict[str, Any]]:
        """Prepend a viral hook to the dialogue script and shift timestamps."""
        hook_item = {
            "id": 1,
            "start": 0.0,
            "end": 3.5,
            "speaker": "អ្នកសម្រាយ (Viral Hook)",
            "text_original": hook_text,
            "text_km": hook_text,
            "voice": voice,
            "rate_percent": 5,
            "pitch_hz": 0
        }
        
        # Shift existing dialogues by 3.8s
        shifted = []
        for idx, item in enumerate(dialogues, start=2):
            item_copy = dict(item)
            item_copy["id"] = idx
            item_copy["start"] = round(item.get("start", 0) + 3.8, 2)
            item_copy["end"] = round(item.get("end", 3.0) + 3.8, 2)
            shifted.append(item_copy)

        return [hook_item] + shifted

    @staticmethod
    def inject_viral_outro(dialogues: List[Dict[str, Any]], outro_text: Optional[str] = None, voice: str = "piseth") -> List[Dict[str, Any]]:
        """Append a call-to-action outro (Like & Follow for Part 2)."""
        outro = outro_text or random.choice(VIRAL_KHMER_OUTROS)
        last_end = dialogues[-1].get("end", 10.0) if dialogues else 0.0
        
        outro_item = {
            "id": len(dialogues) + 1,
            "start": round(last_end + 0.5, 2),
            "end": round(last_end + 4.5, 2),
            "speaker": "អ្នកសម្រាយ (Call To Action)",
            "text_original": outro,
            "text_km": outro,
            "voice": voice,
            "rate_percent": 0,
            "pitch_hz": 0
        }
        return list(dialogues) + [outro_item]

    @staticmethod
    def build_structured_khmer_recap(
        transcript_or_dialogues: Any,
        drama_title: str = "",
        genre: str = "drama_revenge",
        voice: str = "piseth"
    ) -> str:
        """
        Structured Movie Recap Storyteller fallback when Cloud Chat LLMs are unavailable/403.
        Preserves full story beats across the entire transcript (zero 500-char truncation)
        and weaves them into Hook -> Act Transitions -> Outro ready for TTS & subtitles.
        """
        raw_lines: List[str] = []
        already_km: Dict[int, str] = {}

        def _clean_ts(s: str) -> str:
            return re.sub(r'^\s*\[\s*\d+(?:\.\d+)?s?\s*\]\s*', '', str(s or '')).strip()

        if isinstance(transcript_or_dialogues, list):
            for d in transcript_or_dialogues:
                if not isinstance(d, dict):
                    t = _clean_ts(str(d))
                    if t:
                        raw_lines.append(t)
                    continue
                km_txt = _clean_ts(d.get("text_km") or "")
                src_txt = _clean_ts(d.get("text_original") or d.get("text") or "")
                chosen = km_txt if (km_txt and not re.search(r'[\u4e00-\u9fff]', km_txt)) else (src_txt or km_txt)
                if chosen:
                    idx_pos = len(raw_lines)
                    raw_lines.append(chosen)
                    if re.search(r'[\u1780-\u17ff]', chosen) and not re.search(r'[\u4e00-\u9fff]', chosen):
                        already_km[idx_pos] = chosen
        else:
            for ln in str(transcript_or_dialogues or "").splitlines():
                t = _clean_ts(ln)
                if t:
                    idx_pos = len(raw_lines)
                    raw_lines.append(t)
                    if re.search(r'[\u1780-\u17ff]', t) and not re.search(r'[\u4e00-\u9fff]', t):
                        already_km[idx_pos] = t

        # Deduplicate consecutive identical lines while preserving story order & km mapping
        dedup_lines: List[str] = []
        dedup_km: Dict[int, str] = {}
        prev_norm = ""
        for idx_pos, ln in enumerate(raw_lines):
            norm = re.sub(r'\s+', ' ', ln).strip()
            if not norm or norm == prev_norm:
                continue
            prev_norm = norm
            new_idx = len(dedup_lines)
            dedup_lines.append(ln)
            if idx_pos in already_km:
                dedup_km[new_idx] = already_km[idx_pos]

        # Evenly sample up to 120 key lines on multi-hour transcripts so the full arc is covered
        max_beats = 120
        if len(dedup_lines) > max_beats:
            step = len(dedup_lines) / float(max_beats)
            sampled_indices = sorted({min(len(dedup_lines) - 1, int(i * step)) for i in range(max_beats)})
            sampled_lines = [dedup_lines[i] for i in sampled_indices]
            sampled_km = {k_i: dedup_km[orig_i] for k_i, orig_i in enumerate(sampled_indices) if orig_i in dedup_km}
        else:
            sampled_lines = dedup_lines
            sampled_km = dedup_km

        # Batch-translate lines (and CJK title if present) that are not yet Khmer
        clean_title = re.sub(r'\s+', ' ', str(drama_title or "")).strip().strip('"\'“”«»《》 ')
        need_title_trans = bool(clean_title and re.search(r'[\u4e00-\u9fff]', clean_title))

        to_trans_indices = [i for i in range(len(sampled_lines)) if i not in sampled_km]
        if to_trans_indices or need_title_trans:
            to_trans_texts = [sampled_lines[i] for i in to_trans_indices]
            if need_title_trans:
                to_trans_texts.append(clean_title)
            translated_batch: List[str] = []
            try:
                from nisay_translate import _google_fallback_batch
                translated_batch = _google_fallback_batch(to_trans_texts)
            except Exception as fb_err:
                print(f"Recap batch translate fallback note: {fb_err}")
            if need_title_trans and len(translated_batch) > len(to_trans_indices):
                t_km = str(translated_batch[-1] or "").strip().strip('"\'“”«»《》 ')
                if t_km and not re.search(r'[\u4e00-\u9fff]', t_km):
                    clean_title = t_km
                translated_batch = translated_batch[:-1]
            for i_pos, km_res in zip(to_trans_indices, translated_batch):
                km_s = str(km_res or "").strip().strip('"\'“” ')
                if km_s and not re.search(r'[\u4e00-\u9fff]', km_s):
                    sampled_km[i_pos] = km_s

        # Build clean narrative beats
        beats: List[str] = []
        for i in range(len(sampled_lines)):
            b = (sampled_km.get(i) or sampled_lines[i] or "").strip().strip('"\'“” ')
            b = re.sub(r'\s+', ' ', b).strip()
            if not b:
                continue
            if b[-1] not in ("។", "?", "!", "…", ".", "៖"):
                b = b + "។"
            beats.append(b)

        hook = random.choice(VIRAL_KHMER_HOOKS.get(genre, VIRAL_KHMER_HOOKS["drama_revenge"]))
        outro = random.choice(VIRAL_KHMER_OUTROS)

        sections: List[str] = [hook]
        if clean_title and clean_title != "រឿងភាគខ្លី" and not re.search(r'[\u4e00-\u9fff]', clean_title):
            sections.append(f"សូមស្វាគមន៍មកកាន់ការសម្រាយសាច់រឿង «{clean_title}» ទាំងអស់គ្នា។")

        if not beats:
            sections.append("សាច់រឿងភាគដ៏ជក់ចិត្តនេះ បង្ហាញពីការតស៊ូ អាថ៌កំបាំង និងការផ្លាស់ប្តូរជីវិតដែលស្មានមិនដល់។")
        elif len(beats) <= 4:
            sections.append("ដំបូងឡើយ " + " ".join(beats))
        else:
            # Group into 3-4 story acts with smooth Cambodian storyteller transitions
            n = len(beats)
            cuts = [0, max(1, int(n * 0.30)), max(2, int(n * 0.65)), max(3, int(n * 0.85)), n]
            act_intros = [
                "នៅពេលចាប់ផ្ដើមដំបូង ",
                "បន្ទាប់ពីនោះមក សាច់រឿងកាន់តែតឹងតែងឡើង៖ ",
                "អ្វីដែលស្មានមិនដល់នោះគឺ ",
                "ឈានដល់ដំណាក់កាលកំពូលចុងក្រោយ៖ "
            ]
            for a_idx in range(4):
                seg_beats = beats[cuts[a_idx]:cuts[a_idx + 1]]
                if seg_beats:
                    sections.append(act_intros[a_idx] + " ".join(seg_beats))

        sections.append(outro)
        return "\n\n".join(sections)

    @staticmethod
    def generate_ai_movie_recap(
        transcript_or_dialogues: Any,
        drama_title: str = "",
        genre: str = "drama_revenge",
        voice: str = "piseth"
    ) -> str:
        """
        Generate complete viral Cambodian Facebook & TikTok Movie Recap script (សម្រាយសាច់រឿង)
        using Cloud AI when available, with full structured Khmer storytelling fallback.
        """
        try:
            from nisay_translate import generate_gemini_recap_script
            res = generate_gemini_recap_script(
                transcript_or_dialogues=transcript_or_dialogues,
                drama_title=drama_title,
                genre=genre,
                voice=voice
            )
            if res and str(res).strip():
                return str(res).strip()
        except Exception as e:
            print(f"RecapEngine AI generation note: {e}")
        return RecapEngine.build_structured_khmer_recap(
            transcript_or_dialogues=transcript_or_dialogues,
            drama_title=drama_title,
            genre=genre,
            voice=voice
        )

    @staticmethod
    def format_recap_script_into_timed_dialogues(
        recap_text: str,
        total_duration: float,
        voice: str = "piseth"
    ) -> List[Dict[str, Any]]:
        """
        Split an AI-generated Movie Recap story into evenly paced, timed spoken segments
        ready for neural voice synthesis (TTS) and video subtitle burn-in.
        Fits all sentences (Hook + Body + Outro) proportionally within total_duration.
        """
        lines = [line.strip() for line in str(recap_text or "").splitlines() if line.strip()]
        clean_sentences: List[str] = []
        for line in lines:
            if line.startswith("<") or line.startswith("---") or line.startswith("**ចំណងជើង") or "តន្ត្រី" in line:
                continue
            cleaned = re.sub(r'^[\U0001F300-\U0001FAFF\u2600-\u27BF\s\-•]+', '', line)
            cleaned = re.sub(r'[*#_~`\[\]()]', '', cleaned).strip()
            if not cleaned:
                continue
            parts = re.split(r'([។?!៖\n]+)', cleaned)
            cur = ""
            for p in parts:
                cur += p
                if any(punct in p for punct in ("។", "?", "!", "\n")) and len(cur.strip()) >= 12:
                    clean_sentences.append(cur.strip())
                    cur = ""
            if cur.strip() and len(cur.strip()) >= 4:
                clean_sentences.append(cur.strip())

        if not clean_sentences:
            fallback_line = str(recap_text or "").strip()[:160]
            if fallback_line:
                clean_sentences = [fallback_line]
            else:
                return []

        safe_total = max(10.0, float(total_duration or 60.0))
        lead_pad = 0.4
        tail_pad = 0.4
        avail_total = max(6.0, safe_total - lead_pad - tail_pad)

        est_durs = [max(1.8, min(7.5, len(s) * 0.11)) for s in clean_sentences]
        gap = 0.25 if len(clean_sentences) > 1 else 0.0
        total_gaps = gap * max(0, len(clean_sentences) - 1)
        if total_gaps > avail_total * 0.25 and len(clean_sentences) > 1:
            gap = (avail_total * 0.18) / (len(clean_sentences) - 1)
            total_gaps = gap * (len(clean_sentences) - 1)

        speech_budget = max(4.0, avail_total - total_gaps)
        sum_est = max(0.1, sum(est_durs))
        scale = min(1.0, speech_budget / sum_est)

        rate_boost = 0
        if scale < 0.85:
            rate_boost = min(18, max(3, int(round((1.0 / max(0.35, scale) - 1.0) * 35))))

        results = []
        cur_t = lead_pad
        speaker_label = "អ្នកសម្រាយ (Recap Host - Piseth)" if voice == "piseth" else "អ្នកសម្រាយ (Recap Host - Sreymom)"
        for i, (s_text, e_dur) in enumerate(zip(clean_sentences, est_durs), start=1):
            dur = max(0.9, e_dur * scale)
            end_t = round(min(safe_total - 0.1, cur_t + dur), 2)
            results.append({
                "id": i,
                "start": round(cur_t, 2),
                "end": max(round(cur_t + 0.6, 2), end_t),
                "speaker": speaker_label,
                "text_original": s_text,
                "text_km": s_text,
                "voice": voice,
                "rate_percent": rate_boost,
                "pitch_hz": 0
            })
            cur_t = round(end_t + gap, 2)

        return results
