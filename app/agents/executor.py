"""Agent 4 — Exécuteur : pré-remplit le formulaire, puis S'ARRÊTE avant l'envoi.

À lancer sur Windows, avec un navigateur visible :
    python -m app.agents.executor --offer-id 12              # décision via dashboard (1 clic) ou clic direct dans la page
    python -m app.agents.executor --offer-id 12 --mode terminal
    python -m app.agents.executor --next                     # toutes les offres APPROVED, une par une

Ce que le script fait :
  1. Ouvre l'URL de candidature dans un Chromium visible (profil persistant : tes connexions restent).
  2. Remplit les champs reconnus (identité, contacts, CV, lettre, message) SANS toucher aux
     cases de consentement ni aux questions qu'il ne comprend pas (listées dans le rapport).
  3. Encadre le bouton d'envoi en rouge, affiche un bandeau, fait une capture, t'envoie une notif.
  4. Attend TA décision, au choix :
       - tu cliques toi-même sur « Envoyer » dans la page            -> détecté, marqué APPLIED
       - tu cliques « Confirmer l'envoi » sur le dashboard           -> le script clique pour toi
       - tu tapes « o » dans le terminal (--mode terminal)           -> le script clique pour toi
       - annulation / fermeture de l'onglet / délai dépassé          -> rien n'est envoyé
Aucun envoi n'a lieu sans une action explicite de ta part.
"""
from __future__ import annotations

import argparse
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Optional

from playwright.sync_api import Locator, Page, sync_playwright

from app import type_contrat
from app.config import get_settings, load_criteres

log = logging.getLogger("executor")


# ───────────────────────── Données à saisir ─────────────────────────

@dataclass
class ApplicantData:
    first_name: str
    last_name: str
    email: str
    phone: str = ""
    city: str = ""
    linkedin: str = ""
    portfolio: str = ""
    current_company: str = ""
    cv_path: Optional[Path] = None
    letter_path: Optional[Path] = None
    message: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


@dataclass
class FillReport:
    filled: dict[str, str] = field(default_factory=dict)       # champ -> clé de donnée
    uploaded: dict[str, str] = field(default_factory=dict)
    left_for_you: list[str] = field(default_factory=list)      # champs non reconnus / requis vides
    submit_found: bool = False
    consents_checked: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)            # mode auto : raisons de non-envoi
    confirmed: Optional[bool] = None                            # mode auto : page de confirmation détectée
    answered: dict[str, str] = field(default_factory=dict)      # questions personnalisées remplies (Répondeur)
    to_review: list[str] = field(default_factory=list)          # réponses rédigées ou incertaines : à relire
    questions: list[dict] = field(default_factory=list)         # détail question par question
    remembered: int = 0                                         # réponses ajoutées à reponses_validees.json
    contrat_detecte: Optional[str] = None                       # ex. « Stage : durée du stage : 5 à 6 mois… »
    captcha_only: bool = False                                  # tout est rempli, seul le CAPTCHA bloque : envoi auto dès qu'il est résolu
    captcha_bloque: bool = False                                # pilote auto arrêté par un CAPTCHA, tout le reste prêt → file « CAPTCHA en rafale »

    def as_dict(self) -> dict:
        return {"filled": self.filled, "uploaded": self.uploaded, "left_for_you": self.left_for_you,
                "submit_found": self.submit_found, "consents_checked": self.consents_checked,
                "blocked": self.blocked, "confirmed": self.confirmed, "answered": self.answered,
                "to_review": self.to_review, "questions": self.questions, "remembered": self.remembered,
                "contrat_detecte": self.contrat_detecte, "captcha_only": self.captcha_only,
                "captcha_bloque": self.captcha_bloque}


# ───────────────────────── Reconnaissance des champs ─────────────────────────
# Ordre important : le premier motif qui correspond gagne.

TEXT_PATTERNS: list[tuple[str, str]] = [
    ("linkedin", r"linkedin"),
    ("portfolio", r"portfolio|site( web| internet| perso)?\b|website|github|url"),
    ("email", r"e-?mail|courriel|adresse electronique"),
    ("phone", r"t[eé]l[eé]phone|\bphone|mobile|portable|\btel\b"),
    ("first_name", r"pr[eé]nom|first.?name|given.?name|\bfname\b"),
    ("last_name", r"(^|[^a-z])nom( de famille)?([^a-z]|$)(?!.*complet)|last.?name|family.?name|surname|\blname\b"),
    ("full_name", r"nom complet|full.?name|^name$|^nom$|votre nom|\bname\b"),
    ("current_company", r"entreprise actuelle|current (company|employer)|\borg\b|soci[eé]t[eé] actuelle|"
                        r"current or (last|previous|most recent) (company|employer)|"
                        r"(last|previous|most recent|latest) (company|employer)|dernier employeur|"
                        r"derni[eè]re entreprise|entreprise (actuelle|r[eé]cente) ou"),
    ("city", r"\bville\b|\bcity\b|\blocalisation\b|\blocation\b|lieu de r[eé]sidence"),   # pas « relocation »
]
TEXTAREA_PATTERNS: list[tuple[str, str]] = [
    ("message", r"motivation|cover|lettre|message|pourquoi|why|additional|compl[eé]mentaire|comments?|pr[eé]sentez"),
]
# Question précise (« Pourquoi Alan ? ») : confiée au Répondeur s'il est actif, plutôt que d'y coller le message générique
SPECIFIC_QUESTION_RE = re.compile(r"pourquoi|why|motivations? (pour|a)|what leads|qu.est-ce qui|tell us|parlez-nous|decri|describe")
GENERIC_MESSAGE_RE = re.compile(r"cover|lettre|additional|complementaire|comments?|^message|votre message")
FILE_PATTERNS: list[tuple[str, str]] = [
    ("letter_path", r"lettre|cover"),
    ("cv_path", r"\bcv\b|resume|r[eé]sum[eé]|curriculum|cv_|_cv"),
]
SUBMIT_SELECTORS = [
    "button[type=submit]", "input[type=submit]",
    "button:has-text('Envoyer')", "button:has-text('Postuler')", "button:has-text('Soumettre')",
    "button:has-text('Submit')", "button:has-text('Apply')", "button:has-text('Send application')",
]
# Formulaires hors candidature (connexion, newsletter, recherche…) : écartés en repli si aucun formulaire rempli
OTHER_FORM_RE = re.compile(
    r"login|log_in|signin|sign_in|sign-in|connexion|auto_join|newsletter|subscribe|abonn|(?<!re)search|recherche|alert",
    re.I,
)

DESCRIBE_JS = """el => {
  const txt = n => (n && n.innerText || '').trim();
  let label = '';
  if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = txt(l); }
  if (!label && el.closest('label')) label = txt(el.closest('label'));
  if (!label && el.getAttribute('aria-labelledby')) {
    label = el.getAttribute('aria-labelledby').split(' ').map(i => txt(document.getElementById(i))).join(' ');
  }
  if (!label) {  // ATS type Lever / Greenhouse : label dans le conteneur parent
    const box = el.closest('.application-question, .field, .form-group, li, fieldset');
    if (box) { const l = box.querySelector('label, .application-label, legend'); if (l) label = txt(l); }
  }
  const r = el.getBoundingClientRect();
  return {
    tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(), name: el.name || '', id: el.id || '',
    placeholder: el.placeholder || '', aria: el.getAttribute('aria-label') || '', label: label.slice(0, 200),
    required: el.required || el.getAttribute('aria-required') === 'true' || /\\*\\s*$/.test(label),
    value: el.value || '', visible: r.width > 0 && r.height > 0, done: el.dataset.jh === '1',
  };
}"""


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().strip()


