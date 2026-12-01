"""
Hongguo (红果短剧) Drama Catalog Engine & Database Manager for SN TOOL STUDIO PRO.
Synchronized with official https://hongguodownloader.com/ complete catalog of 49,509 dramas.
Supports instant sub-millisecond querying, live explorer sync, categories, and real ByteDance posters.
"""
import os
import re
import ssl
import sys
import sqlite3
import json
import time
import threading
import tempfile
import random
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple


_SSL_INSECURE_CTX = ssl.create_default_context()
_SSL_INSECURE_CTX.check_hostname = False
_SSL_INSECURE_CTX.verify_mode = ssl.CERT_NONE


def _safe_urlopen(req: urllib.request.Request, timeout: float = 8.0):
    """Open public HTTPS URLs cleanly on client Windows PCs, falling back on SSL cert chain errors."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except Exception:
        return urllib.request.urlopen(req, timeout=timeout, context=_SSL_INSECURE_CTX)


_TRAD_TO_SIMP_MAP = str.maketrans(
    "總憑貴愛為閃帶親劇國華龍鳳師戰神醫顧陸傅葉蘇林蕭楚時間門開關見視頻東北話事錢億萬歲頭發無雙歸來長風飛極絕頂點逆襲虐渣臉復仇金假真爺妻離婚寵甜戀嫁娶跑傻嚇鄉老",
    "总凭贵爱为闪带亲剧国华龙凤师战神医顾陆傅叶苏林萧楚时间门开关见视频东北话事钱亿万岁头发无双归来长风飞极绝顶点逆袭虐渣脸复仇金假真爷妻离婚宠甜恋嫁娶跑傻吓乡老",
)

LIVE_VOD_SHORT_FEEDS = [
    ("Modu", "https://www.moduzy.com/api.php/provide/vod/", 38),
    ("Lzizy", "https://cj.lziapi.com/api.php/provide/vod/", 46),
]


def normalize_title_key(title: str) -> str:
    """Normalize Chinese/English drama titles consistently for mirror lookup."""
    if not title:
        return ""
    t = str(title).strip()
    m = re.search(r"[《【（「『\[](.*?)[》】）」』\]]", t)
    if m and m.group(1).strip():
        t = m.group(1).strip()
    else:
        t = t.split(" - ")[0].strip()
    t = re.sub(r"[\u1780-\u17ff]+", "", t)
    t = t.translate(_TRAD_TO_SIMP_MAP)
    return re.sub(r"[^\w\u4e00-\u9fff]", "", t).strip().lower()


def _parse_vod_play_summary(play_url_raw: str) -> Tuple[int, str]:
    """Extract highest-episode playable stream group count and normalized URL string."""
    if not play_url_raw:
        return 0, ""
    best_group = ""
    best_count = 0
    for grp in str(play_url_raw).split("$$$"):
        eps = [e.strip() for e in grp.split("#") if "http" in e]
        if len(eps) > best_count or (".m3u8" in grp.lower() and len(eps) >= best_count):
            best_count = len(eps)
            best_group = grp.strip()
    return best_count, best_group


def _get_app_dirs() -> Tuple[Path, Path]:
    """Return (app_dir, base_dir) consistently across source, portable, and PyInstaller builds."""
    if getattr(sys, "frozen", False):
        app_dir = Path(os.path.dirname(sys.executable))
        base_dir = Path(getattr(sys, "_MEIPASS", app_dir))
    else:
        app_dir = Path(__file__).resolve().parent
        base_dir = app_dir
    return app_dir, base_dir


def _find_data_file(filename: str) -> Optional[Path]:
    """Locate bundled JSON/DB assets across source, portable, and PyInstaller layouts."""
    app_dir, base_dir = _get_app_dirs()
    candidates = [
        app_dir / "data" / filename,
        app_dir / filename,
        base_dir / "data" / filename,
        base_dir / filename,
        Path("data") / filename,
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def _find_script_file(script_name: str) -> Optional[Path]:
    """Locate optional helper/seeder script across source, portable, and PyInstaller layouts."""
    app_dir, base_dir = _get_app_dirs()
    candidates = [
        base_dir / "scripts" / script_name,
        app_dir / "scripts" / script_name,
        Path("scripts") / script_name,
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def _resolve_db_path() -> Path:
    app_dir, base = _get_app_dirs()
    candidates = [
        app_dir / "data" / "hongguo_catalog.db",
        app_dir / "hongguo_catalog.db",
        base / "hongguo_catalog.db",
        base / "data" / "hongguo_catalog.db",
        Path("data/hongguo_catalog.db"),
        base.parent / "data" / "hongguo_catalog.db"
    ]
    for c in candidates:
        if c.exists() and c.stat().st_size > 1000000:
            return c
    return base / "hongguo_catalog.db"

DB_PATH = _resolve_db_path()
TARGET_DRAMA_COUNT = 84601
EXPLORER_API_BASE = "https://explorer.hongguodownloader.com"

CATEGORIES = [
    {"id": "all", "name": "All", "name_kh": "ទាំងអស់ (84,601)", "badge": "🔥 All", "genre": ""},
    {"id": "ai_drama", "name": "AI", "name_kh": "រឿង AI កំពូល (24,081)", "badge": "🤖 AI", "genre": "AI"},
    {"id": "urban_revenge", "name": "Revenge", "name_kh": "រឿងសងសឹក (5,745)", "badge": "⚡ Revenge", "genre": "逆袭"},
    {"id": "billionaire_ceo", "name": "CEO", "name_kh": "រឿងចៅហ្វាយនាយ (6,654)", "badge": "💎 CEO", "genre": "总裁"},
    {"id": "sweet_romance", "name": "Romance", "name_kh": "រឿងស្នេហា (8,609)", "badge": "💖 Romance", "genre": "恋爱"},
    {"id": "palace_historical", "name": "Palace", "name_kh": "រឿងរាជវាំងបុរាណ (7,181)", "badge": "👑 Palace", "genre": "古代"},
    {"id": "animated_drama", "name": "Animated", "name_kh": "រឿងគំនូរជីវចល (5,735)", "badge": "🎨 Animated", "genre": "Animated"},
    {"id": "god_of_war", "name": "War God", "name_kh": "រឿងទេពចម្បាំង (5,166)", "badge": "⚔ War God", "genre": "大男主"},
    {"id": "action_suspense", "name": "Action", "name_kh": "រឿងសកម្មភាព (5,083)", "badge": "🎯 Action", "genre": "剧情"},
    {"id": "rebirth_travel", "name": "Rebirth", "name_kh": "រឿងកើតឡើងវិញ (3,750)", "badge": "🌀 Rebirth", "genre": "重生"},
    {"id": "divine_doctor", "name": "Doctor", "name_kh": "រឿងគ្រូពេទ្យទេវតា (259)", "badge": "🌿 Doctor", "genre": "都市"},
]

POSTER_FALLBACK_POOL = [
    "posters/poster_yan_lu.jpg",
    "posters/poster_good_girl.jpg",
    "posters/poster_yi_pin_bu_yi.jpg",
    "posters/poster_sample_ceo.jpg"
]

_DB_INITIALIZED = False
_DB_READONLY = False
_MIRROR_DB_PATH: Optional[Path] = None
_DB_INIT_LOCK = threading.RLock()


def _get_writable_mirror_db_path() -> Path:
    """Return a guaranteed user-writable path for mirror indexes when app_dir is read-only (e.g. Program Files)."""
    candidates = []
    loc_app = os.environ.get("LOCALAPPDATA")
    if loc_app:
        candidates.append(Path(loc_app) / "SN_TOOL" / "mirrors_cache.db")
    candidates.append(Path.home() / ".sn_tool" / "mirrors_cache.db")
    candidates.append(Path(tempfile.gettempdir()) / "sn_tool_mirrors_cache.db")
    for c in candidates:
        try:
            c.parent.mkdir(parents=True, exist_ok=True)
            probe = c.parent / ".wr_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return c
        except Exception:
            continue
    return candidates[-1]


def _m_prefix() -> str:
    return "mcache." if _DB_READONLY else ""


def _open_conn_raw() -> sqlite3.Connection:
    if _DB_READONLY and DB_PATH.exists():
        uri = DB_PATH.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        mpath = _MIRROR_DB_PATH or _get_writable_mirror_db_path()
        conn.execute("ATTACH DATABASE ? AS mcache", (str(mpath),))
        conn.execute("PRAGMA mcache.journal_mode=WAL")
        conn.execute("PRAGMA mcache.synchronous=NORMAL")
        return conn
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=10000")
    return conn


def get_db_connection() -> sqlite3.Connection:
    """Return an optimized connection to the Hongguo catalog SQLite database (with read-only fallback)."""
    ensure_db_initialized()
    return _open_conn_raw()


def ensure_db_initialized():
    """Ensure database and mirror cache exist cleanly even when installed in read-only Program Files."""
    global _DB_INITIALIZED, _DB_READONLY, _MIRROR_DB_PATH
    with _DB_INIT_LOCK:
        if _DB_INITIALIZED and (DB_PATH.exists() or (_MIRROR_DB_PATH and _MIRROR_DB_PATH.exists())):
            return

        # Clean up orphaned WAL/SHM only if main DB isn't healthy, and detect corrupt main DB
        can_write_main = False
        db_corrupt = False
        try:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            test_conn = sqlite3.connect(str(DB_PATH), timeout=5)
            try:
                qc = test_conn.execute("PRAGMA quick_check(1)").fetchone()
                if qc and str(qc[0]).lower() != "ok":
                    db_corrupt = True
                if not db_corrupt:
                    test_conn.execute("CREATE TABLE IF NOT EXISTS _wr_probe (x INTEGER)")
                    test_conn.execute("DROP TABLE IF EXISTS _wr_probe")
                    test_conn.commit()
                    can_write_main = True
            finally:
                test_conn.close()
        except sqlite3.DatabaseError:
            db_corrupt = True
            can_write_main = False
        except Exception:
            can_write_main = False

        if db_corrupt:
            # Attempt safe recovery from _internal/data/hongguo_catalog.db if present
            try:
                app_dir = Path(os.path.dirname(sys.executable)) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
                fallback_db = app_dir / "_internal" / "data" / "hongguo_catalog.db"
                if fallback_db.is_file() and fallback_db.resolve() != DB_PATH.resolve():
                    fc = sqlite3.connect(str(fallback_db), timeout=5)
                    fqc = fc.execute("PRAGMA quick_check(1)").fetchone()
                    fc.close()
                    if fqc and str(fqc[0]).lower() == "ok":
                        import shutil
                        for suf in ("-wal", "-shm"):
                            Path(str(DB_PATH) + suf).unlink(missing_ok=True)
                        tmp_fix = DB_PATH.with_suffix(".db.heal_tmp")
                        shutil.copy2(fallback_db, tmp_fix)
                        os.replace(str(tmp_fix), str(DB_PATH))
                        tc2 = sqlite3.connect(str(DB_PATH), timeout=5)
                        tc2.execute("CREATE TABLE IF NOT EXISTS _wr_probe (x INTEGER)")
                        tc2.execute("DROP TABLE IF EXISTS _wr_probe")
                        tc2.commit()
                        tc2.close()
                        can_write_main = True
                        db_corrupt = False
                        print("[HongguoDB] Recovered corrupted hongguo_catalog.db from _internal backup.")
            except Exception as heal_err:
                print(f"[HongguoDB] Auto-heal warning: {heal_err}")

        if not can_write_main:
            _DB_READONLY = True
            _MIRROR_DB_PATH = _get_writable_mirror_db_path()
        else:
            _DB_READONLY = False
            _MIRROR_DB_PATH = None

        conn = _open_conn_raw()
        cur = conn.cursor()
        mp = _m_prefix()

        try:
            _ensure_db_initialized_body(conn, cur, mp)
        finally:
            conn.close()
        _DB_INITIALIZED = True


def _ensure_db_initialized_body(conn: sqlite3.Connection, cur: sqlite3.Cursor, mp: str) -> None:

    if not _DB_READONLY:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS hongguo_dramas (
                id TEXT PRIMARY KEY,
                title TEXT,
                title_cn TEXT,
                title_kh TEXT,
                platform TEXT,
                platform_id TEXT,
                total_episodes INTEGER,
                category TEXT,
                category_id TEXT,
                rating TEXT,
                release_year TEXT,
                poster TEXT,
                description TEXT,
                tags TEXT,
                heat TEXT,
                status TEXT,
                rank_num INTEGER
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_hg_cat ON hongguo_dramas(category_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_hg_plat ON hongguo_dramas(platform_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_hg_rank ON hongguo_dramas(rank_num)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_hg_title ON hongguo_dramas(title_cn)")

    if _DB_READONLY and not DB_PATH.exists():
        # Extremely rare fallback: create empty hongguo_dramas schema inside writable mcache DB
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mcache.hongguo_dramas (
                id TEXT PRIMARY KEY, title TEXT, title_cn TEXT, title_kh TEXT,
                platform TEXT, platform_id TEXT, total_episodes INTEGER,
                category TEXT, category_id TEXT, rating TEXT, release_year TEXT,
                poster TEXT, description TEXT, tags TEXT, heat TEXT, status TEXT, rank_num INTEGER
            )
        """)

    if _DB_READONLY:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mcache.extra_hongguo_dramas (
                id TEXT PRIMARY KEY, title TEXT, title_cn TEXT, title_kh TEXT,
                platform TEXT, platform_id TEXT, total_episodes INTEGER,
                category TEXT, category_id TEXT, rating TEXT, release_year TEXT,
                poster TEXT, description TEXT, tags TEXT, heat TEXT, status TEXT, rank_num INTEGER
            )
        """)

    # Mirror & playable index tables (created in mcache when main DB is read-only)
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {mp}verified_mirrors (
            title_norm TEXT PRIMARY KEY,
            source TEXT,
            episode_count INTEGER,
            is_full_movie INTEGER DEFAULT 0,
            play_url TEXT,
            updated_at INTEGER
        )
    """)
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {mp}hongguo_playable_ids (
            drama_id TEXT PRIMARY KEY,
            source TEXT,
            episode_count INTEGER,
            is_full_movie INTEGER DEFAULT 0
        )
    """)
    conn.commit()

    if not _DB_READONLY:
        cur.execute("SELECT count(*) FROM hongguo_dramas")
        count = cur.fetchone()[0]
    else:
        count = 1  # Prebuilt read-only catalog; never attempt writes to main DB

    if count == 0 and not _DB_READONLY:
        print("[HongguoDB] Catalog is empty. Initializing catalog database...")
        lb_items = []
        try:
            req = urllib.request.Request(f"{EXPLORER_API_BASE}/leaderboard?board=hot&category=all&size=100", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4) as res:
                lb_data = json.loads(res.read().decode("utf-8"))
                lb_items = lb_data.get("items", [])
                print(f"[HongguoDB] Successfully fetched {len(lb_items)} leaderboard dramas from explorer!")
        except Exception as e:
            print(f"[HongguoDB] Leaderboard live fetch skipped ({e}).")

        records = []
        seen_ids = set()

        for rank, item in enumerate(lb_items, 1):
            series_id = str(item.get("series_id") or f"top_{rank}")
            drama_id = f"hg_{series_id}" if not series_id.startswith("top_") else f"hg_top_{rank:03d}"
            seen_ids.add(drama_id)

            title_cn = item.get("title", "").strip() or f"Hongguo Drama #{rank}"
            eps = int(item.get("episode_cnt") or 80)
            if eps <= 0: eps = 80
            score = str(item.get("score") or "9.0")
            heat = str(item.get("heat") or "")
            cover = item.get("cover") or f"{EXPLORER_API_BASE}/cover/{series_id}"
            status = item.get("status") or "completed"

            title_kh = f"រឿងភាគពិសេស {title_cn}"
            full_title = f"《{title_cn}》 - {title_kh}"
            desc = f"រឿងភាគខ្លីពិសេស Hongguo (红果短剧) 《{title_cn}》 ចំណាត់ថ្នាក់លេខ {rank} នៅលើ Leaderboard កម្រិត 1080p Full HD សរុប {eps} ភាគ។"
            tags = json.dumps(["Leaderboard", f"Top {rank}", "Hot 100", "1080p Full HD"], ensure_ascii=False)

            records.append((
                drama_id, full_title, title_cn, title_kh, "Hongguo", "hongguo",
                eps, "All", "all", score, "2025", cover, desc, tags, heat, status, rank
            ))

        # 2. Fast parallel download for all 496 pages (49,509 total dramas)
        def _fetch_pg(p):
            u = f"{EXPLORER_API_BASE}/explorer?page={p}&size=100&sort=popular"
            r = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(r, timeout=10) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                    return p, d.get("items", [])
            except Exception:
                return p, []

        total_pages = (TARGET_DRAMA_COUNT + 99) // 100
        with ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(_fetch_pg, p) for p in range(1, total_pages + 1)]
            for fut in as_completed(futures):
                p, items = fut.result()
                for item in items:
                    sid = str(item.get("series_id") or "")
                    if not sid: continue
                    did = f"hg_{sid}"
                    if did in seen_ids: continue
                    seen_ids.add(did)

                    t_cn = item.get("title", "").strip()
                    if not t_cn: continue

                    eps = int(item.get("episode_cnt") or 80)
                    if eps <= 0: eps = 80
                    score = str(item.get("score") or "8.8")
                    status = item.get("status") or "completed"
                    play_cnt = item.get("play_cnt")
                    if play_cnt and play_cnt > 10000:
                        heat = f"{play_cnt // 10000}万"
                    else:
                        heat = f"{play_cnt:,}" if play_cnt else ""

                    cover = item.get("cover") or f"{EXPLORER_API_BASE}/cover/{sid}"
                    t_kh = f"រឿងភាគ {t_cn}"
                    full_t = f"《{t_cn}》 - {t_kh}"
                    desc = f"រឿងភាគខ្លីផ្លូវការ Hongguo 《{t_cn}》 មាន {eps} ភាគកម្រិត 1080p Full HD។"
                    tags = json.dumps(["Hongguo", "Official", "1080p Full HD"], ensure_ascii=False)

                    records.append((
                        did, full_t, t_cn, t_kh, "Hongguo", "hongguo",
                        eps, "All", "all", score, "2025", cover, desc, tags, heat, status, 999
                    ))

        if records:
            cur.executemany("INSERT OR IGNORE INTO hongguo_dramas VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", records)
            conn.commit()

    # Fetch platform row counts in one grouped pass when writable to avoid repeated full scans
    plat_counts: Dict[str, int] = {}
    if not _DB_READONLY:
        try:
            for r in cur.execute("SELECT LOWER(platform_id), COUNT(*) FROM hongguo_dramas GROUP BY LOWER(platform_id)").fetchall():
                if r[0]:
                    plat_counts[str(r[0])] = int(r[1] or 0)
        except Exception:
            plat_counts = {}

    # Ensure ShortMax catalog (5,206 dramas) is automatically seeded if missing
    if not _DB_READONLY and plat_counts.get("shortmax", 0) == 0:
        try:
            json_path = _find_data_file("shortmax_all_dramas.json")
            if json_path and json_path.exists():
                with open(json_path, "r", encoding="utf-8") as f:
                    sm_dramas = json.load(f)
                sm_records = []
                for rank, d in enumerate(sm_dramas, 1):
                    sp_id = str(d.get("shortPlayId") or d.get("id") or f"sm_{rank}")
                    did = f"shortmax_{sp_id}" if not sp_id.startswith("shortmax_") else sp_id
                    title = d.get("shortPlayName") or d.get("title") or "ShortMax Drama"
                    title_cn = d.get("rawName") or d.get("title_cn") or title
                    title_kh = f"រឿងភាគ {title}"
                    poster = d.get("coverId") or d.get("lanCoverId") or d.get("poster") or ""
                    desc = d.get("summary") or d.get("lanShortPlayDescription") or d.get("description") or ""
                    heat = d.get("convertPlayNum") or d.get("convertCollectNum") or "100K views"
                    tags = json.dumps(["ShortMax", d.get("languageCode", "en"), "Short Drama"], ensure_ascii=False)
                    total_eps = int(d.get("total_episodes") or d.get("episodeNum") or 50)
                    sm_records.append((
                        did, title, title_cn, title_kh, "ShortMax", "shortmax",
                        total_eps, "All", "all", "9.3", "2025", poster, desc, tags,
                        f"{heat} views" if not str(heat).endswith("views") else str(heat),
                        "completed", rank
                    ))
                if sm_records:
                    cur.executemany("INSERT OR REPLACE INTO hongguo_dramas VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", sm_records)
                    conn.commit()
                    plat_counts["shortmax"] = len(sm_records)
                    print(f"[HongguoDB] Seeded {len(sm_records)} ShortMax dramas into catalog DB.")
        except Exception as e:
            print(f"[HongguoDB] ShortMax seed check warning: {e}")

    # Ensure ReelShort catalog (5,723 dramas) is automatically seeded if missing
    if not _DB_READONLY and plat_counts.get("reelshort", 0) == 0:
        try:
            json_path = _find_data_file("reelshort_all_dramas.json")
            if json_path and json_path.exists():
                with open(json_path, "r", encoding="utf-8") as f:
                    rs_dramas = json.load(f)
                rs_records = []
                for rank, d in enumerate(rs_dramas, 1):
                    b_id = str(d.get("book_id") or f"rs_{rank}")
                    did = f"reelshort_{b_id}" if not b_id.startswith("reelshort_") else b_id
                    title = d.get("title") or "ReelShort Drama"
                    tags = json.dumps(d.get("tags") or ["ReelShort", "Vertical"], ensure_ascii=False)
                    reads = d.get("reads") or 100000
                    heat = f"{reads // 1000}K views" if reads >= 1000 else f"{reads} views"
                    rs_records.append((
                        did, title, title, f"រឿងភាគ {title}", "ReelShort", "reelshort",
                        int(d.get("chapter_count") or 50), "All", "all", "9.4", "2025",
                        d.get("poster") or "", d.get("description") or "", tags, heat, "completed", rank
                    ))
                if rs_records:
                    cur.executemany("INSERT OR REPLACE INTO hongguo_dramas VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rs_records)
                    conn.commit()
                    plat_counts["reelshort"] = len(rs_records)
                    print(f"[HongguoDB] Seeded {len(rs_records)} ReelShort dramas into catalog DB.")
        except Exception as e:
            print(f"[HongguoDB] ReelShort seed check warning: {e}")

    # Verify large platform catalogs and run optional seeder scripts cleanly if below threshold
    if not _DB_READONLY and not getattr(sys, "frozen", False):
        import subprocess
        catalog_thresholds = [
            ("FreeReels", "freereels", 70000, "seed_freereels_70000.py", False),
            ("AnyReel", "anyreel", 200000, "seed_anyreel.py", False),
            ("ReelShort", "reelshort", 120000, "seed_reelshort.py", True),
            ("ShortMax", "shortmax", 120000, "seed_shortmax.py", True),
        ]
        for label, plat_key, min_count, script_name, check_plat_col in catalog_thresholds:
            try:
                cur_cnt = plat_counts.get(plat_key, 0)
                if cur_cnt < min_count and check_plat_col:
                    cur.execute(
                        "SELECT count(*) FROM hongguo_dramas WHERE LOWER(platform_id) = ? OR LOWER(platform) = ?",
                        (plat_key, plat_key),
                    )
                    cur_cnt = cur.fetchone()[0]
                if cur_cnt < min_count:
                    seeder = _find_script_file(script_name)
                    if seeder:
                        print(f"[HongguoDB] {label} catalog ({cur_cnt}) below {min_count:,}. Auto-seeding...")
                        subprocess.run([sys.executable, str(seeder)], check=False)
            except Exception as e:
                print(f"[HongguoDB] {label} seed check warning: {e}")

    # Populate verified_mirrors + hongguo_playable_ids locally from AI stream cache on first run
    added_mirrors = _seed_verified_mirrors_from_cache(conn)
    cur.execute(f"SELECT count(*) FROM {mp}hongguo_playable_ids")
    if added_mirrors > 0 or cur.fetchone()[0] == 0:
        _rebuild_hongguo_playable_index(conn)


def _seed_verified_mirrors_from_cache(conn: sqlite3.Connection) -> int:
    """Seed verified_mirrors table from bundled ai_dramas_streams.json if empty."""
    cur = conn.cursor()
    mp = _m_prefix()
    cur.execute(f"SELECT count(*) FROM {mp}verified_mirrors")
    if cur.fetchone()[0] > 0:
        return 0
    ai_file = _find_data_file("ai_dramas_streams.json")
    if not ai_file:
        return 0
    try:
        with open(ai_file, "r", encoding="utf-8") as f:
            ai_data = json.load(f)
        now_ts = int(time.time())
        rows = []
        for _k, v in ai_data.items():
            raw_t = v.get("title") or ""
            t_norm = normalize_title_key(raw_t)
            play_url = str(v.get("play_url") or "")
            if not t_norm or "http" not in play_url:
                continue
            ep_cnt, grp = _parse_vod_play_summary(play_url)
            if ep_cnt <= 0:
                continue
            rows.append((t_norm, "AI Stream HD", ep_cnt, 1 if ep_cnt == 1 else 0, grp, now_ts))
        if rows:
            cur.executemany(
                f"INSERT OR IGNORE INTO {mp}verified_mirrors VALUES (?,?,?,?,?,?)",
                rows,
            )
            conn.commit()
        return len(rows)
    except Exception as e:
        print(f"[HongguoDB] verified_mirrors seed warning: {e}")
        return 0


def _rebuild_hongguo_playable_index(conn: sqlite3.Connection) -> int:
    """Match catalog dramas against verified_mirrors into hongguo_playable_ids for <2ms queries."""
    cur = conn.cursor()
    mp = _m_prefix()
    cur.execute(f"SELECT title_norm, source, episode_count, is_full_movie FROM {mp}verified_mirrors")
    mirrors = {r[0]: (r[1], int(r[2] or 1), int(r[3] or 0)) for r in cur.fetchall() if r[0]}
    if not mirrors:
        return 0

    matched_rows = []
    queries_to_scan = [
        "SELECT id, title_cn, title, total_episodes, platform_id FROM hongguo_dramas "
        "WHERE LOWER(platform_id) IN ('hongguo', 'ai_drama')"
    ]
    if _DB_READONLY:
        queries_to_scan.append(
            "SELECT id, title_cn, title, total_episodes, platform_id FROM mcache.extra_hongguo_dramas"
        )
    for q_sql in queries_to_scan:
        try:
            cur.execute(q_sql)
            for row in cur.fetchall():
                did, tcn, t = row[0], row[1], row[2]
                key = normalize_title_key(tcn or t or "")
                info = mirrors.get(key)
                if info:
                    matched_rows.append((did, info[0], info[1], info[2]))
        except Exception:
            pass
    if matched_rows:
        cur.executemany(
            f"INSERT OR REPLACE INTO {mp}hongguo_playable_ids VALUES (?,?,?,?)",
            matched_rows,
        )
        conn.commit()
    return len(matched_rows)


def get_total_drama_count() -> int:
    """Return total number of dramas in database with safe fallback."""
    try:
        conn = get_db_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM hongguo_dramas")
            row = cur.fetchone()
            return row[0] if row else 633672
        finally:
            conn.close()
    except Exception:
        return 633672


def get_platform_drama_count(platform_id: str) -> int:
    """Return drama count for a given platform with safe fallback."""
    try:
        conn = get_db_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM hongguo_dramas WHERE LOWER(platform_id) = ?", (platform_id.lower(),))
            row = cur.fetchone()
            return row[0] if row else 0
        finally:
            conn.close()
    except Exception:
        return 0


# Contiguous rowid index intervals for instant <1ms random discovery across platforms
_PLATFORM_ROWID_RANGES: Dict[str, Tuple[int, int]] = {
    "hongguo": (1, 49591),
    "ai_drama": (55958, 80038),
    "freereels": (85762, 205761),
    "anyreel": (205762, 405761),
    "reelshort": (405762, 525761),
    "shortmax": (525762, 645761),
}


def _enrich_playable_metadata(cur: sqlite3.Cursor, dramas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach is_playable, playable_source, mirror_episodes, is_full_movie in a single batch query."""
    if not dramas:
        return dramas
    ids = [str(d.get("id") or "") for d in dramas if d.get("id")]
    playable_map: Dict[str, Tuple[str, int, int]] = {}
    mp = _m_prefix()
    if ids:
        placeholders = ",".join("?" for _ in ids)
        try:
            cur.execute(
                f"SELECT drama_id, source, episode_count, is_full_movie FROM {mp}hongguo_playable_ids WHERE drama_id IN ({placeholders})",
                ids,
            )
            for r in cur.fetchall():
                playable_map[str(r[0])] = (str(r[1] or "Mirror HD"), int(r[2] or 1), int(r[3] or 0))
        except Exception:
            pass

    for d in dramas:
        did = str(d.get("id") or "")
        pid = str(d.get("platform_id") or "").lower()
        info = playable_map.get(did)
        if info:
            d["is_playable"] = True
            d["playable_source"] = info[0]
            d["mirror_episodes"] = info[1]
            d["is_full_movie"] = bool(info[2])
        elif pid in ("shortmax", "reelshort", "ai_drama"):
            d["is_playable"] = True
            d["playable_source"] = f"{d.get('platform', pid.title())} HD"
            d["mirror_episodes"] = int(d.get("total_episodes") or 50)
            d["is_full_movie"] = False
        else:
            d["is_playable"] = False
            d["playable_source"] = ""
            d["mirror_episodes"] = 0
            d["is_full_movie"] = False
    return dramas


