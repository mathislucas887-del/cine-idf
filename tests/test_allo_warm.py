"""v32 : cache disque Allociné, préchauffage, un jour non calculé n’est pas vide."""
import json, os, time, tempfile, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PORT", "8765")
os.environ["ALLO_CACHE"] = tempfile.mkdtemp(prefix="allo-cache-")

import server as S


def _cines(*ids):
    return [{"id": i, "allocineId": i, "type": "pathe"} for i in ids]


def _body(films):
    return json.dumps({"source": "allocine", "films": films}, ensure_ascii=False).encode()


def _put(cid, day, films, ts=None):
    key = "allo:" + cid + day
    ts = time.time() if ts is None else ts
    S.CACHE[key] = (ts, _body(films))
    return key


def setup_function():
    # isole le cache mémoire entre les tests
    with S.LOCK:
        for k in [k for k in S.CACHE if k.startswith("allo:")]:
            S.CACHE.pop(k, None)
    S.ALLO_WARM.update(last="", done_days=0, total_days=0, empty_streak=0, day="", pass_at=0)


def test_day_uncomputed_is_not_empty():
    cines = _cines("C0179", "C0024")
    assert S.day_is_computed("2026-12-01", cines) is False
    assert S.day_confirmed_empty("2026-12-01", cines) is False
    _put("C0179", "2026-12-01", [{"id": 1, "title": "A", "times": [{"time": "2026-12-01T20:00:00"}]}])
    # un seul cinéma calculé : pas encore « vide » ni « calculé »
    assert S.day_is_computed("2026-12-01", cines) is False
    assert S.day_confirmed_empty("2026-12-01", cines) is False


def test_day_computed_empty_and_with_shows():
    cines = _cines("C0179", "C0024")
    _put("C0179", "2026-12-01", [])
    _put("C0024", "2026-12-01", [])
    assert S.day_is_computed("2026-12-01", cines) is True
    assert S.day_has_shows("2026-12-01", cines) is False
    assert S.day_confirmed_empty("2026-12-01", cines) is True
    _put("C0024", "2026-12-01", [{"id": 2, "title": "B", "times": [{"time": "2026-12-01T21:00:00"}]}])
    assert S.day_has_shows("2026-12-01", cines) is True
    assert S.day_confirmed_empty("2026-12-01", cines) is False


def test_disk_roundtrip_and_boot(tmp_path, monkeypatch):
    monkeypatch.setenv("ALLO_CACHE", str(tmp_path))
    key = "allo:C0179" + "2026-12-20"
    films = [{"id": 9, "title": "C", "times": [{"time": "2026-12-20T19:00:00"}]}]
    body = _body(films)
    S.allo_disk_save(key, 111.0, body)
    hit = S.allo_disk_get(key)
    assert hit is not None
    ts, b = hit
    assert ts == 111.0
    assert json.loads(b)["films"][0]["title"] == "C"
    # clé invalide refusée (rien n’est inventé ni écrit hors schéma)
    S.allo_disk_save("allo:../etc/passwd", 1, body)
    assert S.allo_disk_get("allo:../etc/passwd") is None
    with S.LOCK:
        S.CACHE.pop(key, None)
    n = S.allo_disk_boot()
    assert n >= 1
    assert key in S.CACHE
    assert json.loads(S.CACHE[key][1])["films"][0]["id"] == 9


def test_warm_horizon_extends_to_published_last():
    assert S.warm_horizon("2026-11-24", "", 42) == 28
    # 24 nov → 20 déc = 27 j., mais le plancher reste 28
    assert S.warm_horizon("2026-11-24", "2026-12-20", 42) == 28
    # si plus loin que 28 j., on étend jusqu’au plafond
    assert S.warm_horizon("2026-11-24", "2026-12-22", 42) == 29  # 24 nov → 22 déc inclus
    assert S.warm_horizon("2026-11-24", "2027-01-10", 42) == 42


def test_warm_pass_does_not_count_uncomputed_as_empty():
    cines = _cines("AAA01", "BBB02")
    fetched = []

    def fetch(c, dd):
        fetched.append((c["allocineId"], dd))
        # On « calcule » seulement les 5 premiers jours, et le jour 3 est réellement vide.
        # Les jours suivants restent non calculés.
        idx = (int(dd[8:10]) - 24)  # 2026-11-24 = 0
        if 0 <= idx <= 4:
            films = [] if dd == "2026-11-26" else [{"id": idx, "title": "F" + dd, "times": [{"time": dd + "T20:00:00"}]}]
            _put(c["allocineId"], dd, films)

    S.ALLO_WARM["last"] = ""
    out = S.warm_pass(cines=cines, today="2026-11-24", fetch=fetch, now_ts=time.time() + 10_000)
    days = sorted({d for _, d in fetched})
    # horizon initial 28, mais on ne s'arrête pas après le jour vide du 26 (un seul vide, et des jours non calculés ensuite)
    assert "2026-11-24" in days and "2026-11-28" in days
    assert out["empty_streak"] != 3 or out["last"] >= "2026-11-28"
    # le 26 est confirmé vide mais le streak a été remis à 0 par les jours avec séances après
    assert S.day_confirmed_empty("2026-11-26", cines) is True
    assert out["last"] >= "2026-11-28"
    # des jours non calculés n'ont pas été pris pour des jours vides définitifs
    late = "2026-12-10"
    assert S.day_is_computed(late, cines) is False
    assert S.day_confirmed_empty(late, cines) is False