def name_key(label: str) -> str:
    """Champ « nom » d'un ATS (Ashby : #_systemfield_name) : nom complet par défaut, mais l'entreprise peut
    l'intituler « First name » et ajouter un champ « Last name » à côté (formulaire Alan)."""
    lab = _norm(label or "")
    if re.search(r"nom complet|full.?name|nom et prenom|prenom et nom|first and last|name and surname", lab):
        return "full_name"
    if re.search(r"prenom|first.?name|given.?name", lab):
        return "first_name"
    if re.search(r"last.?name|family.?name|surname|nom de famille", lab):
        return "last_name"
    return "full_name"


def _match(desc: str, patterns: list[tuple[str, str]]) -> Optional[str]:
    d = _norm(desc)
    for key, pat in patterns:
        if re.search(_norm(pat), d):
            return key
    return None


# ───────────────────────── Adaptateurs ATS ─────────────────────────

# Ouverture générique du formulaire caché derrière « Postuler » (aucun nom de site)
COOKIE_REFUSE_RE = re.compile(r"^\s*(tout refuser|refuser|continuer sans accepter|reject all|decline)\s*$", re.I)
APPLY_NO_ACCOUNT_RE = re.compile(r"(postuler|candidater|continuer|apply)\s+(sans|without)\s+(compte|inscription|account)", re.I)
APPLY_RE = re.compile(r"^\s*(je\s+)?(postuler|candidater|postule)\b|^\s*apply\b|postuler (en un clic|maintenant|à cette offre)", re.I)
NEVER_CLICK_RE = re.compile(r"connecter|connexion|log ?in|sign ?in|cr[ée]er (un|mon) compte|inscri|sign ?up|envoyer|submit", re.I)
# « Postuler via Indeed », « Apply with LinkedIn »… : candidature par un site tiers, jamais notre formulaire
THIRD_PARTY_APPLY_RE = re.compile(
    r"\b(indeed|linkedin|google|facebook|apple|hellowork|monster|glassdoor|xing|seek|jobteaser|"
    r"welcome ?to ?the ?jungle|wttj)\b", re.I)
# Même test côté page : l'élément lui-même (innerText, value, aria-label, title, id, className, href) ou l'un de
# ses 4 ancêtres (id, className, href seulement — pas le innerText d'un <form> qui contiendrait toute la page)
THIRD_PARTY_JS = r"""el => {
  const re = /\b(indeed|linkedin|google|facebook|apple|hellowork|monster|glassdoor|xing|seek|jobteaser|welcome ?to ?the ?jungle|wttj)\b/i;
  const self = [el.innerText, el.value, el.getAttribute('aria-label'), el.title, el.id, String(el.className), el.href];
  if (self.some(s => s && re.test(s))) return true;
  for (let p = el.parentElement, n = 0; p && n < 4; n++, p = p.parentElement) {
    if (re.test(p.id || '') || re.test(String(p.className || '')) || re.test(p.href || '')) return true;
  }
  return false;
}"""


def _is_third_party(el: Locator) -> bool:
    """Vrai pour un bouton « Postuler via Indeed / LinkedIn… ». En cas d'erreur : False."""
    try:
        return bool(el.evaluate(THIRD_PARTY_JS))
    except Exception as e:  # noqa: BLE001 — élément illisible : on ne le traite pas comme tiers
        log.info("_is_third_party : %s", e)
        return False


def _form_visible(page: Page) -> bool:
    """Vrai s'il y a au moins un input[type=file] dans la page ET au moins 2 champs input visibles
    (getBoundingClientRect non nul) de type text, email, tel ou sans type."""
    try:
        return page.evaluate("""() => {
          const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
          const n = [...document.querySelectorAll('input')].filter(el => {
            const t = (el.type || '').toLowerCase();
            return (t === '' || t === 'text' || t === 'email' || t === 'tel') && visible(el);
          }).length;
          // formulaire sans champ CV : 3 champs visibles suffisent (sinon on cliquerait son bouton « Postuler »)
          return n >= 3 || (n >= 2 && !!document.querySelector('input[type=file]'));
        }""")
    except Exception as e:  # noqa: BLE001 — page illisible = formulaire non détecté
        log.info("_form_visible : %s", e)
        return False


def _click_text(page: Page, regex: re.Pattern) -> bool:
    """Clique le premier élément cliquable visible (button, a, [role=button], input[type=button]) dont le
    texte — ou value / aria-label — correspond à `regex` sans correspondre à NEVER_CLICK_RE ni être un
    bouton tiers (« Postuler via Indeed »…). Renvoie True si un clic a eu lieu. Ne lève jamais d'exception."""
    try:
        candidates = page.evaluate("""() => [...document.querySelectorAll(
            'button, a, [role=button], input[type=button]')].map((el, i) => {
            const r = el.getBoundingClientRect();
            const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
            // bouton d'envoi d'un formulaire déjà là (« Postuler » = envoyer) : jamais cliqué sans relecture
            const f = el.form || el.closest('form');
            const sends = !!f && (el.type === 'submit' || [...f.querySelectorAll('input, textarea')].some(x =>
              ['', 'text', 'email', 'tel'].includes((x.type || '').toLowerCase()) && x.getBoundingClientRect().width > 0));
            const third = (""" + THIRD_PARTY_JS + """)(el);   // « Postuler via Indeed » & co : jamais cliqué
            return {i, txt, sends, third, visible: r.width > 0 && r.height > 0
                     && getComputedStyle(el).visibility !== 'hidden'};
        })""")
        for c in candidates:
            if c["visible"] and not c["sends"] and not c["third"] and c["txt"] and regex.search(c["txt"]) \
                    and not NEVER_CLICK_RE.search(c["txt"]):
                page.locator("button, a, [role=button], input[type=button]").nth(c["i"]).click(timeout=3000)
                page.wait_for_timeout(1200)
                return True
    except Exception as e:  # noqa: BLE001 — aucun clic possible n'est pas une erreur
        log.info("_click_text : aucun clic (%s)", e)
    return False