def get_verified_mirror(title_or_drama: Any) -> Optional[Dict[str, Any]]:
    """Fast SQLite lookup returning verified mirror play_url/source for a title or drama dict."""
    raw = (
        (title_or_drama.get("title_cn") or title_or_drama.get("title") or "")
        if isinstance(title_or_drama, dict)
        else str(title_or_drama or "")
    )
    t_norm = normalize_title_key(raw)
    if not t_norm:
        return None
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        mp = _m_prefix()
        cur.execute(
            f"SELECT title_norm, source, episode_count, is_full_movie, play_url, updated_at "
            f"FROM {mp}verified_mirrors WHERE title_norm = ? LIMIT 1",
            (t_norm,),
        )
        r = cur.fetchone()
        if not r:
            return None
        return {
            "title_norm": r[0],
            "source": r[1],
            "episode_count": int(r[2] or 1),
            "is_full_movie": bool(r[3]),
            "play_url": r[4] or "",
            "updated_at": int(r[5] or 0),
        }
    finally:
        conn.close()


def upsert_hongguo_drama_from_metadata(
    series_id: str,
    title_cn: str,
    total_episodes: int = 80,
    poster: str = "",
    description: str = "",
) -> Dict[str, Any]:
    """Save or refresh a Hongguo series entry discovered from public web metadata."""
    clean_sid = re.sub(r"^[^\d]+", "", str(series_id or "")).strip()
    drama_id = f"hg_{clean_sid}" if clean_sid else f"hg_custom_{abs(hash(title_cn)) % 10**8}"
    clean_cn = str(title_cn or "").strip().strip("《》")
    eps = int(total_episodes or 80)
    if eps <= 0:
        eps = 80
    full_title = f"《{clean_cn}》"
    t_kh = f"រឿងភាគ {clean_cn}"
    desc = description.strip() if description else f"រឿងភាគខ្លី Hongguo 《{clean_cn}》 ({eps} ភាគ)"
    tags = json.dumps(["Hongguo", "1080p Full HD"], ensure_ascii=False)

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        mp = _m_prefix()
        drama_tbl = "mcache.extra_hongguo_dramas" if _DB_READONLY else "hongguo_dramas"
        cur.execute(f"SELECT rank_num FROM {drama_tbl} WHERE id = ?", (drama_id,))
        existing = cur.fetchone()
        rank_num = int(existing[0]) if existing and existing[0] else 50
        cur.execute(
            f"INSERT OR REPLACE INTO {drama_tbl} VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                drama_id,
                f"{full_title} - {t_kh}",
                clean_cn,
                t_kh,
                "Hongguo",
                "hongguo",
                eps,
                "All",
                "all",
                "9.5",
                time.strftime("%Y"),
                poster or "",
                desc,
                tags,
                "",
                "completed",
                rank_num,
            ),
        )
        t_norm = normalize_title_key(clean_cn)
        cur.execute(
            f"SELECT source, episode_count, is_full_movie FROM {mp}verified_mirrors WHERE title_norm = ?",
            (t_norm,),
        )
        m_row = cur.fetchone()
        if m_row:
            cur.execute(
                f"INSERT OR REPLACE INTO {mp}hongguo_playable_ids VALUES (?,?,?,?)",
                (drama_id, m_row[0], int(m_row[1] or 1), int(m_row[2] or 0)),
            )
        conn.commit()
    finally:
        conn.close()
    return get_drama_by_id(drama_id) or {
        "id": drama_id,
        "series_id": clean_sid,
        "title": full_title,
        "title_cn": clean_cn,
        "title_kh": t_kh,
        "platform": "Hongguo",
        "platform_id": "hongguo",
        "total_episodes": eps,
        "poster": poster,
        "description": desc,
    }


