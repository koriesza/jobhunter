"""Mesure la vitesse avant (référence git) / après (dossier de travail) par section.

Usage :
    .venv\\Scripts\\python.exe scripts\\mesure_perf.py --avant main [--passages 5] [--tours 2] [--json sortie.json]

Travaille uniquement sur une copie isolée des données dans un dossier temporaire effacé en fin
d'exécution. Ne modifie jamais data/, config/, .env ni l'état de git.
"""
from __future__ import annotations

import argparse
import email
import io
import itertools
import json
import math
import os
import shutil
import socket
import sqlite3
import stat
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime
from email.policy import default as default_policy
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent

BASES_SQLITE = ("jobhunter.db", "notifications.sqlite", "geo_cache.sqlite")
JSON_EXCLUS = frozenset({"mail_oauth.json"})
MOTS_SECRETS = ("KEY", "TOKEN", "PASSWORD", "WEBHOOK", "SECRET")
VARS_RETIREES = frozenset({"HOST_DATABASE_URL", "PYTHONPATH"})
VARS_OVERRIDE = frozenset({
    "DATA_DIR",
    "CONFIG_DIR",
    "DATABASE_URL",
    "JOBHUNTER_RUNTIME",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONIOENCODING",
})
HOTES_LOCAUX = frozenset({"127.0.0.1", "::1", "localhost"})

SEUIL_PCT = 15.0
SEUIL_PAGE_MS = 5.0
SEUIL_TRAITEMENT_MS = 0.5
CIBLE_LOT_S = 0.05
MAX_APPELS_LOT = 50_000
PASSAGES_PDF = 2

HTML_CV_TEST = """<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>CV de mesure</title>
  <link rel="stylesheet" href="base.css">
</head>
<body>
  <h1>Alex Exemple</h1>
  <p class="headline">Responsable Produit</p>
  <h2>Expérience professionnelle</h2>
  <div class="exp">
    <strong>Chef de projet</strong> — Entreprise Exemple (2022–2026)
    <ul><li>Pilotage de la feuille de route produit.</li></ul>
  </div>
  <h2>Compétences</h2>
  <p class="line">Gestion de produit, analyse de données, SQL.</p>
</body>
</html>
"""


# ───────────────────────── Préparation du code et des données ─────────────────────────

def preparer_code_avant(racine: Path, ref: str, dest: Path) -> Path:
    """Extrait le dossier app/ de la référence git `ref` dans `dest` (sans checkout)."""
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "archive", "--format=tar", ref, "app"],
        cwd=str(racine),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"Impossible d'extraire la référence git '{ref}' : {err}")
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        tf.extractall(dest, filter="data")
    if not (dest / "app").is_dir():
        raise RuntimeError(f"Le dossier app/ est absent de la référence git '{ref}'.")
    return dest


def preparer_code_apres(racine: Path, dest: Path) -> Path:
    """Copie le dossier app/ actuel dans `dest`, sans __pycache__."""
    src_app = racine / "app"
    if not src_app.is_dir():
        raise RuntimeError(f"Dossier app/ introuvable dans {racine}.")
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        src_app,
        dest / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    return dest


