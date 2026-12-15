"""Tests légers pour scripts/mesure_perf.py (aucune mesure complète ni Chromium)."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _charger_module():
    chemin = Path(__file__).resolve().parent.parent / "scripts" / "mesure_perf.py"
    spec = importlib.util.spec_from_file_location("mesure_perf", chemin)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


MP = _charger_module()


# ───────────────────────── Verdict et seuils ─────────────────────────

@pytest.mark.parametrize(
    ("avant", "apres", "seuil_ms", "attendu"),
    [
        # Pages (seuil 15 % et 5 ms)
        (100.0, 90.0, MP.SEUIL_PAGE_MS, "stable"),       # -10 % (< 15 %)
        (10.0, 6.0, MP.SEUIL_PAGE_MS, "stable"),         # -40 % mais -4 ms (< 5 ms)
        (100.0, 85.0, MP.SEUIL_PAGE_MS, "plus rapide"),  # -15 % et -15 ms (borne)
        (10.0, 5.0, MP.SEUIL_PAGE_MS, "plus rapide"),    # -50 % et -5 ms (borne)
        (100.0, 115.0, MP.SEUIL_PAGE_MS, "plus lent"),   # +15 % et +15 ms (borne)
        (40.0, 60.0, MP.SEUIL_PAGE_MS, "plus lent"),
        # Traitements (seuil 15 % et 0,5 ms)
        (1.0, 0.6, MP.SEUIL_TRAITEMENT_MS, "stable"),        # -40 % mais -0,4 ms (< 0,5 ms)
        (10.0, 11.0, MP.SEUIL_TRAITEMENT_MS, "stable"),      # +1 ms mais +10 % (< 15 %)
        (2.0, 1.5, MP.SEUIL_TRAITEMENT_MS, "plus rapide"),   # -25 % et -0,5 ms
        (2.0, 2.5, MP.SEUIL_TRAITEMENT_MS, "plus lent"),     # +25 % et +0,5 ms
    ],
)
def test_verdict_seuils(avant, apres, seuil_ms, attendu):
    ecart_ms, ecart_pct, verdict = MP.calculer_verdict(avant, apres, seuil_ms=seuil_ms)
    assert verdict == attendu
    assert ecart_ms == pytest.approx(apres - avant)
    assert ecart_pct == pytest.approx(((apres - avant) / avant) * 100.0)


def test_verdict_division_par_zero():
    ecart_ms, ecart_pct, verdict = MP.calculer_verdict(0.0, 0.0, seuil_ms=MP.SEUIL_PAGE_MS)
    assert ecart_ms == 0.0
    assert ecart_pct is None
    assert verdict == "stable"

    ecart_ms, ecart_pct, verdict = MP.calculer_verdict(0.0, 0.3, seuil_ms=MP.SEUIL_TRAITEMENT_MS)
    assert ecart_ms == pytest.approx(0.3)
    assert ecart_pct is None
    assert verdict == "stable"

    ecart_ms, ecart_pct, verdict = MP.calculer_verdict(0.0, 12.0, seuil_ms=MP.SEUIL_PAGE_MS)
    assert ecart_ms == pytest.approx(12.0)
    assert ecart_pct is None
    assert verdict == "plus lent"


# ───────────────────────── Assemblage multi-tours ─────────────────────────

def test_assemblage_medianes_plusieurs_tours():
    # Les durées de tous les tours sont concaténées : médiane([10, 12, 14, 100, 102]) == 14.0
    tours_avant = [
        {
            "pages": [
                {
                    "section": "Accueil",
                    "durees_ms": [10.0, 12.0, 14.0],
                    "sql": [10, 10, 12],
                    "tailles_ko": [20.0, 20.0, 22.0],
                    "codes_http": [200, 200, 200],
                    "erreur": None,
                },
                {"section": "Wiki", "erreur": "RuntimeError"},
            ],
            "traitements": [
                {
                    "section": "Email : lecture des en-têtes",
                    "durees_ms": [2.0, 2.2],
                    "appels_par_passage": 50,
                    "erreur": None,
                },
            ],
        },
        {
            "pages": [
                {
                    "section": "Accueil",
                    "durees_ms": [100.0, 102.0],
                    "sql": [10, 10],
                    "tailles_ko": [20.0, 20.0],
                    "codes_http": [200, 200],
                    "erreur": None,
                },
                {"section": "Wiki", "erreur": "RuntimeError"},
            ],
            "traitements": [
                {
                    "section": "Email : lecture des en-têtes",
                    "durees_ms": [2.4, 2.6],
                    "appels_par_passage": 50,
                    "erreur": None,
                },
            ],
        },
    ]
    tours_apres = [
        {
            "pages": [
                {
                    "section": "Accueil",
                    "durees_ms": [8.0, 8.0, 8.0],
                    "sql": [5, 5, 5],
                    "tailles_ko": [19.5, 19.5, 19.5],
                    "codes_http": [200, 200, 200],
                    "erreur": None,
                },
                {
                    "section": "Wiki",
                    "durees_ms": [15.0],
                    "sql": [3],
                    "tailles_ko": [12.0],
                    "codes_http": [200],
                    "erreur": None,
                },
            ],
            "traitements": [
                {
                    "section": "Email : lecture des en-têtes",
                    "durees_ms": [1.0, 1.2],
                    "appels_par_passage": 100,
                    "erreur": None,
                },
            ],
        },
        {
            "pages": [
                {
                    "section": "Accueil",
                    "durees_ms": [8.0, 8.0],
                    "sql": [5, 5],
                    "tailles_ko": [19.5, 19.5],
                    "codes_http": [200, 200],
                    "erreur": None,
                },
                {
                    "section": "Wiki",
                    "durees_ms": [16.0],
                    "sql": [3],
                    "tailles_ko": [12.0],
                    "codes_http": [200],
                    "erreur": None,
                },
            ],
            "traitements": [
                {
                    "section": "Email : lecture des en-têtes",
                    "durees_ms": [1.4, 1.6],
                    "appels_par_passage": 100,
                    "erreur": None,
                },
            ],
        },
    ]

    assemble = MP.assembler_tours(tours_avant, tours_apres)
    accueil, wiki = assemble["pages"]
    assert accueil["avant"]["durees_ms"] == [10.0, 12.0, 14.0, 100.0, 102.0]
    assert accueil["avant"]["mediane_ms"] == pytest.approx(14.0)
    assert accueil["apres"]["mediane_ms"] == pytest.approx(8.0)
    assert accueil["avant"]["sql"] == 10
    assert accueil["apres"]["sql"] == 5
    assert accueil["avant"]["taille_ko"] == pytest.approx(20.0)
    assert accueil["verdict"] == "plus rapide"  # -6 ms (-42,9 %)

    assert wiki["avant"]["erreur"] == "RuntimeError"
    assert wiki["avant"]["mediane_ms"] is None
    assert wiki["verdict"] is None

    email_tr = assemble["traitements"][0]
    assert email_tr["avant"]["mediane_ms"] == pytest.approx(2.3)
    assert email_tr["apres"]["mediane_ms"] == pytest.approx(1.3)
    assert email_tr["verdict"] == "plus rapide"  # -1,0 ms (-43,5 %)

    rapport = MP.construire_json(assemble, ref_avant="main", commit_avant="abc1234", passages=3, tours=2)
    assert rapport["ref_avant"] == "main"
    assert rapport["date"]
    assert rapport["pages"][0]["avant"]["durees_ms"] == [10.0, 12.0, 14.0, 100.0, 102.0]


# ───────────────────────── Mise en forme du tableau ─────────────────────────

def test_mise_en_forme_tableau_erreur_et_http():
    assemble = {
        "pages": [
            {
                "section": "Accueil",
                "avant": {"mediane_ms": 40.0, "sql": 12, "taille_ko": 25.0, "codes_http": [200], "erreur": None},
                "apres": {"mediane_ms": 20.0, "sql": 6, "taille_ko": 24.5, "codes_http": [200], "erreur": None},
                "ecart_ms": -20.0,
                "ecart_pct": -50.0,
                "verdict": "plus rapide",
            },
            {
                "section": "Statistiques",
                "avant": {"mediane_ms": None, "sql": None, "taille_ko": None, "codes_http": [], "erreur": "OperationalError"},
                "apres": {"mediane_ms": 18.0, "sql": 4, "taille_ko": 10.0, "codes_http": [200], "erreur": None},
                "ecart_ms": None,
                "ecart_pct": None,
                "verdict": None,
            },
            {
                "section": "Profil",
                "avant": {"mediane_ms": 15.0, "sql": 2, "taille_ko": 5.0, "codes_http": [303], "erreur": None},
                "apres": {"mediane_ms": 15.2, "sql": 2, "taille_ko": 5.0, "codes_http": [303], "erreur": None},
                "ecart_ms": 0.2,
                "ecart_pct": 1.33,
                "verdict": "stable",
            },
        ],
        "traitements": [
            {
                "section": "Opposition : vérifier une adresse",
                "avant": {"mediane_ms": 0.05, "erreur": None},
                "apres": {"mediane_ms": 0.04, "erreur": None},
                "ecart_ms": -0.01,
                "ecart_pct": -20.0,
                "verdict": "stable",
            },
            {
                "section": "PDF : un CV",
                "avant": {"mediane_ms": None, "erreur": "FileNotFoundError"},
                "apres": {"mediane_ms": None, "erreur": "FileNotFoundError"},
                "ecart_ms": None,
                "ecart_pct": None,
                "verdict": None,
            },
        ],
    }

    texte = MP.formater_resultats(assemble, ref_avant="main")
    assert "Pages" in texte
    assert "Traitements" in texte
    assert "12 -> 6" in texte
    assert "25.0 -> 24.5" in texte
    assert "plus rapide" in texte
    assert "erreur : OperationalError" in texte
    assert "erreur : FileNotFoundError" in texte
    assert "HTTP 303" in texte

    # Les lignes d'un même tableau ont toutes la même largeur (alignement)
    lignes_pages = [l for l in texte.splitlines() if " | " in l][:4]
    assert len({len(l) for l in lignes_pages}) == 1


# ───────────────────────── Copie des données ─────────────────────────

def _creer_sqlite(chemin: Path, table: str, valeur: str) -> None:
    conn = sqlite3.connect(str(chemin))
    try:
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val TEXT)")
        conn.execute(f"INSERT INTO {table} (val) VALUES (?)", (valeur,))
        conn.commit()
    finally:
        conn.close()


def _inventaire_dossier(racine: Path) -> dict[str, bytes]:
    return {
        p.relative_to(racine).as_posix(): p.read_bytes()
        for p in sorted(racine.rglob("*"))
        if p.is_file()
    }


def test_copie_donnees_sans_secrets_ni_sorties(tmp_path):
    src = tmp_path / "projet_factice"
    src_data = src / "data"
    src_cfg = src / "config"
    src_data.mkdir(parents=True)
    src_cfg.mkdir(parents=True)

    (src / ".env").write_text("MISTRAL_API_KEY=secret\n", encoding="utf-8")
    _creer_sqlite(src_data / "jobhunter.db", "items", "offre_1")
    _creer_sqlite(src_data / "notifications.sqlite", "notifs", "notif_1")
    _creer_sqlite(src_data / "geo_cache.sqlite", "villes", "Rennes")
    (src_data / "oppositions.json").write_text('{"adresses": []}', encoding="utf-8")
    (src_data / "bienvenue.json").write_text("{}", encoding="utf-8")
    (src_data / "mail_oauth.json").write_text('{"access_token": "prive"}', encoding="utf-8")
    (src_data / "photo_profil.png").write_bytes(b"\x89PNG\r\n\x1a\nfaux")
    (src_data / "jobhunter.log").write_text("journal\n", encoding="utf-8")
    (src_data / "output").mkdir()
    (src_data / "output" / "cv.pdf").write_bytes(b"%PDF-1.4")
    (src_data / "browser_profile").mkdir()
    (src_data / "browser_profile" / "Cookies").write_bytes(b"cookies")
    (src_cfg / "criteres.yaml").write_text("postes_cibles: [Produit]\n", encoding="utf-8")
    (src_cfg / "profil_maitre.json").write_text('{"valide": true}', encoding="utf-8")

    avant_src = _inventaire_dossier(src)

    dst_root = tmp_path / "copie"
    dst_data = dst_root / "data"
    dst_cfg = dst_root / "config"
    MP.copier_donnees_reference(src, dst_data, dst_cfg)

    # Fichiers attendus présents et lisibles
    for nom, table, attendu in (
        ("jobhunter.db", "items", "offre_1"),
        ("notifications.sqlite", "notifs", "notif_1"),
        ("geo_cache.sqlite", "villes", "Rennes"),
    ):
        conn = sqlite3.connect(str(dst_data / nom))
        try:
            assert conn.execute(f"SELECT val FROM {table}").fetchall() == [(attendu,)]
        finally:
            conn.close()

    assert (dst_data / "oppositions.json").read_text(encoding="utf-8") == '{"adresses": []}'
    assert (dst_data / "bienvenue.json").read_text(encoding="utf-8") == "{}"
    assert (dst_data / "photo_profil.png").read_bytes() == b"\x89PNG\r\n\x1a\nfaux"
    assert (dst_cfg / "criteres.yaml").read_text(encoding="utf-8") == "postes_cibles: [Produit]\n"
    assert (dst_cfg / "profil_maitre.json").read_text(encoding="utf-8") == '{"valide": true}'

    # Fichiers exclus absents
    assert not (dst_data / "mail_oauth.json").exists()
    assert not (dst_data / "jobhunter.log").exists()
    assert not (dst_data / "output").exists()
    assert not (dst_data / "browser_profile").exists()
    assert not (dst_root / ".env").exists()
    assert not (dst_data / ".env").exists()
    assert not (dst_cfg / ".env").exists()

    # Source strictement inchangée
    assert _inventaire_dossier(src) == avant_src


# ───────────────────────── Environnement et garde-fous enfant ─────────────────────────

def test_env_enfant_sans_cles_ni_mots_de_passe(tmp_path):
    base = {
        "PATH": "/usr/bin",
        "SYSTEMROOT": "C:\\Windows",
        "MISTRAL_API_KEY": "sk-123",
        "GEMINI_API_KEY": "gm-456",
        "TELEGRAM_BOT_TOKEN": "tok-789",
        "MAIL_PASSWORD": "mdp",
        "GMAIL_APP_PASSWORD": "app",
        "DISCORD_WEBHOOK_URL": "https://discord.invalid/hook",
        "FRANCE_TRAVAIL_CLIENT_SECRET": "sec",
        "custom_secret": "x",
        "my_token_value": "y",
        "HOST_DATABASE_URL": "postgresql://interdit",
        "PYTHONPATH": "C:\\jobhunter",
    }
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    db_path = data_dir / "jobhunter.db"

    env = MP.env_enfant(base, data_dir, cfg_dir, db_path)

    for k in env:
        for mot in ("KEY", "TOKEN", "PASSWORD", "WEBHOOK", "SECRET"):
            assert mot not in k.upper(), f"Variable sensible conservée : {k}"
    assert "HOST_DATABASE_URL" not in env
    assert "PYTHONPATH" not in env
    assert env["PATH"] == "/usr/bin"
    assert env["SYSTEMROOT"] == "C:\\Windows"
    assert env["DATA_DIR"] == str(data_dir)
    assert env["CONFIG_DIR"] == str(cfg_dir)
    assert env["DATABASE_URL"] == f"sqlite:///{db_path.resolve().as_posix()}"
    assert env["JOBHUNTER_RUNTIME"] == "off"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_verifier_isolation(tmp_path):
    racine_tmp = tmp_path / "iso"
    data_ok = racine_tmp / "data"
    cfg_ok = racine_tmp / "config"
    url_ok = f"sqlite:///{(data_ok / 'jobhunter.db').resolve().as_posix()}"

    MP.verifier_isolation(racine_tmp, SimpleNamespace(data_dir=data_ok, config_dir=cfg_ok, database_url=url_ok), url_ok)

    with pytest.raises(RuntimeError):
        MP.verifier_isolation(
            racine_tmp,
            SimpleNamespace(data_dir=tmp_path / "hors", config_dir=cfg_ok, database_url=url_ok),
        )

    url_hors = f"sqlite:///{(tmp_path / 'hors.db').resolve().as_posix()}"
    with pytest.raises(RuntimeError):
        MP.verifier_isolation(
            racine_tmp,
            SimpleNamespace(data_dir=data_ok, config_dir=cfg_ok, database_url=url_hors),
        )


def test_effacement_fichier_en_lecture_seule_et_avertissement(tmp_path, monkeypatch, capsys):
    d = tmp_path / "copie"
    (d / "app").mkdir(parents=True)
    icone = d / "app" / "icone.ico"
    icone.write_bytes(b"x")
    icone.chmod(0o444)                                   # comme app/api/static/jobhunter.ico
    MP._effacer_dossier(d)
    assert not d.exists() and capsys.readouterr().err == ""

    d.mkdir()
    monkeypatch.setattr(MP.time, "sleep", lambda s: None)
    monkeypatch.setattr(MP.shutil, "rmtree", lambda p, **k: None)      # effacement impossible : on le dit
    MP._effacer_dossier(d)
    assert str(d) in capsys.readouterr().err