class GenericAdapter:
    """Remplissage par heuristique (labels, name, id, placeholder). Marche sur la plupart des formulaires simples."""
    name = "generic"
    explicit: dict[str, str] = {}   # sélecteur CSS -> clé de donnée, prioritaire sur l'heuristique
    defer_questions = False         # True quand le Répondeur passe derrière (questions précises laissées pour lui)

    def open_form(self, page: Page) -> None:
        """Va jusqu'au formulaire : refuse les cookies, puis clique « Postuler sans compte » sinon
        « Postuler » (jusqu'à 3 tours, tant que le formulaire n'est pas visible). Un nouvel onglet
        ouvert par un clic n'est pas géré ici. Ne lève jamais d'exception."""
        try:
            _click_text(page, COOKIE_REFUSE_RE)   # bandeau cookies : on refuse, une seule fois
            for _ in range(3):
                if _form_visible(page):
                    return
                if not (_click_text(page, APPLY_NO_ACCOUNT_RE) or _click_text(page, APPLY_RE)):
                    return
        except Exception as e:  # noqa: BLE001 — l'ouverture du formulaire ne doit jamais planter le remplissage
            log.info("open_form : %s", e)

    def fill(self, page: Page, data: ApplicantData) -> FillReport:
        report = FillReport()
        for selector, key in self.explicit.items():
            loc = page.locator(selector)
            if loc.count():
                if key == "full_name":   # champ « nom » de l'ATS que l'entreprise a renommé « First name »
                    key = name_key(loc.first.evaluate(DESCRIBE_JS)["label"])
                self._put(loc.first, key, data, report, selector)

        for i in range(page.locator("input, textarea, select").count()):
            el = page.locator("input, textarea, select").nth(i)
            info = el.evaluate(DESCRIBE_JS)
            ident = info["id"] and f"#{info['id']}" or info["name"] and f"[name='{info['name']}']" or f"champ #{i}"
            if info["done"] or info["type"] in ("hidden", "submit", "button", "image", "reset"):
                continue
            if not info["visible"] and info["type"] != "file":
                continue   # champ caché (alerte emploi…) : on ne force pas dessus ; les input[type=file] restent traités
            desc = " ".join([info["label"], info["name"], info["id"], info["placeholder"], info["aria"]])

            if info["type"] in ("checkbox", "radio"):
                if info["required"]:
                    report.left_for_you.append(f"{info['label'] or ident} (case à cocher — à toi de décider)")
                continue
            if info["tag"] == "select":
                if info["required"] and not info["value"]:
                    report.left_for_you.append(f"{info['label'] or ident} (liste déroulante)")
                continue
            if info["type"] == "file":
                key = _match(desc, FILE_PATTERNS)
            elif info["tag"] == "textarea":
                key = _match(desc, TEXTAREA_PATTERNS)
                lab = _norm(info["label"] or desc)
                if key and self.defer_questions and SPECIFIC_QUESTION_RE.search(lab) and not GENERIC_MESSAGE_RE.search(lab):
                    continue
            else:
                key = _match(desc, TEXT_PATTERNS)

            if key and (info["type"] == "file" or not info["value"]):
                if self._put(el, key, data, report, info["label"] or ident):
                    continue
            if info["required"] and not info["value"] and info["visible"]:
                report.left_for_you.append(info["label"] or ident)
        return report

    @staticmethod
    def _put(el: Locator, key: str, data: ApplicantData, report: FillReport, label: str) -> bool:
        value = getattr(data, key, None)
        if not value:
            return False
        try:
            if key.endswith("_path"):
                el.set_input_files(str(value), timeout=5000)
                report.uploaded[label] = Path(value).name
            else:
                el.fill(str(value), timeout=3000)
                report.filled[label] = key
        except Exception as e:  # noqa: BLE001 — champ verrouillé ou invisible : laissé à l'utilisateur, sans longue attente
            log.info("_put %s (%s) impossible : %s", label, key, e)
            return False
        el.evaluate("e => e.dataset.jh = '1'")   # évite un second passage heuristique
        return True

    def submit_button(self, page: Page) -> Optional[Locator]:
        tag = f"{time.monotonic_ns()}"
        filled_cand: Optional[Locator] = None
        filled_count = 0
        other_cand: Optional[Locator] = None
        try:
            for sel in SUBMIT_SELECTORS:
                try:
                    loc = page.locator(sel)
                    count = loc.count()
                except Exception as e:  # noqa: BLE001 — sélecteur ou page illisible : on passe au suivant
                    log.info("submit_button (%s) : %s", sel, e)
                    continue
                for i in range(count):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible() or _is_third_party(el):   # jamais « Postuler via Indeed » comme envoi
                            continue
                        info = el.evaluate(
                            """(el, tag) => {
                              if (el.dataset.jhCand === tag) return null;
                              el.dataset.jhCand = tag;
                              const f = el.form || el.closest('form');
                              return {
                                filled: f ? f.querySelectorAll('[data-jh="1"]').length : 0,
                                action: (f && f.getAttribute('action')) || '',
                                form_id: (f && f.id) || '',
                              };
                            }""",
                            tag,
                        )
                    except Exception as e:  # noqa: BLE001 — candidat illisible : ignoré
                        log.info("submit_button candidat (%s #%d) : %s", sel, i, e)
                        continue
                    if not info:
                        continue
                    if info["filled"]:
                        # Règle 1 (sans OTHER_FORM_RE) : si plusieurs formulaires ont reçu un champ, le plus rempli gagne
                        if info["filled"] > filled_count:
                            filled_cand = el
                            filled_count = info["filled"]
                        continue
                    if OTHER_FORM_RE.search(info["action"]) or OTHER_FORM_RE.search(info["form_id"]):
                        continue
                    if other_cand is None:
                        other_cand = el
        except Exception as e:  # noqa: BLE001 — submit_button ne lève jamais d'exception
            log.info("submit_button : %s", e)
        finally:
            try:
                page.evaluate("() => document.querySelectorAll('[data-jh-cand]').forEach(e => delete e.dataset.jhCand)")
            except Exception:  # noqa: BLE001 — nettoyage optionnel
                pass
        return filled_cand if filled_cand is not None else other_cand

    def problems(self, page: Page, btn: Optional[Locator]) -> list[str]:
        """Champs obligatoires encore vides (liste vide = prêt à partir)."""
        return btn.evaluate(FORM_PROBLEMS_JS) if btn else ["bouton d'envoi introuvable"]


class LeverAdapter(GenericAdapter):
    name = "lever"
    explicit = {
        "input[name='name']": "full_name", "input[name='email']": "email", "input[name='phone']": "phone",
        "input[name='org']": "current_company", "input[name='urls[LinkedIn]']": "linkedin",
        "input[name='urls[Portfolio]']": "portfolio", "input[type=file][name='resume']": "cv_path",
        "textarea[name='comments']": "message",
    }

    def open_form(self, page: Page) -> None:
        if not page.url.rstrip("/").endswith("/apply"):
            page.goto(page.url.rstrip("/") + "/apply")


class GreenhouseAdapter(GenericAdapter):
    name = "greenhouse"
    explicit = {
        "#first_name": "first_name", "#last_name": "last_name", "#email": "email", "#phone": "phone",
        "input[type=file]#resume": "cv_path", "input[type=file]#cover_letter": "letter_path",
    }

    def open_form(self, page: Page) -> None:
        btn = page.locator("button:has-text('Apply'), a:has-text('Apply'), button:has-text('Postuler')")
        if btn.count() and not page.locator("#first_name").count():
            for i in range(btn.count()):
                el = btn.nth(i)
                if el.is_visible() and not _is_third_party(el):   # jamais « Apply with LinkedIn » & co
                    el.click()
                    page.wait_for_timeout(800)
                    break


ASHBY_PROBLEMS_JS = """() => [...document.querySelectorAll(
    '.ashby-application-form-field-entry, fieldset[class*="ashby-application-form-input"]')].filter(e => {
  const t = e.querySelector('.ashby-application-form-question-title');
  if (!t || !/_required_/.test(t.className)) return false;
  const fields = [...e.querySelectorAll('input, textarea, select')]
    .filter(f => !['hidden', 'radio', 'checkbox', 'file', 'submit', 'button'].includes((f.type || '').toLowerCase()));
  if (fields.length) return !fields.some(f => (f.value || '').trim());
  const btns = e.querySelectorAll('button[aria-pressed]');
  if (btns.length) return ![...btns].some(b => b.getAttribute('aria-pressed') === 'true');
  const files = [...e.querySelectorAll('input[type=file]')];
  if (files.length) return !files.some(f => f.files && f.files.length) && !e.querySelector('[class*="filename"], [class*="fileName"], [class*="uploaded"]');
  const opts = [...e.querySelectorAll('input[type=radio], input[type=checkbox]')];
  return opts.length > 0 && !opts.some(o => o.checked);
}).map(e => (e.querySelector('.ashby-application-form-question-title').innerText || '').trim().slice(0, 80))"""