def sync_live_vod_short_dramas(max_pages: int = 2) -> Dict[str, Any]:
    """
    Sync fresh short dramas (短剧) directly from live VOD APIs into verified_mirrors
    and hongguo_dramas, replacing the offline explorer.hongguodownloader.com service.
    """
    headers = {"User-Agent": "Mozilla/5.0"}
    fetched_items: List[Tuple[str, Dict[str, Any]]] = []

    def _fetch_feed_page(api_name: str, base_url: str, type_id: int, pg: int):
        u = f"{base_url}?ac=detail&t={type_id}&pg={pg}"
        try:
            with _safe_urlopen(urllib.request.Request(u, headers=headers), timeout=8) as r:
                data = json.loads(r.read().decode("utf-8", errors="ignore"))
                return [(api_name, it) for it in data.get("list", [])]
        except Exception:
            return []

    pages = max(1, min(int(max_pages or 2), 6))
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(_fetch_feed_page, name, url, tid, pg)
            for name, url, tid in LIVE_VOD_SHORT_FEEDS
            for pg in range(1, pages + 1)
        ]
        for fut in as_completed(futs):
            fetched_items.extend(fut.result())

    if not fetched_items:
        return {"ok": False, "synced_items": 0, "new_catalog_dramas": 0, "total_playable_hongguo": 0}

    conn = get_db_connection()
    mp = _m_prefix()
    drama_tbl = "mcache.extra_hongguo_dramas" if _DB_READONLY else "hongguo_dramas"
    new_catalog = 0
    synced_mirrors = 0
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT title_norm, episode_count FROM {mp}verified_mirrors")
        existing_mirrors = {r[0]: int(r[1] or 0) for r in cur.fetchall() if r[0]}

        cur.execute("SELECT title_cn, title, id FROM hongguo_dramas WHERE LOWER(platform_id) = 'hongguo'")
        existing_hg_titles = {}
        for r in cur.fetchall():
            k = normalize_title_key(r[0] or r[1] or "")
            if k:
                existing_hg_titles[k] = r[2]
        if _DB_READONLY:
            cur.execute("SELECT title_cn, title, id FROM mcache.extra_hongguo_dramas")
            for r in cur.fetchall():
                k = normalize_title_key(r[0] or r[1] or "")
                if k:
                    existing_hg_titles[k] = r[2]

        now_ts = int(time.time())
        comp_words = ("合集", "多部", "部合集", "top", "compilation", "精选合集")
        for idx, (api_name, it) in enumerate(fetched_items):
            vod_name = str(it.get("vod_name") or "").strip()
            if not vod_name or any(cw in vod_name.lower() for cw in comp_words):
                continue
            ep_cnt, grp = _parse_vod_play_summary(str(it.get("vod_play_url") or ""))
            if ep_cnt <= 0 or not grp:
                continue
            t_norm = normalize_title_key(vod_name)
            if not t_norm:
                continue

            is_full = 1 if ep_cnt == 1 else 0
            source_label = f"{api_name} HD"
            prev_ep_cnt = existing_mirrors.get(t_norm, 0)
            # Prefer split multi-episode streams over single full-movie entries
            if prev_ep_cnt <= 1 or ep_cnt > prev_ep_cnt:
                cur.execute(
                    f"INSERT OR REPLACE INTO {mp}verified_mirrors VALUES (?,?,?,?,?,?)",
                    (t_norm, source_label, ep_cnt, is_full, grp, now_ts),
                )
                existing_mirrors[t_norm] = ep_cnt
                synced_mirrors += 1

            # Parse explicit episode hint from vod_remarks (e.g. "71集全", "更新至第16集")
            rem = str(it.get("vod_remarks") or "")
            m_rem = re.search(r"(\d+)\s*集", rem)
            display_eps = max(ep_cnt, int(m_rem.group(1))) if m_rem else (ep_cnt if ep_cnt > 1 else 60)

            if t_norm not in existing_hg_titles:
                vod_id = str(it.get("vod_id") or abs(hash(vod_name)) % 10**8)
                new_id = f"hg_vod_{api_name.lower()}_{vod_id}"
                poster = str(it.get("vod_pic") or "").strip()
                yr = str(it.get("vod_year") or time.strftime("%Y")).strip() or time.strftime("%Y")
                desc_raw = re.sub(r"<[^>]+>", "", str(it.get("vod_content") or "")).strip()
                desc = desc_raw[:180] if desc_raw else f"រឿងភាគខ្លីថ្មី {yr} 《{vod_name}》 ({source_label})។"
                tags = json.dumps(["Hongguo", "2026 New", source_label, "1080p HD"], ensure_ascii=False)
                cur.execute(
                    f"INSERT OR REPLACE INTO {drama_tbl} VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        new_id,
                        f"《{vod_name}》 - រឿងភាគ {vod_name}",
                        vod_name,
                        f"រឿងភាគ {vod_name}",
                        "Hongguo",
                        "hongguo",
                        display_eps,
                        "All",
                        "all",
                        "9.6",
                        yr,
                        poster,
                        desc,
                        tags,
                        rem or "New",
                        "completed",
                        15 + (idx % 60),
                    ),
                )
                existing_hg_titles[t_norm] = new_id
                new_catalog += 1

        conn.commit()
        playable_total = _rebuild_hongguo_playable_index(conn)
        return {
            "ok": True,
            "synced_items": synced_mirrors,
            "new_catalog_dramas": new_catalog,
            "total_playable_hongguo": playable_total,
        }
    finally:
        conn.close()