def test_warm_pass_does_not_stop_after_three_confirmed_empty_days():
    cines = _cines("AAA01")
    def fetch(c, dd):
        # 24-29 : séances ; 30, 01, 02 : vides confirmés
        if dd <= "2026-11-29":
            _put(c["allocineId"], dd, [{"id": 1, "title": "F", "times": [{"time": dd + "T18:00:00"}]}])
        else:
            _put(c["allocineId"], dd, [])
    out = S.warm_pass(cines=cines, today="2026-11-24", fetch=fetch, now_ts=time.time() + 10_000)
    assert out["last"] == "2026-11-29"
    assert out["empty_streak"] >= 3
    # v38 : on continue jusqu’au plafond pour ne pas rater des séances après un trou
    assert out["days"] == S.ALLO_WARM_MAX


def test_meta_persists_last(tmp_path, monkeypatch):
    monkeypatch.setenv("ALLO_CACHE", str(tmp_path))
    S.ALLO_WARM["last"] = "2026-12-20"
    S.allo_meta_save()
    S.ALLO_WARM["last"] = ""
    S.allo_meta_load()
    assert S.ALLO_WARM["last"] == "2026-12-20"


def test_warm_refreshes_first_seven_days_even_if_cache_is_fresh():
    """Un programme partiel tout juste mis en cache ne doit pas bloquer le rafraîchissement de J..J+6."""
    cines = _cines("W9230")
    fetched = []
    now = 1_000_000.0
    # Cache « frais » et incomplet pour 11 jours (1 film seulement)
    for i, d in enumerate(["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]):
        _put("W9230", d, [{"id": 1, "title": "Partiel", "times": [{"time": d + "T20:00:00"}]}], ts=now - 60)
    def fetch(c, dd):
        fetched.append(dd)
        _put(c["allocineId"], dd, [{"id": 2, "title": "Complet", "times": [{"time": dd + "T18:00:00"}, {"time": dd + "T21:00:00"}]}], ts=now)
    out = S.warm_pass(cines=cines, today="2026-11-24", fetch=fetch, now_ts=now)
    # J à J+6 doivent être rappelés malgré un cache frais
    for d in ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30"]:
        assert d in fetched, d
    # v38 : J+7 (1er déc.) est aussi forcé
    assert "2026-12-01" in fetched
    # J+8 (2 déc.) reste dans la fenêtre de skip 3 h
    assert "2026-12-02" not in fetched
    assert out["last"] >= "2026-11-30"


def test_allo_revalidate_ts_marks_near_days_stale():
    now = 5_000_000.0
    fresh = now - 10
    assert S.allo_revalidate_ts(fresh, "2026-11-26", now=now, today="2026-11-24") <= now - S.TTL - 1
    # au-delà de J+6, on conserve l’horodatage
    assert S.allo_revalidate_ts(fresh, "2026-12-05", now=now, today="2026-11-24") == fresh


def test_allo_fetch_force_bypasses_ttl(monkeypatch):
    key = "allo:W9230" + "2026-11-25"
    stale = json.dumps({"source": "allocine", "films": [{"id": 1, "title": "Partiel", "times": [{"time": "2026-11-25T21:45:00"}]}]}, ensure_ascii=False).encode()
    full = json.dumps({"source": "allocine", "films": [{"id": 1, "title": "Partiel"}, {"id": 2, "title": "Hunger Games"}]}, ensure_ascii=False).encode()
    S.CACHE[key] = (time.time(), stale)
    calls = []
    def fake_live(cid, date, k):
        calls.append((cid, date))
        S.CACHE[k] = (time.time(), full)
        return full
    monkeypatch.setattr(S, "allo_live", fake_live)
    # sans force : TTL, on sert le cache partiel
    got = S.allo_fetch("W9230", "2026-11-25")
    assert json.loads(got)["films"][0]["title"] == "Partiel"
    assert len(json.loads(got)["films"]) == 1
    assert calls == []
    # avec force : on rappelle Allociné
    got2 = S.allo_fetch("W9230", "2026-11-25", force=True)
    assert calls == [("W9230", "2026-11-25")]
    assert len(json.loads(got2)["films"]) == 2



def test_warm_horizon_default_cap_is_100():
    assert S.ALLO_WARM_MAX == 100
    assert S.ALLO_WARM_FORCE_DAYS == 8  # J à J+7
    # 8 déc. → 10 mars = 93 j., sous le plafond 100
    assert S.warm_horizon("2026-12-08", "2027-03-10") == 93
    assert S.warm_horizon("2026-12-08", "2027-04-30") == 100


def test_warm_pass_discovers_dates_beyond_28_day_floor():
    """Si le 28e jour a encore des séances, on ne s’arrête pas au plancher : on cherche les dates suivantes."""
    cines = _cines("AAA01")
    def fetch(c, dd):
        # 1er–31 déc. : séances ; 1er–3 janv. : vides confirmés
        if dd <= "2026-12-31":
            _put(c["allocineId"], dd, [{"id": 1, "title": "F", "times": [{"time": dd + "T18:00:00"}]}])
        else:
            _put(c["allocineId"], dd, [])
    S.ALLO_WARM["last"] = "2026-12-28"
    out = S.warm_pass(cines=cines, today="2026-12-01", fetch=fetch, now_ts=time.time() + 10_000)
    assert out["last"] == "2026-12-31"
    assert out["days"] == S.ALLO_WARM_MAX


def test_warm_status_reports_current_cinema_and_progress():
    cines = [{"id": "a", "name": "Ciné A", "allocineId": "AAA01", "type": "pathe"},
             {"id": "b", "name": "Ciné B", "allocineId": "BBB02", "type": "pathe"}]
    seen = []
    def fetch(c, dd):
        seen.append((ALLO := S.ALLO_WARM["cinema"], S.ALLO_WARM["done_cines"], S.ALLO_WARM["cinema_id"]))
        _put(c["allocineId"], dd, [{"id": 1, "title": "F", "times": [{"time": dd + "T20:00:00"}]}])
    S.warm_pass(cines=cines, today="2026-12-08", fetch=fetch, now_ts=time.time())
    assert seen[0] == ("Ciné A", 0, "AAA01")
    assert seen[1][0] == "Ciné B" and seen[1][1] == 1
    st = S.allo_status()["warm"]
    assert "done_cines" in st and "cinema" in st and "total_cines" in st


def test_pagination_stops_if_page_does_not_advance(monkeypatch):
    calls = []
    def fake_get(url):
        calls.append(url)
        # La page renvoyée reste 1 alors qu'on demande la suivante : ne doit pas boucler.
        return {"pagination": {"page": "1", "totalPages": "5"}, "results": []}
    monkeypatch.setattr(S, "allo_get", fake_get)
    body = S.allo_live("W9230", "2026-12-08", "allo:W92302026-12-08")
    assert len(calls) <= 2
    assert json.loads(body)["films"] == []


def test_warm_priority_over_background_refresh():
    """Un rafraîchissement de fond en attente ne passe pas devant le préchauffage."""
    import threading
    order = []
    gate = threading.Event()
    started_bg = threading.Event()

    def fake_allo_get(url):
        order.append(getattr(S.BG, "role", "fg"))
        return {"ok": url}

    # On bloque le sémaphore pour empiler les demandeurs, puis on libère.
    S.ALLO_BUSY[0] = True
    orig = S._allo_get
    S._allo_get = fake_allo_get
    try:
        def bg():
            S.BG.on = True; S.BG.role = "bg"
            started_bg.set()
            S.allo_get("bg")
        def warm():
            S.BG.on = True; S.BG.role = "warm"
            gate.wait(2)
            S.allo_get("warm")
        tb = threading.Thread(target=bg); tw = threading.Thread(target=warm)
        tb.start(); started_bg.wait(2)
        time.sleep(0.2)
        tw.start()
        time.sleep(0.3)  # warm est en file avant qu'on libère
        gate.set()
        time.sleep(0.2)
        S._allo_release()
        tb.join(3); tw.join(3)
    finally:
        S._allo_get = orig
    assert order[0] == "warm", order
    assert "bg" in order


def test_warm_progress_advances_done_cines_and_done_days():
    cines = _cines("AAA01", "BBB02", "CCC03")
    progress = []
    def fetch(c, dd):
        progress.append((S.ALLO_WARM["day"], S.ALLO_WARM["done_cines"], S.ALLO_WARM["done_days"]))
        _put(c["allocineId"], dd, [{"id": 1, "title": "F", "times": [{"time": dd + "T18:00:00"}]}])
    out = S.warm_pass(cines=cines, today="2026-12-08", fetch=fetch)
    # pendant le 1er jour, done_cines passe 0 → 1 → 2 avant que done_days bouge
    first_day = [p for p in progress if p[0] == "2026-12-08"]
    assert [p[1] for p in first_day] == [0, 1, 2]
    assert all(p[2] == 0 for p in first_day)
    assert out["days"] == S.ALLO_WARM_MAX
    assert S.ALLO_WARM["done_days"] == S.ALLO_WARM_MAX
