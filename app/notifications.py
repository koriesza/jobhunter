"""Historique des notifications (onglet « Notifications ») : chaque notify() y est enregistré, même quand les envois
(bulle Windows, Discord, Telegram, email) sont coupés dans Réglages.

Rangées dans leur propre petit fichier SQLite, data/notifications.sqlite, et non dans data/jobhunter.db : notify()
est souvent appelé au milieu d'une transaction de la base principale (réponse d'un recruteur, rebond…). Une
écriture dans le même fichier depuis une autre connexion attendrait la fin de cette transaction (jusqu'à 30 s),
et pourrait même la faire échouer. Ici, rien ne bloque, et une notification ratée ne casse jamais le pipeline.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

from app.config import get_settings

log = logging.getLogger(__name__)
CONSERVATION_LUES_JOURS = 180         # notifications lues effacées au bout de 6 mois ; les non lues restent

# type -> (libellé du filtre, icône)
TYPES: dict[str, tuple[str, str]] = {
    "offre": ("Nouvelles offres", "target"),
    "a_valider": ("À valider", "file"),
    "envoi": ("Envois", "send"),
    "reponse": ("Réponses recruteurs", "user"),
    "entretien": ("Entretiens", "flag"),
    "rebond": ("Rebonds", "alert"),
    "action": ("À faire toi-même", "hand"),
    "erreur": ("Erreurs", "x"),
    "info": ("Infos", "check"),
}
# Type deviné d'après l'icône du message, quand l'appelant ne le précise pas
_PAR_ICONE = [("🎯", "offre"), ("📝", "a_valider"), ("✉️", "a_valider"), ("🟠", "a_valider"), ("✅", "envoi"),
              ("🤖", "envoi"), ("↩️", "envoi"), ("📭", "rebond"), ("⛔", "erreur"), ("🖐", "action"), ("✋", "action"),
              ("🔁", "action"), ("🔎", "action"), ("👀", "reponse"), ("📅", "entretien"), ("🎉", "reponse"),
              ("🧪", "reponse"), ("📬", "reponse"), ("📪", "reponse")]
_LIEN_OFFRE = re.compile(r"/offers/(\d+)")
_URL = re.compile(r"https?://\S+")
_ICONE_TETE = re.compile(r"^[^\w«\"'(\[]+")


def deviner_type(text: str) -> str:
    debut = (text or "").lstrip()[:4]
    return next((k for icone, k in _PAR_ICONE if debut.startswith(icone)), "info")


def offre_citee(text: str) -> Optional[int]:
    m = _LIEN_OFFRE.search(text or "")
    return int(m.group(1)) if m else None


def _chemin() -> Path:
    return get_settings().data_dir / "notifications.sqlite"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    p = _chemin()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cree_le TEXT NOT NULL,          -- ISO 8601, UTC
            type TEXT NOT NULL,
            texte TEXT NOT NULL,
            offre_id INTEGER,
            lue_le TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS i_notif_non_lues ON notifications (lue_le, type)")
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def enregistrer(text: str, kind: Optional[str] = None, offer_id: Optional[int] = None) -> Optional[int]:
    """Ajoute une notification. Ne lève jamais : l'historique est un plus, pas une condition."""
    kind = kind if kind in TYPES else deviner_type(text)
    offer_id = offer_id or offre_citee(text)
    try:
        with _connect() as conn:
            cur = conn.execute("INSERT INTO notifications (cree_le, type, texte, offre_id) VALUES (?, ?, ?, ?)",
                               (_now(), kind, (text or "").strip()[:4000], offer_id))
            return cur.lastrowid
    except sqlite3.Error as e:
        log.warning("Notification non enregistrée dans l'historique : %s", e)
        return None


def _filtre(kind: Optional[str], non_lues: bool) -> tuple[str, list]:
    where, args = [], []
    if kind in TYPES:
        where.append("type = ?")
        args.append(kind)
    if non_lues:
        where.append("lue_le IS NULL")
    return (" WHERE " + " AND ".join(where)) if where else "", args


def lister(kind: Optional[str] = None, non_lues: bool = False, limite: int = 200) -> list[dict]:
    try:
        with _connect() as conn:
            w, args = _filtre(kind, non_lues)
            rows = [dict(r) for r in conn.execute(
                f"SELECT * FROM notifications{w} ORDER BY id DESC LIMIT ?", (*args, limite)
            ).fetchall()]
    except sqlite3.Error as e:
        log.warning("Historique des notifications illisible : %s", e)
        return []
    out = []
    for d in rows:
        d["cree_le"] = datetime.fromisoformat(d["cree_le"])
        lignes = d["texte"].splitlines()
        d["titre"], d["details"] = (lignes[0] if lignes else ""), [x for x in lignes[1:] if x.strip()]
        # Pour l'écran : sans l'icône de tête (le type a la sienne) ni les liens bruts (le clic mène à l'offre)
        d["titre_court"] = _ICONE_TETE.sub("", d["titre"]) or d["titre"]
        d["details_courts"] = [y for y in (_URL.sub("", x).strip().rstrip(" :").strip() for x in d["details"]) if y]
        out.append(d)
    return out


def compter_non_lues() -> dict[str, int]:
    """{type: nombre de non lues} et « total »."""
    try:
        with _connect() as conn:
            rows = [(r[0], r[1]) for r in conn.execute(
                "SELECT type, COUNT(*) FROM notifications WHERE lue_le IS NULL GROUP BY type"
            ).fetchall()]
    except sqlite3.Error:
        return {"total": 0}
    out = {t: n for t, n in rows}
    out["total"] = sum(out.values())
    return out


def non_lues() -> int:
    return compter_non_lues().get("total", 0)


def obtenir(notif_id: int) -> Optional[dict]:
    try:
        with _connect() as conn:
            r = conn.execute("SELECT * FROM notifications WHERE id = ?", (notif_id,)).fetchone()
            return dict(r) if r else None
    except sqlite3.Error:
        return None


def marquer_lues(ids: Optional[Iterable[int]] = None, kind: Optional[str] = None) -> int:
    """ids donnés : ces notifications ; sinon toutes les non lues (du type demandé s'il y en a un)."""
    try:
        with _connect() as conn:
            if ids is not None:
                ids = [int(i) for i in ids]
                if not ids:
                    return 0
                q = f"UPDATE notifications SET lue_le = ? WHERE lue_le IS NULL AND id IN ({','.join('?' * len(ids))})"
                return conn.execute(q, (_now(), *ids)).rowcount
            w, args = _filtre(kind, True)
            return conn.execute(f"UPDATE notifications SET lue_le = ?{w}", (_now(), *args)).rowcount
    except sqlite3.Error as e:
        log.warning("Notifications non marquées comme lues : %s", e)
        return 0


def purger(maintenant: Optional[datetime] = None) -> int:
    limite = ((maintenant or datetime.now(timezone.utc)) - timedelta(days=CONSERVATION_LUES_JOURS)).isoformat()
    try:
        with _connect() as conn:
            return conn.execute("DELETE FROM notifications WHERE lue_le IS NOT NULL AND cree_le < ?", (limite,)).rowcount
    except sqlite3.Error:
        return 0
