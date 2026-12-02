"""Fonctionnalités activables une par une (onglet Réglages → Fonctionnalités).

Chacun choisit ce dont il a besoin : seulement la veille d'offres, la veille + la notation,
ou toute la chaîne jusqu'à l'envoi automatique. La notation des offres reste toujours active :
c'est elle qui trie ce que les autres fonctionnalités traitent.

Les choix sont écrits dans criteres.yaml. Une clé absente vaut sa valeur par défaut, donc une
installation qui ne connaît pas encore cette rubrique garde son comportement d'avant.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class Feature:
    key: str                  # nom du champ du formulaire
    path: tuple[str, ...]     # emplacement dans criteres.yaml
    default: bool
    title: str
    description: str
    needs: str = ""           # prérequis, affiché à côté de l'interrupteur
    off_effect: str = ""      # ce qui se passe quand c'est coupé


FEATURES: list[Feature] = [
    Feature("alertes", ("alertes_email", "actif"), False,
            "Alertes emploi par email",
            "Lit dans ta boîte mail les alertes LinkedIn, Indeed, Welcome to the Jungle… toutes les 2 h et crée les offres.",
            needs="mail",
            off_effect="Ta boîte mail n'est plus lue."),
    Feature("pages_carrieres", ("fonctionnalites", "pages_carrieres"), True,
            "Veille des pages carrières",
            "Chaque matin à 7 h 40, lit les offres des entreprises que tu vises (Teamtailor, Lever, Ashby…).",
            off_effect="seules les alertes email et les imports à la main apportent des offres."),
    Feature("redaction", ("fonctionnalites", "redaction"), True,
            "Rédaction du CV et de la lettre",
            "Pour chaque offre qui passe ton seuil, l'IA rédige un CV et une lettre sur mesure, contrôlés comme par un ATS.",
            needs="llm",
            off_effect="les offres qualifiées attendent sur le dashboard ; un bouton « Rédiger le CV et la lettre » "
                       "le fait à la demande."),
    Feature("repondeur", ("questions_personnalisees", "actif"), True,
            "Réponses aux questions des formulaires",
            "Remplit les questions libres des formulaires de candidature à partir de ton profil, sans rien inventer.",
            needs="llm",
            off_effect="les questions libres te reviennent toujours."),
    Feature("pilote", ("envoi_automatique", "actif"), False,
            "Pilote automatique",
            "Envoie seul les meilleures candidatures, dans les limites de l'onglet Envoi, après un délai pour annuler.",
            needs="profil",
            off_effect="rien ne part sans ton clic."),
    Feature("suivi_reponses", ("suivi_reponses", "actif"), True,
            "Suivi des réponses des recruteurs",
            "Lit ta boîte mail toutes les 2 h, reconnaît les réponses à tes candidatures (refus, entretien, test…) "
            "et met le statut à jour. Ne répond jamais à ta place.",
            needs="mail",
            off_effect="tu notes toi-même « Entretien obtenu » ou « Refus » sur chaque fiche."),
    Feature("relances", ("relances", "actif"), False,
            "Relance unique à J+7",
            "Relance une seule fois, dans le même fil, les candidatures envoyées par email restées sans réponse. "
            "Vérifie d'abord qu'aucune réponse n'est arrivée.",
            needs="mail",
            off_effect="les candidatures à relancer sont listées sur le dashboard et dans le compte rendu."),
    Feature("spontanees", ("spontanees", "actif"), False,
            "Candidatures spontanées",
            "Chaque matin, cherche des entreprises qui n'ont rien publié, une raison précise de leur écrire et "
            "leur adresse publique, puis prépare un email court avec ton CV.",
            needs="llm",
            off_effect="seules les offres publiées sont traitées."),
    Feature("vie", ("sourcing", "vie", "actif"), False,
            "Offres VIE (Volontariat International en Entreprise)",
            "Chaque matin, lit les offres VIE du site officiel de Business France (Mon Volontariat International) "
            "proches de tes postes, dans les pays que tu acceptes (Réglages → Sources). Elles portent l'étiquette VIE "
            "et échappent au filtre de zone. Après ta candidature, suit l'offre (nombre de candidats, offre pourvue "
            "ou expirée) et ferme la candidature quand l'offre est terminée. Le site n'a pas d'API publique : "
            "JobHunter lit celle de sa page de recherche, qui peut changer sans prévenir.",
            off_effect="aucune offre VIE n'est lue ni suivie."),
    Feature("recap", ("compte_rendu", "actif"), True,
            "Compte rendu du matin",
            "Chaque matin : réponses reçues, envois, ce qui t'attend, problèmes et échéances. Part même quand rien "
            "ne s'est passé, pour que tu saches que JobHunter tourne.",
            needs="notif",
            off_effect="tu suis tout depuis le dashboard."),
    Feature("notifications", ("fonctionnalites", "notifications"), True,
            "Notifications",
            "Te prévient (bulle Windows, Discord, Telegram ou email) des offres qualifiées, des brouillons prêts, des envois et des réponses.",
            needs="notif",
            off_effect="tout reste visible sur le dashboard, rien n'est envoyé."),
]
BY_KEY = {f.key: f for f in FEATURES}


def _get(c: dict, path: tuple[str, ...]) -> Any:
    node: Any = c
    for k in path:
        if not isinstance(node, dict):
            return None
        node = node.get(k)
    return node


def enabled(key: str, c: Optional[dict] = None) -> bool:
    """True si la fonctionnalité est active. En cas de criteres.yaml illisible : valeur par défaut."""
    f = BY_KEY[key]
    if c is None:
        try:
            from app.config import load_criteres
            c = load_criteres() or {}
        except Exception:  # noqa: BLE001  un fichier cassé ne doit pas tout arrêter
            return f.default
    value = _get(c, f.path)
    return f.default if value is None else bool(value)


def form_changes(form) -> dict[tuple, Any]:
    return {f.path: form.get(f"feat_{f.key}") in ("1", "on", "true") for f in FEATURES}