def _copier_sqlite(src: Path, dst: Path) -> None:
    """Copie une base SQLite via l'API backup, source ouverte en lecture seule."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    uri = f"{src.resolve().as_uri()}?mode=ro"
    src_conn = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def copier_donnees_reference(src_root: Path, dst_data: Path, dst_config: Path) -> None:
    """Copie une fois les données nécessaires à la mesure, sans secrets ni sorties."""
    src_data = src_root / "data"
    src_config = src_root / "config"
    dst_data.mkdir(parents=True, exist_ok=True)
    dst_config.mkdir(parents=True, exist_ok=True)

    if src_data.is_dir():
        for nom in BASES_SQLITE:
            src_db = src_data / nom
            if src_db.is_file():
                _copier_sqlite(src_db, dst_data / nom)

        for entry in src_data.iterdir():
            if (
                entry.is_file()
                and entry.suffix.lower() == ".json"
                and entry.name.lower() not in JSON_EXCLUS
            ):
                shutil.copy2(entry, dst_data / entry.name)

        photo = src_data / "photo_profil.png"
        if photo.is_file():
            shutil.copy2(photo, dst_data / photo.name)

    if src_config.is_dir():
        shutil.copytree(
            src_config,
            dst_config,
            ignore=shutil.ignore_patterns(".env", "*.log"),
            dirs_exist_ok=True,
        )


def env_enfant(
    base_env: Mapping[str, str],
    data_dir: Path,
    config_dir: Path,
    db_path: Path,
) -> dict[str, str]:
    """Construit l'environnement isolé d'un sous-processus de mesure."""
    env = {
        k: v
        for k, v in base_env.items()
        if k.upper() not in VARS_RETIREES
        and k.upper() not in VARS_OVERRIDE
        and not any(mot in k.upper() for mot in MOTS_SECRETS)
    }
    env["DATA_DIR"] = str(data_dir)
    env["CONFIG_DIR"] = str(config_dir)
    env["DATABASE_URL"] = f"sqlite:///{Path(db_path).resolve().as_posix()}"
    env["JOBHUNTER_RUNTIME"] = "off"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# ───────────────────────── Isolation du sous-processus ─────────────────────────

def _est_dans(chemin: Path, racine: Path) -> bool:
    try:
        chemin.resolve().relative_to(racine.resolve())
        return True
    except ValueError:
        return False


def _hote_local(host: Any) -> bool:
    if host is None:
        return False
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    return str(host).strip().lower() in HOTES_LOCAUX


def bloquer_reseau() -> Callable[[], None]:
    """Interdit les connexions et résolutions DNS hors boucle locale."""
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_getaddrinfo = socket.getaddrinfo

    def _connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if not _hote_local(host):
            raise OSError(f"Réseau interdit pendant la mesure : {address!r}")
        return orig_connect(self, address)

    def _connect_ex(self, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if not _hote_local(host):
            raise OSError(f"Réseau interdit pendant la mesure : {address!r}")
        return orig_connect_ex(self, address)

    def _getaddrinfo(host, *args, **kwargs):
        if host not in (None, "") and not _hote_local(host):
            raise OSError(f"Résolution DNS interdite pendant la mesure : {host!r}")
        return orig_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = _connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = _getaddrinfo  # type: ignore[assignment]

    def _restaurer() -> None:
        socket.socket.connect = orig_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = orig_connect_ex  # type: ignore[method-assign]
        socket.getaddrinfo = orig_getaddrinfo  # type: ignore[assignment]

    return _restaurer


def _verifier_url_base(url_txt: str, tmp_root: Path) -> None:
    from sqlalchemy.engine import make_url

    url = make_url(url_txt)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        raise RuntimeError(f"URL de base refusée : {url_txt}")
    if not _est_dans(Path(url.database), tmp_root):
        raise RuntimeError(f"Base hors dossier temporaire : {url.database}")


def verifier_isolation(tmp_root: Path, settings: Any, engine_url: Optional[str] = None) -> None:
    """Refuse de mesurer si DATA_DIR, CONFIG_DIR ou la base sortent du dossier temporaire."""
    if not _est_dans(Path(settings.data_dir), tmp_root):
        raise RuntimeError(f"data_dir hors dossier temporaire : {settings.data_dir}")
    if not _est_dans(Path(settings.config_dir), tmp_root):
        raise RuntimeError(f"config_dir hors dossier temporaire : {settings.config_dir}")
    _verifier_url_base(str(settings.database_url), tmp_root)
    if engine_url is not None:
        _verifier_url_base(str(engine_url), tmp_root)


def _meme_chemin(entree: str, cible: Path) -> bool:
    if not entree:
        return True
    try:
        return Path(entree).resolve() == cible
    except OSError:
        return False


# ───────────────────────── Mesures dans l'enfant ─────────────────────────

def _max_offer_id(db_path: Path, table: str) -> Optional[int]:
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(f"SELECT MAX(offer_id) FROM {table} WHERE offer_id IS NOT NULL").fetchone()
        return int(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _routes_pages(db_path: Path) -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = [("Accueil", "/")]
    oid_offre = _max_offer_id(db_path, "applications")
    if oid_offre is not None:
        routes.append(("Fiche d'une offre", f"/offers/{oid_offre}"))
    routes.append(("Messagerie", "/messagerie"))
    oid_fil = _max_offer_id(db_path, "inbox_messages")
    if oid_fil is not None:
        routes.append(("Un fil de messagerie", f"/messagerie/{oid_fil}"))
    routes.extend([
        ("Notifications", "/notifications"),
        ("Spontanées", "/spontanees"),
        ("Compétences", "/competences"),
        ("Statistiques", "/statistiques"),
        ("Profil", "/profil"),
        ("Recherche", "/recherche"),
        ("Réglages", "/reglages"),
        ("Wiki", "/wiki"),
        ("Progression", "/sourcing/progress"),
        ("Files", "/pipeline/files"),
    ])
    return routes


def _mesurer_pages(db_path: Path, passages: int) -> list[dict[str, Any]]:
    routes = _routes_pages(db_path)
    try:
        from fastapi.testclient import TestClient
        from sqlalchemy import event
        import app.db as app_db
        from app.api.main import app as fastapi_app
    except Exception as e:  # noqa: BLE001
        return [{"section": nom, "erreur": type(e).__name__} for nom, _ in routes]

    client = TestClient(fastapi_app, base_url="http://127.0.0.1:8765")
    compteur_sql = [0]

    def _compter_sql(*_args: Any) -> None:
        compteur_sql[0] += 1

    event.listen(app_db.engine, "before_cursor_execute", _compter_sql)
    resultats: list[dict[str, Any]] = []
    try:
        for nom, url in routes:
            try:
                client.get(url, follow_redirects=False)  # passage de chauffe
                durees_ms: list[float] = []
                sqls: list[int] = []
                tailles_ko: list[float] = []
                codes_http: list[int] = []
                for _ in range(passages):
                    compteur_sql[0] = 0
                    t0 = time.perf_counter()
                    resp = client.get(url, follow_redirects=False)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    durees_ms.append(dt_ms)
                    sqls.append(compteur_sql[0])
                    tailles_ko.append(len(resp.content) / 1024.0)
                    codes_http.append(resp.status_code)
                resultats.append({
                    "section": nom,
                    "durees_ms": durees_ms,
                    "sql": sqls,
                    "tailles_ko": tailles_ko,
                    "codes_http": codes_http,
                    "erreur": None,
                })
            except Exception as e:  # noqa: BLE001
                resultats.append({"section": nom, "erreur": type(e).__name__})
    finally:
        event.remove(app_db.engine, "before_cursor_execute", _compter_sql)
    return resultats


def _calibrer_appels(
    fn: Callable[[], Any],
    cible_s: float = CIBLE_LOT_S,
    max_appels: int = MAX_APPELS_LOT,
) -> int:
    """Choisit assez d'appels par passage pour dépasser `cible_s` sur un traitement rapide."""
    t0 = time.perf_counter()
    fn()
    dt = time.perf_counter() - t0
    if dt >= cible_s:
        return 1
    n = 1
    while dt < cible_s and n < max_appels:
        if dt > 0:
            estime = int(math.ceil(n * (cible_s / dt)))
            n = min(max_appels, max(n * 2, min(estime, n * 10)))
        else:
            n = min(max_appels, n * 10)
        t0 = time.perf_counter()
        for _ in range(n):
            fn()
        dt = time.perf_counter() - t0
    return n