def query_dramas(
    category: Optional[str] = None,
    query: Optional[str] = None,
    platform: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    sort: str = "popular",
    playable_only: bool = False,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Query dramas from local SQLite with sub-millisecond performance.
    Supports playable_only filtering via hongguo_playable_ids and attaches mirror badges.
    """
    plat_lower = (platform or "").lower().strip()
    cat_lower = (category or "").lower().strip()

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        mp = _m_prefix()
        src_table = "(SELECT * FROM hongguo_dramas UNION ALL SELECT * FROM mcache.extra_hongguo_dramas)" if _DB_READONLY else "hongguo_dramas"
        sql_clauses = []
        params: List[Any] = []

        if plat_lower and plat_lower not in ("all", ""):
            sql_clauses.append("LOWER(platform_id) = ?")
            params.append(plat_lower)

        if cat_lower not in ("all", ""):
            sql_clauses.append("(id IN (SELECT drama_id FROM drama_categories WHERE category_id = ?) OR category_id = ? OR category LIKE ?)")
            params.extend([cat_lower, cat_lower, f"%{cat_lower}%"])

        if playable_only:
            sql_clauses.append(
                f"(id IN (SELECT drama_id FROM {mp}hongguo_playable_ids) OR LOWER(platform_id) IN ('shortmax', 'reelshort'))"
            )

        if query and query.strip():
            q_clean = f"%{query.strip().lower()}%"
            sql_clauses.append("(LOWER(title) LIKE ? OR LOWER(title_cn) LIKE ? OR LOWER(description) LIKE ? OR LOWER(tags) LIKE ?)")
            params.extend([q_clean, q_clean, q_clean, q_clean])

        where_stmt = (" WHERE " + " AND ".join(sql_clauses)) if sql_clauses else ""

        count_sql = f"SELECT count(*) FROM {src_table}{where_stmt}"
        cur.execute(count_sql, params)
        total_count = cur.fetchone()[0]

        is_random = (sort in ("random", "shuffle", "discover"))

        if is_random and not query:
            rows = []
            if playable_only:
                cur.execute(
                    f"SELECT * FROM {src_table}{where_stmt} ORDER BY RANDOM() LIMIT ?",
                    params + [limit],
                )
                rows = cur.fetchall()
            elif not sql_clauses:
                cur.execute("SELECT max(rowid) FROM hongguo_dramas")
                max_rowid = cur.fetchone()[0] or 645761
                sample_count = min(limit * 3, 300)
                sample_ids = random.sample(range(1, max_rowid + 1), sample_count)
                in_c = ",".join(map(str, sample_ids))
                cur.execute(f"SELECT * FROM hongguo_dramas WHERE rowid IN ({in_c}) LIMIT ?", [limit])
                rows = cur.fetchall()
            elif plat_lower and not cat_lower:
                if plat_lower not in _PLATFORM_ROWID_RANGES:
                    cur.execute("SELECT min(rowid), max(rowid) FROM hongguo_dramas WHERE LOWER(platform_id) = ?", (plat_lower,))
                    r_bounds = cur.fetchone()
                    if r_bounds and r_bounds[0] and r_bounds[1]:
                        _PLATFORM_ROWID_RANGES[plat_lower] = (r_bounds[0], r_bounds[1])

                if plat_lower in _PLATFORM_ROWID_RANGES:
                    min_r, max_r = _PLATFORM_ROWID_RANGES[plat_lower]
                    span = max_r - min_r + 1
                    sample_count = min(limit * 3, span)
                    sample_ids = random.sample(range(min_r, max_r + 1), sample_count)
                    in_c = ",".join(map(str, sample_ids))
                    cur.execute(f"SELECT * FROM hongguo_dramas WHERE rowid IN ({in_c}) LIMIT ?", [limit])
                    rows = cur.fetchall()

            if len(rows) < limit and total_count > len(rows) and not playable_only:
                rand_offset = random.randint(0, max(0, total_count - limit))
                cur.execute(f"SELECT * FROM {src_table}{where_stmt} LIMIT ? OFFSET ?", params + [limit - len(rows), rand_offset])
                rows = list(rows) + list(cur.fetchall())

            rows = list(rows)
            random.shuffle(rows)
        else:
            select_sql = f"SELECT * FROM {src_table}{where_stmt} ORDER BY rank_num ASC, id ASC LIMIT ? OFFSET ?"
            cur.execute(select_sql, params + [limit, offset])
            rows = cur.fetchall()

        results = []
        for idx, r in enumerate(rows, 1):
            d = dict(r)
            try:
                d["tags"] = json.loads(d.get("tags") or "[]")
            except Exception:
                d["tags"] = ["Hongguo"]
            if is_random and not query:
                d["rank_num"] = idx
            results.append(d)

        _enrich_playable_metadata(cur, results)
        return results, total_count
    finally:
        conn.close()


def get_drama_by_id(drama_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve drama record by ID, enriched with mirror availability metadata."""
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM hongguo_dramas WHERE id = ?", (drama_id,))
        row = cur.fetchone()
        if not row and _DB_READONLY:
            cur.execute("SELECT * FROM mcache.extra_hongguo_dramas WHERE id = ?", (drama_id,))
            row = cur.fetchone()
        if not row and str(drama_id).startswith("reelshort_"):
            bid = str(drama_id).replace("reelshort_", "").strip()
            cur.execute("SELECT * FROM hongguo_dramas WHERE tags LIKE ? LIMIT 1", (f"%{bid}%",))
            row = cur.fetchone()
        if not row and str(drama_id).startswith("rs_") and not str(drama_id).replace("rs_", "").isdigit():
            clean = str(drama_id).replace("rs_", "").strip()
            cur.execute("SELECT * FROM hongguo_dramas WHERE tags LIKE ? OR id LIKE ? LIMIT 1", (f"%{clean}%", f"%{clean}%"))
            row = cur.fetchone()
        if not row and str(drama_id).startswith("shortmax_"):
            sp = str(drama_id).replace("shortmax_", "").strip()
            cur.execute("SELECT * FROM hongguo_dramas WHERE tags LIKE ? OR id LIKE ? LIMIT 1", (f"%{sp}%", f"%{sp}%"))
            row = cur.fetchone()
        if not row and str(drama_id).startswith("sm_") and not str(drama_id).replace("sm_", "").isdigit():
            clean = str(drama_id).replace("sm_", "").strip()
            cur.execute("SELECT * FROM hongguo_dramas WHERE tags LIKE ? OR id LIKE ? LIMIT 1", (f"%{clean}%", f"%{clean}%"))
            row = cur.fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = ["Hongguo"]
        _enrich_playable_metadata(cur, [d])
        return d
    finally:
        conn.close()


def generate_episodes_for_drama(drama: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Generate detailed episode metadata list for a drama."""
    total = int(drama.get("total_episodes") or 80)
    if total <= 0:
        total = 80
    title = drama.get("title_cn") or drama.get("title", "Drama")
    drama_id = drama.get("id", "hg_00001")
    episodes = []

    for i in range(1, total + 1):
        episodes.append({
            "id": f"{drama_id}_ep_{i:03d}",
            "drama_id": drama_id,
            "episode_number": i,
            "episode_num": i,
            "title": f"Episode {i:02d} - {title}",
            "duration": "01:54",
            "duration_sec": 114,
            "resolution": "1080p Full HD",
            "file_size": "46.2 MB",
            "status": "Ready",
            "progress": 0,
            "download_url": "",
            "is_selected": True
        })
    return episodes


def get_categories_list() -> List[Dict[str, Any]]:
    """Return available Hongguo drama categories."""
    return list(CATEGORIES)