class AshbyAdapter(GenericAdapter):
    """jobs.ashbyhq.com (Alan, Qonto, Pennylane, Doctolib, Lemlist…).

    Particularités : pas de balise <form> (la validation du navigateur ne voit rien), boutons Oui/Non
    à la place de cases, tous les boutons sont de type submit (« Upload file » serait pris pour l'envoi),
    et un encart « Autofill from resume » qui réécrit les champs si on y dépose le CV."""
    name = "ashby"
    explicit = {"#_systemfield_name": "full_name", "#_systemfield_email": "email", "#_systemfield_resume": "cv_path"}

    def open_form(self, page: Page) -> None:
        base = page.url.split("?")[0].split("#")[0].rstrip("/")
        if "ashbyhq.com" in base and not base.endswith("/application"):
            page.goto(base + "/application", wait_until="domcontentloaded")
        try:
            page.wait_for_selector(".ashby-application-form-field-entry", timeout=15000)
        except Exception:  # noqa: BLE001 — offre fermée ou page différente : le rapport le dira
            log.warning("Formulaire Ashby introuvable sur %s", page.url)
        page.evaluate("() => document.querySelectorAll('.ashby-application-form-autofill-pane input')"
                      ".forEach(e => e.dataset.jh = '1')")

    def fill(self, page: Page, data: ApplicantData) -> FillReport:
        report = super().fill(page, data)
        for label in page.evaluate(ASHBY_PROBLEMS_JS):
            if not any(e.startswith(label) for e in report.left_for_you):
                report.left_for_you.append(label)
        return report

    def submit_button(self, page: Page) -> Optional[Locator]:
        loc = page.locator("button.ashby-application-form-submit-button")
        return loc.first if loc.count() else None

    def problems(self, page: Page, btn: Optional[Locator]) -> list[str]:
        return page.evaluate(ASHBY_PROBLEMS_JS) if btn else ["bouton d'envoi introuvable"]


class TeamtailorAdapter(GenericAdapter):
    """*.teamtailor.com : formulaire de candidature caché derrière « Postuler », précédé d'un
    formulaire de connexion (/auto_join) qu'il ne faut pas prendre pour l'envoi."""
    name = "teamtailor"
    explicit = {
        "#candidate_first_name": "first_name",
        "#candidate_last_name": "last_name",
        "#candidate_email": "email",
        "#candidate_phone": "phone",
        "input[type=file]#candidate_resume_remote_url": "cv_path",
    }

    def submit_button(self, page: Page) -> Optional[Locator]:
        try:
            loc = page.locator("#job-application-form input[type=submit], #job-application-form button[type=submit]")
            for i in range(loc.count()):
                el = loc.nth(i)
                try:
                    if el.is_visible() and not _is_third_party(el):
                        return el
                except Exception as e:  # noqa: BLE001 — candidat illisible : ignoré
                    log.info("TeamtailorAdapter.submit_button candidat #%d : %s", i, e)
        except Exception as e:  # noqa: BLE001 — formulaire absent ou illisible : repli sur GenericAdapter
            log.info("TeamtailorAdapter.submit_button : %s", e)
        return super().submit_button(page)