def _mesurer_un_traitement(
    nom: str,
    preparer: Callable[[], Callable[[], Any]],
    passages: int,
    calibrer: bool = True,
) -> dict[str, Any]:
    try:
        fn = preparer()
        if calibrer:
            nb_appels = _calibrer_appels(fn)
        else:
            fn()  # passage de chauffe
            nb_appels = 1
        durees_ms: list[float] = []
        for _ in range(passages):
            t0 = time.perf_counter()
            for _ in range(nb_appels):
                fn()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            durees_ms.append(dt_ms / nb_appels)
        return {
            "section": nom,
            "durees_ms": durees_ms,
            "appels_par_passage": nb_appels,
            "erreur": None,
        }
    except Exception as e:  # noqa: BLE001
        return {"section": nom, "erreur": type(e).__name__}


def _mesurer_traitements(passages: int, tmp_pdf_dir: Path) -> list[dict[str, Any]]:
    def _prep_opp_verif() -> Callable[[], Any]:
        from app.agents import decideurs
        return lambda: decideurs.is_opposed("personne@exemple.fr")

    def _prep_opp_stop() -> Callable[[], Any]:
        from app.agents import decideurs
        compteur = itertools.count(1)
        return lambda: decideurs.record_opposition(f"mesure-{next(compteur)}@exemple.fr")

    def _prep_planning() -> Callable[[], Any]:
        from app.worker import runtime
        job_list = runtime.jobs()
        state = runtime._load_state() if hasattr(runtime, "_load_state") else {}
        paris = getattr(runtime, "PARIS", ZoneInfo("Europe/Paris"))
        local = datetime(2026, 6, 15, 3, 1, tzinfo=paris)
        actualiser = getattr(runtime, "actualiser_collecte", None)

        def _appel() -> None:
            if actualiser is not None:
                actualiser(job_list, local, state)
            runtime.tick(job_list, local, state, lambda j: None)

        return _appel

    def _prep_email() -> Callable[[], Any]:
        from app.agents import inbox
        brut = (
            b"From: Recrutement <recrutement@exemple.fr>\r\n"
            b"To: candidat@exemple.fr\r\n"
            b"Date: Mon, 15 Jun 2026 09:30:00 +0200\r\n"
            b"Subject: Votre candidature\r\n"
            b"\r\n"
        )
        msg = email.message_from_bytes(brut, policy=default_policy)
        return lambda: inbox.mail_from_message(msg, with_body=False)

    def _prep_pdf() -> Callable[[], Any]:
        from app.pdf import render
        sortie_pdf = tmp_pdf_dir / "cv_mesure.pdf"
        return lambda: render._write_pdf(HTML_CV_TEST, sortie_pdf)

    return [
        _mesurer_un_traitement("Opposition : vérifier une adresse", _prep_opp_verif, passages),
        _mesurer_un_traitement("Opposition : enregistrer un stop", _prep_opp_stop, passages),
        _mesurer_un_traitement("Planning : une vérification", _prep_planning, passages),
        _mesurer_un_traitement("Email : lecture des en-têtes", _prep_email, passages),
        _mesurer_un_traitement("PDF : un CV", _prep_pdf, PASSAGES_PDF, calibrer=False),
    ]


