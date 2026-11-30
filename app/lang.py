"""Langue d'une annonce (français ou anglais), sans appel à l'IA.

Sert à écrire la lettre, le message et (si tu l'as choisi) le CV dans la langue de l'offre : une start-up
parisienne qui publie en anglais attend une candidature en anglais.
"""
from __future__ import annotations

import re

FR_WORDS = {"le", "la", "les", "des", "du", "et", "est", "nous", "vous", "pour", "avec", "une", "dans", "sur",
            "votre", "notre", "vos", "nos", "sera", "poste", "missions", "profil", "équipe", "equipe", "au",
            "aux", "qui", "que", "en", "par", "ou", "être", "etre", "chez", "afin", "selon"}
EN_WORDS = {"the", "and", "is", "we", "you", "for", "with", "our", "your", "in", "on", "will", "role", "team",
            "are", "to", "of", "as", "be", "this", "that", "who", "what", "about", "join", "us", "experience",
            "responsibilities", "requirements", "skills", "work", "an", "or", "from"}


def detect(text: str) -> str:
    """'en' si l'annonce est nettement en anglais, sinon 'fr' (en cas de doute : français)."""
    words = re.findall(r"[a-zà-ÿ']+", (text or "").lower()[:6000])
    if len(words) < 20:
        return "fr"
    fr = sum(w in FR_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    return "en" if en > 1.5 * fr and en >= 8 else "fr"


def preferred(profile_prefs: dict, offer_text: str) -> str:
    """Langue de la candidature selon le réglage du profil :
    'offre' (défaut) = celle de l'annonce ; 'fr' = toujours en français."""
    choice = str((profile_prefs or {}).get("langue_candidature", "offre")).lower()
    if choice == "fr":
        return "fr"
    if choice == "en":
        return "en"
    return detect(offer_text)