class WorkableAdapter(GenericAdapter):
    """apply.workable.com : formulaire React sur …/j/<CODE>/apply/, avec fenêtre de cookies à refuser
    et bouton « Import resume from » distinct de l'envoi."""
    name = "workable"
    explicit = {
        "input[type=file][data-ui=resume]": "cv_path",
        "input[name=firstname]": "first_name",
        "input[name=lastname]": "last_name",
        "input[name=email]": "email",
        "input[name=phone]": "phone",
        "input[name=city]": "city",
        "textarea[name=cover_letter]": "message",
    }

    def open_form(self, page: Page) -> None:
        try:
            base = (page.url or "").split("#")[0].split("?")[0].rstrip("/")
            if "workable.com" in base.lower() and not base.lower().endswith("/apply"):
                page.goto(base + "/apply/", wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001 — l'ouverture du formulaire ne doit jamais planter le remplissage
            log.info("WorkableAdapter.open_form (goto) : %s", e)

        def _decline_cookies() -> bool:
            try:
                loc = page.locator("button[data-ui=cookie-consent-decline]")
                for i in range(loc.count()):
                    el = loc.nth(i)
                    if el.is_visible():
                        el.click(timeout=3000)
                        return True
            except Exception as e:  # noqa: BLE001 — bandeau absent ou déjà fermé
                log.info("WorkableAdapter.open_form (cookies) : %s", e)
            return False

        declined = _decline_cookies()
        try:
            page.wait_for_selector("input[name=firstname]", timeout=15000)
        except Exception:  # noqa: BLE001 — offre fermée ou page différente : le rapport le dira
            try:
                url = page.url
            except Exception:  # noqa: BLE001
                url = ""
            log.warning("Formulaire Workable introuvable sur %s", url)
        if not declined:
            _decline_cookies()

    def submit_button(self, page: Page) -> Optional[Locator]:
        try:
            loc = page.locator("button[data-ui=apply-button]")
            for i in range(loc.count()):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception as e:  # noqa: BLE001 — candidat illisible : ignoré
                    log.info("WorkableAdapter.submit_button candidat #%d : %s", i, e)
        except Exception as e:  # noqa: BLE001 — bouton absent ou illisible : repli sur GenericAdapter
            log.info("WorkableAdapter.submit_button : %s", e)
        return super().submit_button(page)


JOOBLE_SKIP_RE = re.compile(r"passer pour (l['’]instant|le moment)|continuer sans abonnement", re.I)


def skip_jooble_popup(page: Page, timeout_ms: int = 4000) -> bool:
    """Ferme la pop-up d'abonnement Jooble (« Nos abonnés sont embauchés X fois plus vite ») en cliquant
    son lien « Passer pour l'instant » & co. Renvoie True si une pop-up a été fermée, False sinon.
    Ne lève jamais d'exception."""
    try:
        waited = 0
        while waited <= timeout_ms:
            try:
                # liens et boutons d'abord, puis n'importe quel élément (lien codé en <span> cliquable)
                for loc in (page.locator("a, button, [role=button]").filter(has_text=JOOBLE_SKIP_RE),
                            page.get_by_text(JOOBLE_SKIP_RE)):
                    for i in range(loc.count()):
                        el = loc.nth(i)
                        if el.is_visible():
                            el.click()
                            page.wait_for_timeout(500)
                            return True
            except Exception as e:  # noqa: BLE001 — la pop-up n'est qu'un confort, jamais bloquant
                log.info("skip_jooble_popup : recherche interrompue (%s)", e)
            if waited >= timeout_ms:
                break
            page.wait_for_timeout(250)
            waited += 250
    except Exception as e:  # noqa: BLE001
        log.info("skip_jooble_popup : %s", e)
    return False


class JoobleAdapter(GenericAdapter):
    """fr.jooble.org : la fiche d'offre affiche une pop-up d'abonnement et le bouton « Postuler » mène
    au site de l'employeur (lien /away/<id> qui ouvrirait un nouvel onglet : on navigue plutôt dans
    le même onglet, que fill_and_wait suit via page.url)."""
    name = "jooble"

    def open_form(self, page: Page) -> None:
        skip_jooble_popup(page)
        link = page.locator('a[data-test-name="_awayButtonTop"]')
        if not link.count():
            link = page.locator('a[href*="/away/"]')
        if link.count():
            href = link.first.evaluate("el => el.href")   # href absolu
            if href:
                page.goto(href, wait_until="domcontentloaded")
        skip_jooble_popup(page, timeout_ms=2000)   # la pop-up peut réapparaître
        page.wait_for_load_state("domcontentloaded")


def pick_adapter(url: str, ats_type: Optional[str] = None) -> GenericAdapter:
    u = url.lower()
    if ats_type == "lever" or "lever.co" in u:
        return LeverAdapter()
    if ats_type == "greenhouse" or "greenhouse.io" in u:
        return GreenhouseAdapter()
    if ats_type == "ashby" or "ashbyhq.com" in u:
        return AshbyAdapter()
    if ats_type == "teamtailor" or "teamtailor.com" in u:
        return TeamtailorAdapter()
    if "jooble." in u:
        return JoobleAdapter()
    if ats_type == "workable" or "workable.com" in u:
        return WorkableAdapter()
    # Workday / WTTJ : comptes candidats et étapes multiples -> heuristique + finition manuelle
    return GenericAdapter()


# ───────────────────────── Pause humaine ─────────────────────────

BANNER_JS = """([msg]) => {
  const old = document.getElementById('__jobhunter_banner');
  if (old) { old.textContent = msg; document.body.style.paddingTop = (old.offsetHeight + 8) + 'px'; return; }
  const b = document.createElement('div');
  b.id = '__jobhunter_banner';
  b.textContent = msg;
  Object.assign(b.style, {position:'fixed', top:'0', left:'0', right:'0', zIndex: 2147483647,
    background:'#b42318', color:'#fff', font:'600 14px/1.4 system-ui, sans-serif', padding:'10px 16px',
    textAlign:'center', boxShadow:'0 2px 8px rgba(0,0,0,.3)'});
  document.body.appendChild(b);
  document.body.style.paddingTop = (b.offsetHeight + 8) + 'px';
}"""

WAIT_MSG = ("JobHunter remplit les questions de l'entreprise… Patiente sans rien toucher "
            "(jusqu'à 2 minutes si le modèle est lent). Ce bandeau changera quand ce sera fini.")

WATCH_SUBMIT_JS = """() => {
  if (window.__jhWatching) return; window.__jhWatching = true;
  const values = () => { try { return window.__jhRead ? window.__jhRead() : null; } catch (e) { return null; } };
  document.addEventListener('submit', () => window.__jhSubmitted('submit', values()), true);
  document.addEventListener('click', e => {
    const t = e.target.closest('button, input[type=submit]');
    if (!t || t.dataset.jobhunterSubmit !== '1') return;
    const f = t.form || t.closest('form');
    if (!f || f.checkValidity()) window.__jhSubmitted('click', values());   // un clic bloqué par la validation ne compte pas
  }, true);
}"""

CAPTCHA_JS = """() => !!document.querySelector(
  'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], iframe[src*="captcha"],'
  + ' .g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')"""

# reCAPTCHA v2, hCaptcha et Turnstile écrivent leur jeton dans ces champs quand la case est validée
CAPTCHA_SOLVED_JS = """() => {
  const v = s => [...document.querySelectorAll(s)].some(el => (el.value || '').trim().length > 20);
  return v('textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"],'
         + ' input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
}"""


def _hors_captcha(problems: list[str]) -> list[str]:
    """Écarte les problèmes qui ne sont que le champ caché du CAPTCHA (textarea `required` du jeton)."""
    return [p for p in problems if "captcha" not in p.lower()]

# Cases de consentement RGPD / conditions : cochées seulement en mode auto ET si cocher_consentements = true
CONSENTS_JS = """btn => {
  const scope = (btn && (btn.form || btn.closest('form'))) || document;
  const re = /accept|consent|rgpd|gdpr|donn[ée]es|privacy|confidentialit|conditions|terms|agree|j'ai lu|politique/i;
  const done = [];
  for (const el of scope.querySelectorAll('input[type=checkbox]')) {
    if (el.checked || !(el.required || el.getAttribute('aria-required') === 'true')) continue;
    const l = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label')
              || el.parentElement;
    const txt = ((l && l.innerText) || el.name || '').trim();
    if (re.test(txt)) { el.click(); done.push(txt.slice(0, 80)); }
  }
  return done;
}"""

CONFIRM_RE = re.compile(r"merci|thank you|thanks for applying|candidature (a bien été |a été )?(envoy|reçu|transmis)|"
                        r"application (has been |was )?(successfully )?(received|submitted|sent)|"
                        r"submitted successfully|we.ve received", re.I)

FORM_PROBLEMS_JS = """btn => {
  const f = btn.form || btn.closest('form');
  if (!f) return [];
  return [...f.querySelectorAll('input, select, textarea')].filter(el => !el.checkValidity()).map(el => {
    const l = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    return ((l && l.innerText) || el.name || el.id || el.type).trim().slice(0, 80);
  });
}"""


def contrat_refuse_sur_page(page: Page, criteres: dict) -> Optional[str]:
    """Lit la page de l'offre déjà ouverte et y détecte un contrat refusé (« Type de recrutement : Stage »).
    Renvoie « Stage : extrait… » si le type détecté est refusé par criteres.yaml, sinon None.
    Ne lève jamais d'exception (page encore en chargement, JavaScript…)."""
    try:
        page.wait_for_load_state("networkidle", timeout=8000)   # les pages Workday se remplissent en JS
    except Exception as e:  # noqa: BLE001
        log.info("contrat_refuse_sur_page : networkidle non atteint (%s)", e)
    try:
        texte = page.inner_text("body", timeout=5000)
    except Exception as e:  # noqa: BLE001 — texte vide si la page reste illisible
        log.info("contrat_refuse_sur_page : texte illisible (%s)", e)
        texte = ""
    d = type_contrat.detecter(texte)
    if d and type_contrat.exclu(d[0], criteres):
        return f"{d[0]} : {d[1]}"
    return None


def fill_and_wait(
    url: str,
    data: ApplicantData,
    *,
    ats_type: Optional[str] = None,
    mode: str = "dashboard",                     # dashboard | terminal | manual | auto
    poll_decision: Optional[Callable[[], Optional[str]]] = None,
    on_ready: Optional[Callable[[FillReport, Path], None]] = None,
    on_blocked: Optional[Callable[[list[str]], None]] = None,
    timeout_s: int = 30 * 60,
    headless: bool = False,
    screenshot_dir: Optional[Path] = None,
    user_data_dir: Optional[Path] = None,
    check_consents: bool = False,
    answerer=None,                               # app.agents.answerer.Answerer : questions personnalisées
    on_step: Optional[Callable[[str], None]] = None,   # étape en cours, affichée en direct sur la fiche
    criteres: Optional[dict] = None,            # criteres.yaml : contrat refusé lu sur la page de l'offre
) -> tuple[str, FillReport, Optional[Path]]:
    """Retourne (issue, rapport, capture) ; issue ∈ {"submitted", "cancelled", "timeout", "blocked",
    "contrat_refuse"}.

    mode="auto" (pilote automatique) : aucune attente humaine. Envoi seulement si le formulaire est
    complet et sans CAPTCHA ; sinon issue "blocked" avec les raisons dans report.blocked.

    Si `criteres` est fourni, la page de l'offre est lue avant tout remplissage : un contrat qui y est
    détecté et refusé (stage, alternance…) arrête tout — issue "contrat_refuse", rien n'est rempli."""
    screenshot_dir = screenshot_dir or get_settings().output_dir
    user_data_dir = user_data_dir or get_settings().data_dir / "browser_profile"
    adapter = pick_adapter(url, ats_type)
    adapter.defer_questions = answerer is not None
    submitted: dict = {}
    step = on_step or (lambda _texte: None)

    def on_submit(how: str, values=None) -> None:
        submitted.setdefault("how", how)
        if values:
            submitted.setdefault("values", values)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(user_data_dir), headless=headless, slow_mo=40, locale="fr-FR",
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.expose_function("__jhSubmitted", on_submit)

        def _contrat_refuse() -> Optional[tuple[str, FillReport, None]]:
            """Vérifie la page de l'offre AVANT tout remplissage : un contrat qui y est détecté et refusé
            (stage, alternance…) arrête tout — rien n'est rempli, aucune capture."""
            if criteres is None:
                return None
            refuse = contrat_refuse_sur_page(page, criteres)
            if not refuse:
                return None
            report = FillReport(contrat_detecte=refuse,
                                blocked=[f"contrat refusé d'après la page de l'offre ({refuse})"])
            return "contrat_refuse", report, None

        step("Ouverture de la page de candidature")
        page.goto(url, wait_until="domcontentloaded")
        early = _contrat_refuse()   # la description est sur la page de l'offre, pas forcément sur celle du formulaire
        if early:
            ctx.close()
            return early
        adapter.open_form(page)
        page.wait_for_load_state("domcontentloaded")
        if adapter.name == "jooble":
            # Jooble n'héberge que la fiche : le formulaire est chez l'employeur (atteint via « Postuler »)
            adapter = pick_adapter(page.url)
            adapter.defer_questions = answerer is not None
            if adapter.name != "jooble":
                early = _contrat_refuse()   # arrivé chez l'employeur : même vérification sur sa page
                if early:
                    ctx.close()
                    return early
                adapter.open_form(page)
                page.wait_for_load_state("domcontentloaded")

        step("Remplissage du formulaire (identité, CV, lettre)")
        try:
            report = adapter.fill(page, data)
        except Exception as e:  # noqa: BLE001 — sans bandeau, l'utilisateur resterait sans savoir quoi faire
            log.warning("Remplissage du formulaire échoué : %s", e)
            report = FillReport()
            report.left_for_you.append("formulaire non reconnu : remplis-le toi-même")
        # Pilote auto + CAPTCHA : on prépare quand même les réponses, réutilisées par la file CAPTCHA
        if answerer is not None:
            if mode != "auto":   # le modèle peut mettre 1 à 2 minutes : sans ce bandeau, la page semble bloquée
                page.evaluate(BANNER_JS, [WAIT_MSG])
            step("Réponses aux questions du formulaire (IA, 1 à 2 min)")
            answerer.run(page, report)
        btn = adapter.submit_button(page)
        report.submit_found = btn is not None
        if btn:
            btn.evaluate("el => { el.dataset.jobhunterSubmit = '1'; el.style.outline = '4px solid #b42318'; "
                         "el.style.outlineOffset = '3px'; el.scrollIntoView({block: 'center'}); }")
        # Mode « captcha seulement » : tout est rempli, seul le CAPTCHA bloque -> envoi auto dès qu'il est résolu
        captcha_only = (mode == "dashboard" and btn is not None and page.evaluate(CAPTCHA_JS)
                        and not report.left_for_you and not report.to_review
                        and not _hors_captcha(adapter.problems(page, btn)))
        report.captcha_only = captcha_only
        todo = f" | À compléter : {', '.join(report.left_for_you[:4])}" if report.left_for_you else ""
        todo += f" | À relire : {', '.join(report.to_review[:3])}" if report.to_review else ""
        if mode != "auto":
            if captcha_only:
                page.evaluate(BANNER_JS, ["JobHunter : tout est rempli. Résous juste le CAPTCHA, "
                                          "l'envoi part tout seul dès qu'il est validé."])
            else:
                page.evaluate(BANNER_JS, [f"JobHunter : relis tout. Rien n'est envoyé sans toi.{todo}"])
        page.evaluate(WATCH_SUBMIT_JS)
        already_there = frozenset(confirm_phrases(page))   # « merci… » déjà écrit dans le formulaire : pas une confirmation

        before = screenshot_dir / f"prefill_{datetime.now():%Y%m%d_%H%M%S}.png"
        page.screenshot(path=str(before), full_page=True)
        if on_ready:
            on_ready(report, before)

        if mode == "auto":
            step("Vérifications puis clic sur « Envoyer »")
            outcome = _auto_decision(page, btn, report, check_consents, adapter, submitted)
        else:
            outcome = _wait_for_decision(page, btn, submitted, mode, poll_decision, timeout_s, on_blocked, adapter,
                                         captcha_only=captcha_only)
        shot: Optional[Path] = None
        if outcome == "submitted" and answerer is not None:
            try:
                report.remembered = answerer.remember(submitted.get("values") or {}, human=mode != "auto")
            except Exception:  # noqa: BLE001 — la mémoire ne doit jamais faire échouer un envoi
                log.exception("Mémorisation des réponses impossible")
        if outcome == "submitted":
            step("Attente de la page de confirmation du site")
            report.confirmed = wait_confirmation(page, already_there)
            shot = screenshot_dir / f"submitted_{datetime.now():%Y%m%d_%H%M%S}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:  # page fermée par l'ATS après envoi
                shot = None
        ctx.close()
    return outcome, report, shot


def confirm_phrases(page) -> set[str]:
    """Phrases de confirmation présentes dans la page, hors bandeau JobHunter (« Merci de joindre ton CV »
    dans le formulaire lui-même ne doit pas passer pour un accusé de réception)."""
    text = page.evaluate("() => { const b = document.getElementById('__jobhunter_banner');"
                         " return document.body.innerText.replace(b ? b.innerText : '', ''); }")
    return {m.group(0).lower() for m in CONFIRM_RE.finditer(text or "")}


def wait_confirmation(page, before: frozenset = frozenset(), timeout_ms: int = 20000,
                      step_ms: int = 1000) -> Optional[bool]:
    """Après le clic sur « Envoyer » : attend la page « Merci, candidature reçue » (l'envoi d'un ATS comme Ashby
    prend plusieurs secondes, bouton qui tourne). Seules comptent les phrases absentes du formulaire (`before`).
    True : confirmée ; False : rien vu dans le délai ; None : page fermée (on ne sait pas)."""
    waited = 0
    while True:
        try:
            if confirm_phrases(page) - before:
                return True
            if waited >= timeout_ms:
                return False
            page.wait_for_timeout(step_ms)
        except Exception as e:  # noqa: BLE001 — onglet fermé ou page partie ailleurs
            log.info("Page de confirmation illisible : %s", e)
            return None
        waited += step_ms


def submitted_log(confirmed: Optional[bool]) -> str:
    """Ligne affichée sur la fiche sous « Candidature envoyée »."""
    if confirmed:
        return "Envoyée par toi depuis le formulaire pré-rempli : page de confirmation du site vue."
    return ("Tu as cliqué « Envoyer » dans le formulaire pré-rempli, mais le site n'a pas affiché de page de "
            "confirmation (envoi lent ou refusé par sa protection anti-robot). Vérifie l'email d'accusé de réception ; "
            "sans email, postule sur le site toi-même.")


def _auto_decision(page, btn, report: FillReport, check_consents: bool, adapter: Optional[GenericAdapter] = None,
                   submitted: Optional[dict] = None) -> str:
    adapter = adapter or GenericAdapter()
    if page.evaluate(CAPTCHA_JS):
        report.captcha_bloque = True
        report.blocked.append("CAPTCHA présent (pas de contournement : à envoyer toi-même)")
        return "blocked"
    if btn is None:
        report.blocked.append("bouton d'envoi introuvable")
        return "blocked"
    if check_consents:
        report.consents_checked = btn.evaluate(CONSENTS_JS)
    problems = adapter.problems(page, btn)
    if problems:
        report.blocked += [f"champ requis non rempli : {p}" for p in problems]
        return "blocked"
    if submitted is not None:
        submitted.setdefault("values", _read_values(page))
    btn.click()
    return "submitted"


def _read_values(page) -> dict:
    try:
        return page.evaluate("() => window.__jhRead ? window.__jhRead() : {}") or {}
    except Exception:  # noqa: BLE001
        return {}


def _wait_for_decision(page, btn, submitted, mode, poll_decision, timeout_s, on_blocked=None,
                       adapter: Optional[GenericAdapter] = None, captcha_only: bool = False) -> str:
    adapter = adapter or GenericAdapter()
    if mode == "terminal":
        while True:
            answer = input("\n>>> Formulaire prêt. Vérifie dans le navigateur. Envoyer maintenant ? [o/N] ").strip().lower()
            if answer not in ("o", "oui", "y", "yes") or not btn:
                return "submitted" if submitted else "cancelled"
            problems = adapter.problems(page, btn)
            if not problems:
                submitted.setdefault("values", _read_values(page))
                btn.click()
                return "submitted"
            print(f"Pas envoyé : complète d'abord {problems}")

    deadline = time.monotonic() + timeout_s
    print(">>> En attente : clique « Envoyer » dans la page, ou décide depuis le dashboard.")
    blocked_notified = False
    while time.monotonic() < deadline:
        if page.is_closed():
            return "cancelled"
        if submitted:
            return "submitted"
        if captcha_only and mode == "dashboard" and page.evaluate(CAPTCHA_SOLVED_JS):
            problems = _hors_captcha(adapter.problems(page, btn))
            if not problems:
                page.evaluate(BANNER_JS, ["CAPTCHA validé : envoi en cours…"])
                submitted.setdefault("values", _read_values(page))
                btn.click()
                return "submitted"
            if not blocked_notified:   # on ne le signale qu'une fois, on continue d'attendre
                blocked_notified = True
                if on_blocked:
                    on_blocked(problems)
            page.evaluate(BANNER_JS, [f"CAPTCHA validé, mais complète d'abord : {', '.join(problems)}"])
        decision = poll_decision() if (poll_decision and mode == "dashboard") else None
        if decision == "confirm":
            problems = adapter.problems(page, btn)
            if problems:
                # On ne clique pas sur un formulaire incomplet : on te le dit et on attend une nouvelle confirmation
                if on_blocked:
                    on_blocked(problems)
                print(f"Envoi bloqué, champs à compléter : {problems}")
            else:
                submitted.setdefault("values", _read_values(page))
                btn.click()
                return "submitted"
        elif decision == "cancel":
            return "cancelled"
        try:
            page.wait_for_timeout(1500)   # garde la boucle d'événements Playwright vivante
        except Exception:
            return "cancelled"
    return "timeout"


# ───────────────────────── Candidature par email ─────────────────────────

def build_eml(to: str, subject: str, body: str, sender: str, attachments: list[Path], out: Path) -> Path:
    """Brouillon .eml avec pièces jointes : double-clic -> s'ouvre dans Outlook / Mail, tu relis et envoies."""
    msg = EmailMessage()
    msg["To"], msg["From"], msg["Subject"] = to, sender, subject
    msg["X-Unsent"] = "1"  # Outlook l'ouvre en mode brouillon modifiable
    msg.set_content(body)
    for a in attachments:
        msg.add_attachment(a.read_bytes(), maintype="application", subtype="pdf", filename=a.name)
    out.write_bytes(bytes(msg))
    return out


# ───────────────────────── Intégration base de données ─────────────────────────

def make_answerer(offer, profile, mode: str):
    """Répondeur pour les questions personnalisées, ou None s'il est désactivé dans criteres.yaml."""
    from app.agents import answerer as ans

    cfg = ans.config()
    if not cfg.get("actif"):
        return None
    rep = (offer.application.fill_report or {}) if offer.application is not None else {}
    precomputed = (rep.get("questions") or []) if rep.get("captcha_bloque") else None
    return ans.Answerer(ans.context_for_offer(offer, profile), mode=mode, cfg=cfg, precomputed=precomputed)


JOOBLE_MANUEL = ("À envoyer toi-même : Jooble bloque le remplissage automatique (vérification anti-robot). "
                 "Ouvre l'offre dans ton navigateur habituel, clique « Postuler » puis « Passer pour l'instant » si une fenêtre "
                 "d'abonnement s'affiche, et joins le CV et la lettre.")
JOOBLE_EXPIREE = ("L'offre semble expirée sur son site d'origine : vérifie le lien avant d'envoyer. "
                  "Si elle n'est plus en ligne, clique « Plus disponible ».")


def run_for_offer(offer_id: int, mode: str = "dashboard", headless: bool = False,
                  timeout_s: int = 30 * 60) -> str:
    from app.db import session_scope
    from app.models import Application, Offer, OfferStatus
    from app.notify import notify, offer_link
    from app.profile import get_profile

    s = get_settings()
    prof = get_profile()
    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if offer is None or offer.status != OfferStatus.APPROVED or offer.application is None:
            raise SystemExit(f"Offre {offer_id} introuvable ou pas au statut APPROVED")
        app = offer.application
        was_captcha = bool((app.fill_report or {}).get("captcha_bloque"))
        app.submit_decision = app.submit_decision_at = None
        url, ats, email_to = offer.apply_url or offer.url, offer.ats_type, offer.contact_email
        title, company = offer.title, offer.company
        cv = s.data_dir / app.cv_pdf_path if app.cv_pdf_path else None
        letter = s.data_dir / app.letter_pdf_path if app.letter_pdf_path else None
        message, subject = app.short_message or "", app.email_subject or f"Candidature : {offer.title}"
        lang, spontaneous = app.langue, (app.letter_json or {}).get("kind") == "spontane"
        from app.agents.contacts import transparency_ps
        ps = (app.letter_json or {}).get("ps") or transparency_ps(offer, lang)

    from app.profile import current_employer

    ident = prof.identite
    current = current_employer(prof)
    data = ApplicantData(
        first_name=ident.prenom, last_name=ident.nom, email=ident.email, phone=ident.telephone,
        city=ident.ville, linkedin=ident.linkedin, portfolio=ident.portfolio, current_company=current,
        cv_path=cv, letter_path=letter, message=message,
    )

    if ats == "email" or (email_to and not url):
        from app.mailer import candidature_body
        body = candidature_body(message, data.full_name, data.phone, lang=lang, complete=spontaneous, ps=ps)
        dossier = cv.parent if cv else s.output_dir
        dossier.mkdir(parents=True, exist_ok=True)
        eml = build_eml(email_to, subject, body, data.email, [p for p in (cv, letter) if p], dossier / "candidature.eml")
        notify(f"✉️ Brouillon email prêt : {title} — {company}\n{eml}\nOuvre-le, relis, envoie, puis marque « envoyée » : {offer_link(offer_id)}")
        print(f"Brouillon créé : {eml}  (double-clic pour l'ouvrir dans ton client mail)")
        return "email_draft"

    if "jooble." in (url or "").lower():
        # Offre sans lien employeur : la page Jooble bloque le navigateur automatisé (anti-robot).
        # On cherche d'abord le formulaire publié sur la page carrières de l'employeur, puis l'offre
        # d'origine (lien « Postuler » suivi avec Firecrawl) ; sinon, envoi manuel.
        from app.agents import autopilot
        found = None
        try:
            with session_scope() as db:
                offer = db.get(Offer, offer_id)
                found = autopilot.find_direct_form(offer)
                if found and found.get("apply_url"):
                    offer.apply_url = found["apply_url"]
                    offer.ats_type = found.get("ats_type")
                    log.info("Offre %s : formulaire de l'employeur trouvé (%s) au lieu de Jooble",
                             offer_id, found["apply_url"])
        except Exception as e:  # noqa: BLE001 — recherche en panne = rien trouvé
            log.info("Offre %s : recherche du formulaire de l'employeur échouée : %s", offer_id, e)
            found = None
        if found and found.get("apply_url"):
            url, ats = found["apply_url"], found.get("ats_type")
        else:
            from app.agents import origine
            t = None
            try:
                with session_scope() as db:
                    offer = db.get(Offer, offer_id)
                    t = origine.trouver(offer)
                    if t and not t["expiree"]:
                        origine.appliquer(offer, t)
                        log.info("Offre %s : offre d'origine trouvée (%s, %s) au lieu de Jooble",
                                 offer_id, t["url"], t["methode"])
            except Exception as e:  # noqa: BLE001 — recherche en panne = rien trouvé
                log.info("Offre %s : recherche de l'offre d'origine échouée : %s", offer_id, e)
                t = None
            if t and not t["expiree"]:
                url, ats = t["url"], None
            elif t and t["expiree"]:
                with session_scope() as db:
                    offer = db.get(Offer, offer_id)
                    offer.application.send_log = JOOBLE_EXPIREE
                    offer.application.filled_at = None
                notify(f"🖐️ À envoyer toi-même : {title} — {company}\nOffre d'origine (peut-être expirée) : "
                       f"{t['url']}\nCV et lettre : {offer_link(offer_id)}")
                print(f"À envoyer toi-même : {title} — {company} — Offre d'origine : {t['url']} — "
                      f"CV et lettre : {offer_link(offer_id)}")
                return "origine_expiree"
            else:
                with session_scope() as db:
                    offer = db.get(Offer, offer_id)
                    offer.application.send_log = JOOBLE_MANUEL
                    offer.application.filled_at = None
                notify(f"🖐️ À envoyer toi-même : {title} — {company}\nJooble bloque le remplissage automatique : ouvre "
                       f"l'offre dans ton navigateur.\nPostuler : {url}\nCV et lettre : {offer_link(offer_id)}")
                print(f"À envoyer toi-même : {title} — {company} — Postuler : {url} — CV et lettre : {offer_link(offer_id)}")
                return "jooble_manuel"

    def poll() -> Optional[str]:
        with session_scope() as db:
            return db.get(Application, app_id).submit_decision

    def on_ready(report: FillReport, shot: Path) -> None:
        report.captcha_bloque = report.captcha_bloque or was_captcha
        with session_scope() as db:
            a = db.get(Application, app_id)
            a.filled_at = datetime.now(timezone.utc)
            a.fill_report = report.as_dict()
        if report.captcha_only:
            notify(f"🧩 CAPTCHA à résoudre : {title} — {company}\nTout est rempli : coche le CAPTCHA dans la fenêtre "
                   f"Chromium, l'envoi part tout seul.\n{offer_link(offer_id)}")
            return
        todo = f"\nÀ compléter toi-même : {', '.join(report.left_for_you)}" if report.left_for_you else ""
        if report.answered:
            todo += f"\nQuestions remplies pour toi : {len(report.answered)}"
        if report.to_review:
            todo += f"\nÀ relire avant d'envoyer : {', '.join(report.to_review)}"
        notify(f"🟠 Formulaire pré-rempli : {title} — {company}{todo}\nConfirmer ou annuler : {offer_link(offer_id)}")

    def on_blocked(problems: list[str]) -> None:
        with session_scope() as db:
            db.get(Application, app_id).submit_decision = None   # le bouton du dashboard réapparaît
        notify(f"⛔ Envoi bloqué ({title}) : complète d'abord {', '.join(problems)} dans le navigateur, puis reconfirme.\n"
               f"{offer_link(offer_id)}")

    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        app_id = offer.application.id
        answerer = make_answerer(offer, prof, mode)

    outcome, report, shot = fill_and_wait(
        url, data, ats_type=ats, mode=mode, poll_decision=poll, on_ready=on_ready, on_blocked=on_blocked,
        timeout_s=timeout_s, screenshot_dir=cv.parent if cv else None, headless=headless, answerer=answerer,
        criteres=load_criteres(),
    )

    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if outcome == "contrat_refuse":
            offer.application.filled_at = None
            offer.application.send_log = "Non envoyée : " + report.blocked[0]
            offer.set_status(OfferStatus.REJECTED,
                             f"Contrat refusé d'après la page de candidature ({report.contrat_detecte})", force=True)
            notify(f"⛔ Candidature arrêtée : {title} — {company}\nLa page de l'offre indique un contrat que tu "
                   f"refuses ({report.contrat_detecte}). L'offre est passée en Rejetées.\n{offer_link(offer_id)}")
        elif outcome == "submitted":
            a = offer.application
            a.applied_at = datetime.now(timezone.utc)
            a.submission_screenshot = shot.relative_to(s.data_dir).as_posix() if shot else None
            # remplace l'ancien « Non envoyée : CAPTCHA… », qui restait affiché sous « Candidature envoyée »
            a.send_log = submitted_log(report.confirmed)
            a.fill_report = report.as_dict()
            offer.set_status(OfferStatus.APPLIED, "envoyée après validation humaine")
            doubt = "" if report.confirmed else f"\n⚠️ {a.send_log}"
            notify(f"✅ Candidature envoyée : {title} — {company}{doubt}\n{offer_link(offer_id)}")
        else:
            offer.application.filled_at = None
            if outcome != "contrat_refuse":   # déjà passée en Rejetées avec sa notification
                print(f"Rien n'a été envoyé ({outcome}). L'offre reste APPROVED.")
    return outcome


def captcha_queue(db) -> list[int]:
    """Ids des offres APPROVED bloquées par un CAPTCHA, triées par score décroissant puis id croissant."""
    from sqlalchemy import select
    from app.models import Application, Offer, OfferStatus

    offers = db.scalars(
        select(Offer).join(Offer.application).where(
            Offer.status == OfferStatus.APPROVED,
            Application.applied_at.is_(None),
        )
    ).all()
    queued = [o for o in offers if (o.application.fill_report or {}).get("captcha_bloque")]
    queued.sort(key=lambda o: (-(o.score.total if o.score and o.score.total is not None else 0), o.id))
    return [o.id for o in queued]


def run_captcha_batch(timeout_s: int = 10 * 60) -> dict:
    """Enchaîne dans le navigateur toutes les candidatures bloquées par un CAPTCHA."""
    from app.db import session_scope
    from app.notify import notify

    with session_scope() as db:
        ids = captcha_queue(db)
    if not ids:
        notify("🧩 Aucune candidature en attente de CAPTCHA.")
        return {}
    counts: dict[str, int] = {}
    for oid in ids:
        try:
            outcome = run_for_offer(oid, "dashboard", timeout_s=timeout_s)
        except (Exception, SystemExit) as e:  # noqa: BLE001 — une offre en erreur ne bloque pas la suite
            log.warning("Session CAPTCHA : offre %s en erreur (%s)", oid, e)
            outcome = "error"
        counts[outcome] = counts.get(outcome, 0) + 1
    envoyees = counts.get("submitted", 0)
    restantes = sum(v for k, v in counts.items() if k != "submitted")
    notify(f"🧩 Session CAPTCHA terminée : {envoyees} envoyée(s), {restantes} laissée(s) dans la file.\n"
           f"{get_settings().dashboard_url}")
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Agent 4 : remplissage + validation humaine")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--offer-id", type=int)
    g.add_argument("--next", action="store_true", help="traite toutes les offres APPROVED, une par une")
    g.add_argument("--captcha-batch", action="store_true",
                   help="valide à la suite toutes les candidatures arrêtées par un CAPTCHA")
    ap.add_argument("--mode", choices=["dashboard", "terminal", "manual"], default="dashboard")
    args = ap.parse_args()

    if args.offer_id:
        run_for_offer(args.offer_id, args.mode)
        return
    if args.captcha_batch:
        run_captcha_batch()
        return
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Offer, OfferStatus
    with session_scope() as db:
        ids = db.scalars(select(Offer.id).where(Offer.status == OfferStatus.APPROVED).order_by(Offer.id)).all()
    print(f"{len(ids)} offre(s) approuvée(s) à traiter.")
    for oid in ids:
        run_for_offer(oid, args.mode)


if __name__ == "__main__":
    main()