def executer_enfant(
    code_dir: Path,
    data_dir: Path,
    tmp_root: Path,
    sortie: Path,
    passages: int,
) -> None:
    """Point d'entrée du sous-processus isolé pour mesurer une version."""
    bloquer_reseau()

    code_res = code_dir.resolve()
    racine_res = ROOT.resolve()
    sys.path[:] = [p for p in sys.path if not _meme_chemin(p, racine_res)]
    sys.path.insert(0, str(code_res))

    import app  # noqa: PLC0415

    app_file = Path(app.__file__).resolve()
    if not _est_dans(app_file, code_res):
        raise RuntimeError(f"Import app hors version cible : {app_file} (attendu sous {code_res})")

    env_path = data_dir.parent / ".env"
    env_path.write_text("", encoding="utf-8")

    import app.config as app_config  # noqa: PLC0415

    app_config.ENV_PATH = env_path
    if hasattr(app_config.get_settings, "cache_clear"):
        app_config.get_settings.cache_clear()

    settings = app_config.get_settings()
    verifier_isolation(tmp_root, settings)

    import app.db as app_db  # noqa: PLC0415

    verifier_isolation(tmp_root, settings, str(app_db.engine.url))
    db_path = data_dir / "jobhunter.db"
    if db_path.is_file() and hasattr(app_db, "init_db"):
        app_db.init_db()

    try:
        resultat = {
            "pages": _mesurer_pages(db_path, passages),
            "traitements": _mesurer_traitements(passages, data_dir.parent / "pdf"),
        }
    finally:
        app_db.engine.dispose()

    sortie.parent.mkdir(parents=True, exist_ok=True)
    sortie.write_text(json.dumps(resultat, ensure_ascii=False, indent=2), encoding="utf-8")


# ───────────────────────── Calculs, assemblage et affichage ─────────────────────────

def calculer_verdict(
    avant_ms: float,
    apres_ms: float,
    *,
    seuil_ms: float,
    seuil_pct: float = SEUIL_PCT,
) -> tuple[float, Optional[float], str]:
    """Calcule (écart ms, écart %, verdict) entre deux durées."""
    ecart_ms = apres_ms - avant_ms
    if avant_ms <= 0:
        if abs(ecart_ms) < seuil_ms:
            return ecart_ms, None, "stable"
        return ecart_ms, None, "plus rapide" if ecart_ms < 0 else "plus lent"
    ecart_pct = (ecart_ms / avant_ms) * 100.0
    if abs(ecart_pct) < seuil_pct or abs(ecart_ms) < seuil_ms:
        verdict = "stable"
    elif ecart_ms < 0:
        verdict = "plus rapide"
    else:
        verdict = "plus lent"
    return ecart_ms, ecart_pct, verdict


def _agreger_cote(mesures: list[dict[str, Any]], est_page: bool) -> dict[str, Any]:
    if not mesures:
        out: dict[str, Any] = {"absent": True, "durees_ms": [], "mediane_ms": None, "erreur": None}
        if est_page:
            out.update(sql=None, taille_ko=None, codes_http=[])
        return out
    erreurs = [m["erreur"] for m in mesures if m.get("erreur")]
    durees = [float(d) for m in mesures for d in (m.get("durees_ms") or [])]
    if erreurs:
        out = {"durees_ms": durees, "mediane_ms": None, "erreur": erreurs[0]}
        if est_page:
            out.update(sql=None, taille_ko=None, codes_http=[])
        return out
    mediane = statistics.median(durees) if durees else None
    out = {"durees_ms": durees, "mediane_ms": mediane, "erreur": None}
    if est_page:
        sqls = [int(x) for m in mesures for x in (m.get("sql") or [])]
        kos = [float(x) for m in mesures for x in (m.get("tailles_ko") or [])]
        codes: list[int] = []
        for m in mesures:
            for c in m.get("codes_http") or []:
                if int(c) not in codes:
                    codes.append(int(c))
        out["sql"] = int(round(statistics.median(sqls))) if sqls else None
        out["taille_ko"] = statistics.median(kos) if kos else None
        out["codes_http"] = codes
    else:
        appels = [int(m["appels_par_passage"]) for m in mesures if m.get("appels_par_passage") is not None]
        if appels:
            out["appels_par_passage"] = appels
    return out


def assembler_tours(
    tours_avant: list[dict[str, Any]],
    tours_apres: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Assemble les tours avant/après : médiane sur toutes les durées et verdict par section."""
    assemble: dict[str, list[dict[str, Any]]] = {"pages": [], "traitements": []}
    for cle, est_page, seuil_ms in (
        ("pages", True, SEUIL_PAGE_MS),
        ("traitements", False, SEUIL_TRAITEMENT_MS),
    ):
        noms: list[str] = []
        for tour in (*tours_avant, *tours_apres):
            for item in tour.get(cle) or []:
                nom = item["section"]
                if nom not in noms:
                    noms.append(nom)
        for nom in noms:
            mes_av = [m for t in tours_avant for m in (t.get(cle) or []) if m["section"] == nom]
            mes_ap = [m for t in tours_apres for m in (t.get(cle) or []) if m["section"] == nom]
            av = _agreger_cote(mes_av, est_page)
            ap = _agreger_cote(mes_ap, est_page)
            ecart_ms: Optional[float] = None
            ecart_pct: Optional[float] = None
            verdict: Optional[str] = None
            if (
                not av.get("erreur")
                and not ap.get("erreur")
                and av["mediane_ms"] is not None
                and ap["mediane_ms"] is not None
            ):
                ecart_ms, ecart_pct, verdict = calculer_verdict(
                    av["mediane_ms"], ap["mediane_ms"], seuil_ms=seuil_ms
                )
            assemble[cle].append({
                "section": nom,
                "avant": av,
                "apres": ap,
                "ecart_ms": ecart_ms,
                "ecart_pct": ecart_pct,
                "verdict": verdict,
            })
    return assemble


def _fmt_ms(val: Optional[float]) -> str:
    if val is None:
        return "-"
    if abs(val) >= 10:
        return f"{val:.1f}"
    if abs(val) >= 1:
        return f"{val:.2f}"
    return f"{val:.3f}"


def _fmt_ecart(ecart_ms: Optional[float], ecart_pct: Optional[float]) -> str:
    if ecart_ms is None:
        return "-"
    if abs(ecart_ms) >= 10:
        ms_txt = f"{ecart_ms:+.1f} ms"
    elif abs(ecart_ms) >= 1:
        ms_txt = f"{ecart_ms:+.2f} ms"
    else:
        ms_txt = f"{ecart_ms:+.3f} ms"
    pct_txt = f"({ecart_pct:+.1f} %)" if ecart_pct is not None else "(n/a)"
    return f"{ms_txt} {pct_txt}"


def _fmt_paire(v_av: Optional[str], v_ap: Optional[str]) -> str:
    if v_av is None and v_ap is None:
        return "-"
    return f"{v_av or '-'} -> {v_ap or '-'}"


def _note_http(av: dict[str, Any], ap: dict[str, Any]) -> str:
    c_av = [c for c in (av.get("codes_http") or []) if c != 200]
    c_ap = [c for c in (ap.get("codes_http") or []) if c != 200]
    if not c_av and not c_ap:
        return ""
    if c_av == c_ap:
        return f" [HTTP {','.join(str(c) for c in c_av)}]"
    parties = []
    if c_av:
        parties.append(f"avant: {','.join(str(c) for c in c_av)}")
    if c_ap:
        parties.append(f"après: {','.join(str(c) for c in c_ap)}")
    return f" [HTTP {' ; '.join(parties)}]"


def _texte_verdict(ligne: dict[str, Any], est_page: bool) -> str:
    av, ap = ligne["avant"], ligne["apres"]
    e_av, e_ap = av.get("erreur"), ap.get("erreur")
    if e_av or e_ap:
        if e_av and e_ap and e_av != e_ap:
            return f"erreur : {e_av} / {e_ap}"
        return f"erreur : {e_av or e_ap}"
    if av.get("absent") or ap.get("absent"):
        return "absent"
    verdict = ligne.get("verdict") or "-"
    if est_page:
        verdict += _note_http(av, ap)
    return verdict


def _formater_tableau(
    titre: str,
    entetes: list[str],
    lignes: list[list[str]],
    align_droite: set[int],
) -> str:
    largeurs = [len(h) for h in entetes]
    for row in lignes:
        for i, cell in enumerate(row):
            largeurs[i] = max(largeurs[i], len(cell))

    def _ligne(cells: list[str]) -> str:
        return " | ".join(
            cell.rjust(largeurs[i]) if i in align_droite else cell.ljust(largeurs[i])
            for i, cell in enumerate(cells)
        )

    sep = "-+-".join("-" * w for w in largeurs)
    bloc = [titre, _ligne(entetes), sep]
    if lignes:
        bloc.extend(_ligne(r) for r in lignes)
    else:
        bloc.append("(aucune mesure)")
    return "\n".join(bloc)


def formater_resultats(assemble: dict[str, list[dict[str, Any]]], ref_avant: str = "main") -> str:
    """Met en forme les deux tableaux alignés (Pages ; Traitements)."""
    lignes_pages: list[list[str]] = []
    for ligne in assemble.get("pages") or []:
        av, ap = ligne["avant"], ligne["apres"]
        sql_av = str(av["sql"]) if av.get("sql") is not None else None
        sql_ap = str(ap["sql"]) if ap.get("sql") is not None else None
        ko_av = f"{av['taille_ko']:.1f}" if av.get("taille_ko") is not None else None
        ko_ap = f"{ap['taille_ko']:.1f}" if ap.get("taille_ko") is not None else None
        lignes_pages.append([
            ligne["section"],
            _fmt_ms(av.get("mediane_ms")),
            _fmt_ms(ap.get("mediane_ms")),
            _fmt_ecart(ligne.get("ecart_ms"), ligne.get("ecart_pct")),
            _fmt_paire(sql_av, sql_ap),
            _fmt_paire(ko_av, ko_ap),
            _texte_verdict(ligne, est_page=True),
        ])

    lignes_traitements: list[list[str]] = []
    for ligne in assemble.get("traitements") or []:
        av, ap = ligne["avant"], ligne["apres"]
        lignes_traitements.append([
            ligne["section"],
            _fmt_ms(av.get("mediane_ms")),
            _fmt_ms(ap.get("mediane_ms")),
            _fmt_ecart(ligne.get("ecart_ms"), ligne.get("ecart_pct")),
            _texte_verdict(ligne, est_page=False),
        ])

    tab_pages = _formater_tableau(
        "Pages",
        ["Section", "Avant (ms)", "Après (ms)", "Écart", "SQL", "Ko", "Verdict"],
        lignes_pages,
        {1, 2, 3, 4, 5},
    )
    tab_traitements = _formater_tableau(
        "Traitements (ms / appel)",
        ["Section", "Avant (ms)", "Après (ms)", "Écart", "Verdict"],
        lignes_traitements,
        {1, 2, 3},
    )
    en_tete = f"Mesure de performance : {ref_avant} (avant) -> travail actuel (après)"
    return f"{en_tete}\n\n{tab_pages}\n\n{tab_traitements}"


def construire_json(
    assemble: dict[str, list[dict[str, Any]]],
    *,
    ref_avant: str,
    commit_avant: str = "",
    passages: int = 5,
    tours: int = 2,
    date_iso: Optional[str] = None,
) -> dict[str, Any]:
    """Construit le rapport JSON (durées brutes, référence git, date ; aucune donnée personnelle)."""
    return {
        "date": date_iso or datetime.now().astimezone().isoformat(timespec="seconds"),
        "ref_avant": ref_avant,
        "commit_avant": commit_avant,
        "passages": passages,
        "tours": tours,
        "pages": assemble.get("pages") or [],
        "traitements": assemble.get("traitements") or [],
    }


# ───────────────────────── Orchestration parent ─────────────────────────

def _commit_git(racine: Path, ref: str) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", ref],
        cwd=str(racine),
        capture_output=True,
        check=False,
    )
    return proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else ""


def _lancer_un_tour(
    script_path: Path,
    code_dir: Path,
    ref_data: Path,
    ref_config: Path,
    tmp_root: Path,
    tour_dir: Path,
    passages: int,
) -> dict[str, Any]:
    tour_data = tour_dir / "data"
    tour_config = tour_dir / "config"
    shutil.copytree(ref_data, tour_data)
    shutil.copytree(ref_config, tour_config)
    (tour_dir / ".env").write_text("", encoding="utf-8")
    sortie = tour_dir / "resultat.json"

    env = env_enfant(os.environ, tour_data, tour_config, tour_data / "jobhunter.db")
    cmd = [
        sys.executable,
        str(script_path),
        "--enfant",
        "--code-dir", str(code_dir),
        "--data-dir", str(tour_data),
        "--tmp-root", str(tmp_root),
        "--sortie", str(sortie),
        "--passages", str(passages),
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(tour_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-1500:]
        raise RuntimeError(f"Sous-processus de mesure en échec (code {proc.returncode}) :\n{detail}")
    return json.loads(sortie.read_text(encoding="utf-8"))


def _forcer_effacement(fonction: Callable[..., Any], chemin: str, _erreur: Any) -> None:
    """Windows refuse d'effacer un fichier en lecture seule (l'icône du programme l'est, sa copie aussi)."""
    try:
        os.chmod(chemin, stat.S_IWRITE)
        fonction(chemin)
    except OSError:
        pass      # encore ouvert : _effacer_dossier réessaie


def _effacer_dossier(dossier: Path) -> None:
    for _ in range(20):
        if dossier.exists():
            rappel = "onexc" if sys.version_info >= (3, 12) else "onerror"      # nom changé en Python 3.12
            shutil.rmtree(dossier, **{rappel: _forcer_effacement})
        if not dossier.exists():
            return
        time.sleep(0.25)
    print(f"Attention : à effacer à la main, des fichiers sont restés dans {dossier}", file=sys.stderr)


def lancer_mesure(
    ref_avant: str = "main",
    passages: int = 5,
    tours: int = 2,
    sortie_json: Optional[Path] = None,
    racine: Path = ROOT,
) -> dict[str, Any]:
    """Compare `ref_avant` et le dossier de travail actuel sur une copie isolée des données."""
    if passages < 1 or tours < 1:
        raise ValueError("--passages et --tours doivent être >= 1.")

    script_path = Path(__file__).resolve()
    commit_avant = _commit_git(racine, ref_avant)
    tmp_root = Path(tempfile.mkdtemp(prefix="jobhunter_perf_"))
    try:
        code_avant = preparer_code_avant(racine, ref_avant, tmp_root / "code_avant")
        code_apres = preparer_code_apres(racine, tmp_root / "code_apres")
        ref_data = tmp_root / "ref_data"
        ref_config = tmp_root / "ref_config"
        copier_donnees_reference(racine, ref_data, ref_config)

        tours_avant: list[dict[str, Any]] = []
        tours_apres: list[dict[str, Any]] = []
        for idx in range(1, tours + 1):
            for version, code_dir, cible in (
                ("avant", code_avant, tours_avant),
                ("apres", code_apres, tours_apres),
            ):
                tour_dir = tmp_root / f"tour_{idx}_{version}"
                tour_dir.mkdir(parents=True, exist_ok=True)
                try:
                    cible.append(
                        _lancer_un_tour(
                            script_path,
                            code_dir,
                            ref_data,
                            ref_config,
                            tmp_root,
                            tour_dir,
                            passages,
                        )
                    )
                finally:
                    _effacer_dossier(tour_dir)

        assemble = assembler_tours(tours_avant, tours_apres)
        rapport = construire_json(
            assemble,
            ref_avant=ref_avant,
            commit_avant=commit_avant,
            passages=passages,
            tours=tours,
        )
        print(formater_resultats(assemble, ref_avant=ref_avant))
        if sortie_json is not None:
            sortie_json.parent.mkdir(parents=True, exist_ok=True)
            sortie_json.write_text(json.dumps(rapport, ensure_ascii=False, indent=2), encoding="utf-8")
        return rapport
    finally:
        _effacer_dossier(tmp_root / "ref_data")   # données personnelles d'abord
        _effacer_dossier(tmp_root)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Compare la vitesse avant/après par section.")
    ap.add_argument("--avant", default="main", help="Référence git de comparaison (défaut : main)")
    ap.add_argument("--passages", type=int, default=5, help="Passages chronométrés par tour (défaut : 5)")
    ap.add_argument("--tours", type=int, default=2, help="Nombre de tours alternés avant/après (défaut : 2)")
    ap.add_argument("--json", dest="sortie_json", default=None, help="Enregistre le détail brut en JSON")
    # Options internes du sous-processus enfant
    ap.add_argument("--enfant", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--code-dir", dest="code_dir", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--data-dir", dest="data_dir", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--tmp-root", dest="tmp_root", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--sortie", dest="sortie", default=None, help=argparse.SUPPRESS)
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if args.enfant:
        executer_enfant(
            code_dir=Path(args.code_dir),
            data_dir=Path(args.data_dir),
            tmp_root=Path(args.tmp_root),
            sortie=Path(args.sortie),
            passages=args.passages,
        )
        return 0
    lancer_mesure(
        ref_avant=args.avant,
        passages=args.passages,
        tours=args.tours,
        sortie_json=Path(args.sortie_json) if args.sortie_json else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
