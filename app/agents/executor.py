"""Agent 4 — Exécuteur : pré-remplit le formulaire, puis S'ARRÊTE avant l'envoi.

À lancer sur Windows (navigateur visible), pas dans Docker :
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

from app.config import get_settings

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

    def as_dict(self) -> dict:
        return {"filled": self.filled, "uploaded": self.uploaded, "left_for_you": self.left_for_you,
                "submit_found": self.submit_found, "consents_checked": self.consents_checked,
                "blocked": self.blocked, "confirmed": self.confirmed}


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
    ("current_company", r"entreprise actuelle|current (company|employer)|\borg\b|soci[eé]t[eé] actuelle"),
    ("city", r"\bville\b|\bcity\b|localisation|location|lieu de r[eé]sidence"),
]
TEXTAREA_PATTERNS: list[tuple[str, str]] = [
    ("message", r"motivation|cover|lettre|message|pourquoi|why|additional|compl[eé]mentaire|comments?|pr[eé]sentez"),
]
FILE_PATTERNS: list[tuple[str, str]] = [
    ("letter_path", r"lettre|cover"),
    ("cv_path", r"\bcv\b|resume|r[eé]sum[eé]|curriculum|cv_|_cv"),
]
SUBMIT_SELECTORS = [
    "button[type=submit]", "input[type=submit]",
    "button:has-text('Envoyer')", "button:has-text('Postuler')", "button:has-text('Soumettre')",
    "button:has-text('Submit')", "button:has-text('Apply')", "button:has-text('Send application')",
]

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


def _match(desc: str, patterns: list[tuple[str, str]]) -> Optional[str]:
    d = _norm(desc)
    for key, pat in patterns:
        if re.search(_norm(pat), d):
            return key
    return None


# ───────────────────────── Adaptateurs ATS ─────────────────────────

class GenericAdapter:
    """Remplissage par heuristique (labels, name, id, placeholder). Marche sur la plupart des formulaires simples."""
    name = "generic"
    explicit: dict[str, str] = {}   # sélecteur CSS -> clé de donnée, prioritaire sur l'heuristique

    def open_form(self, page: Page) -> None:
        pass

    def fill(self, page: Page, data: ApplicantData) -> FillReport:
        report = FillReport()
        for selector, key in self.explicit.items():
            loc = page.locator(selector)
            if loc.count():
                self._put(loc.first, key, data, report, selector)

        for i in range(page.locator("input, textarea, select").count()):
            el = page.locator("input, textarea, select").nth(i)
            info = el.evaluate(DESCRIBE_JS)
            ident = info["id"] and f"#{info['id']}" or info["name"] and f"[name='{info['name']}']" or f"champ #{i}"
            if info["done"] or info["type"] in ("hidden", "submit", "button", "image", "reset"):
                continue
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
        if key.endswith("_path"):
            el.set_input_files(str(value))
            report.uploaded[label] = Path(value).name
        else:
            el.fill(str(value))
            report.filled[label] = key
        el.evaluate("e => e.dataset.jh = '1'")   # évite un second passage heuristique
        return True

    def submit_button(self, page: Page) -> Optional[Locator]:
        for sel in SUBMIT_SELECTORS:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                return loc.first
        return None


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
            btn.first.click()
            page.wait_for_timeout(800)


def pick_adapter(url: str, ats_type: Optional[str] = None) -> GenericAdapter:
    u = url.lower()
    if ats_type == "lever" or "lever.co" in u:
        return LeverAdapter()
    if ats_type == "greenhouse" or "greenhouse.io" in u:
        return GreenhouseAdapter()
    # Workday / WTTJ : comptes candidats et étapes multiples -> heuristique + finition manuelle
    return GenericAdapter()


# ───────────────────────── Pause humaine ─────────────────────────

BANNER_JS = """([msg]) => {
  const b = document.createElement('div');
  b.id = '__jobhunter_banner';
  b.textContent = msg;
  Object.assign(b.style, {position:'fixed', top:'0', left:'0', right:'0', zIndex: 2147483647,
    background:'#b42318', color:'#fff', font:'600 14px/1.4 system-ui, sans-serif', padding:'10px 16px',
    textAlign:'center', boxShadow:'0 2px 8px rgba(0,0,0,.3)'});
  document.body.appendChild(b);
  document.body.style.paddingTop = (b.offsetHeight + 8) + 'px';
}"""

WATCH_SUBMIT_JS = """() => {
  if (window.__jhWatching) return; window.__jhWatching = true;
  document.addEventListener('submit', () => window.__jhSubmitted('submit'), true);
  document.addEventListener('click', e => {
    const t = e.target.closest('button, input[type=submit]');
    if (!t || t.dataset.jobhunterSubmit !== '1') return;
    const f = t.form || t.closest('form');
    if (!f || f.checkValidity()) window.__jhSubmitted('click');   // un clic bloqué par la validation ne compte pas
  }, true);
}"""

CAPTCHA_JS = """() => !!document.querySelector(
  'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], iframe[src*="captcha"],'
  + ' .g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')"""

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

CONFIRM_RE = re.compile(r"merci|thank you|candidature (a bien été |a été )?(envoy|reçu|transmis)|"
                        r"application (has been )?(received|submitted|sent)|we.ve received", re.I)

FORM_PROBLEMS_JS = """btn => {
  const f = btn.form || btn.closest('form');
  if (!f) return [];
  return [...f.querySelectorAll('input, select, textarea')].filter(el => !el.checkValidity()).map(el => {
    const l = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    return ((l && l.innerText) || el.name || el.id || el.type).trim().slice(0, 80);
  });
}"""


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
) -> tuple[str, FillReport, Optional[Path]]:
    """Retourne (issue, rapport, capture) ; issue ∈ {"submitted", "cancelled", "timeout", "blocked"}.

    mode="auto" (pilote automatique) : aucune attente humaine. Envoi seulement si le formulaire est
    complet et sans CAPTCHA ; sinon issue "blocked" avec les raisons dans report.blocked."""
    screenshot_dir = screenshot_dir or get_settings().output_dir
    user_data_dir = user_data_dir or get_settings().data_dir / "browser_profile"
    adapter = pick_adapter(url, ats_type)
    submitted: dict[str, str] = {}

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(user_data_dir), headless=headless, slow_mo=40, locale="fr-FR",
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.expose_function("__jhSubmitted", lambda how: submitted.setdefault("how", how))
        page.goto(url, wait_until="domcontentloaded")
        adapter.open_form(page)
        page.wait_for_load_state("domcontentloaded")

        report = adapter.fill(page, data)
        btn = adapter.submit_button(page)
        report.submit_found = btn is not None
        if btn:
            btn.evaluate("el => { el.dataset.jobhunterSubmit = '1'; el.style.outline = '4px solid #b42318'; "
                         "el.style.outlineOffset = '3px'; el.scrollIntoView({block: 'center'}); }")
        todo = f" | À compléter : {', '.join(report.left_for_you[:4])}" if report.left_for_you else ""
        if mode != "auto":
            page.evaluate(BANNER_JS, [f"JobHunter : relis tout. Rien n'est envoyé sans toi.{todo}"])
        page.evaluate(WATCH_SUBMIT_JS)

        before = screenshot_dir / f"prefill_{datetime.now():%Y%m%d_%H%M%S}.png"
        page.screenshot(path=str(before), full_page=True)
        if on_ready:
            on_ready(report, before)

        if mode == "auto":
            outcome = _auto_decision(page, btn, report, check_consents)
        else:
            outcome = _wait_for_decision(page, btn, submitted, mode, poll_decision, timeout_s, on_blocked)
        shot: Optional[Path] = None
        if outcome == "submitted":
            page.wait_for_timeout(2500)  # laisse la page de confirmation s'afficher
            shot = screenshot_dir / f"submitted_{datetime.now():%Y%m%d_%H%M%S}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
                report.confirmed = bool(CONFIRM_RE.search(page.inner_text("body")))
            except Exception:  # page fermée par l'ATS après envoi
                shot = None
        ctx.close()
    return outcome, report, shot


def _auto_decision(page, btn, report: FillReport, check_consents: bool) -> str:
    if page.evaluate(CAPTCHA_JS):
        report.blocked.append("CAPTCHA présent (pas de contournement : à envoyer toi-même)")
        return "blocked"
    if btn is None:
        report.blocked.append("bouton d'envoi introuvable")
        return "blocked"
    if check_consents:
        report.consents_checked = btn.evaluate(CONSENTS_JS)
    problems = btn.evaluate(FORM_PROBLEMS_JS)
    if problems:
        report.blocked += [f"champ requis non rempli : {p}" for p in problems]
        return "blocked"
    btn.click()
    return "submitted"


def _wait_for_decision(page, btn, submitted, mode, poll_decision, timeout_s, on_blocked=None) -> str:
    if mode == "terminal":
        while True:
            answer = input("\n>>> Formulaire prêt. Vérifie dans le navigateur. Envoyer maintenant ? [o/N] ").strip().lower()
            if answer not in ("o", "oui", "y", "yes") or not btn:
                return "submitted" if submitted else "cancelled"
            problems = btn.evaluate(FORM_PROBLEMS_JS)
            if not problems:
                btn.click()
                return "submitted"
            print(f"Pas envoyé : complète d'abord {problems}")

    deadline = time.monotonic() + timeout_s
    print(">>> En attente : clique « Envoyer » dans la page, ou décide depuis le dashboard.")
    while time.monotonic() < deadline:
        if page.is_closed():
            return "cancelled"
        if submitted:
            return "submitted"
        decision = poll_decision() if (poll_decision and mode == "dashboard") else None
        if decision == "confirm":
            problems = btn.evaluate(FORM_PROBLEMS_JS) if btn else ["bouton d'envoi introuvable"]
            if problems:
                # On ne clique pas sur un formulaire incomplet : on te le dit et on attend une nouvelle confirmation
                if on_blocked:
                    on_blocked(problems)
                print(f"Envoi bloqué, champs à compléter : {problems}")
            else:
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

def run_for_offer(offer_id: int, mode: str = "dashboard", headless: bool = False) -> str:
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
        app.submit_decision = app.submit_decision_at = None
        url, ats, email_to = offer.apply_url or offer.url, offer.ats_type, offer.contact_email
        title, company = offer.title, offer.company
        cv = s.data_dir / app.cv_pdf_path if app.cv_pdf_path else None
        letter = s.data_dir / app.letter_pdf_path if app.letter_pdf_path else None
        message, subject = app.short_message or "", app.email_subject or f"Candidature : {offer.title}"

    ident = prof.identite
    current = next((e.entreprise for e in prof.experiences if not e.fin), "")
    data = ApplicantData(
        first_name=ident.prenom, last_name=ident.nom, email=ident.email, phone=ident.telephone,
        city=ident.ville, linkedin=ident.linkedin, portfolio=ident.portfolio, current_company=current,
        cv_path=cv, letter_path=letter, message=message,
    )

    if ats == "email" or (email_to and not url):
        body = f"Bonjour,\n\n{message}\n\nCordialement,\n{data.full_name}\n{data.phone}"
        eml = build_eml(email_to, subject, body, data.email, [p for p in (cv, letter) if p], cv.parent / "candidature.eml")
        notify(f"✉️ Brouillon email prêt : {title} — {company}\n{eml}\nOuvre-le, relis, envoie, puis marque « envoyée » : {offer_link(offer_id)}")
        print(f"Brouillon créé : {eml}  (double-clic pour l'ouvrir dans ton client mail)")
        return "email_draft"

    def poll() -> Optional[str]:
        with session_scope() as db:
            return db.get(Application, app_id).submit_decision

    def on_ready(report: FillReport, shot: Path) -> None:
        with session_scope() as db:
            a = db.get(Application, app_id)
            a.filled_at = datetime.now(timezone.utc)
            a.fill_report = report.as_dict()
        todo = f"\nÀ compléter toi-même : {', '.join(report.left_for_you)}" if report.left_for_you else ""
        notify(f"🟠 Formulaire pré-rempli : {title} — {company}{todo}\nConfirmer ou annuler : {offer_link(offer_id)}")

    def on_blocked(problems: list[str]) -> None:
        with session_scope() as db:
            db.get(Application, app_id).submit_decision = None   # le bouton du dashboard réapparaît
        notify(f"⛔ Envoi bloqué ({title}) : complète d'abord {', '.join(problems)} dans le navigateur, puis reconfirme.")

    with session_scope() as db:
        app_id = db.get(Offer, offer_id).application.id

    outcome, report, shot = fill_and_wait(
        url, data, ats_type=ats, mode=mode, poll_decision=poll, on_ready=on_ready, on_blocked=on_blocked,
        screenshot_dir=cv.parent if cv else None, headless=headless,
    )

    with session_scope() as db:
        offer = db.get(Offer, offer_id)
        if outcome == "submitted":
            offer.application.applied_at = datetime.now(timezone.utc)
            offer.application.submission_screenshot = shot.relative_to(s.data_dir).as_posix() if shot else None
            offer.set_status(OfferStatus.APPLIED, "envoyée après validation humaine")
            notify(f"✅ Candidature envoyée : {title} — {company}")
        else:
            offer.application.filled_at = None
            print(f"Rien n'a été envoyé ({outcome}). L'offre reste APPROVED.")
    return outcome


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Agent 4 : remplissage + validation humaine")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--offer-id", type=int)
    g.add_argument("--next", action="store_true", help="traite toutes les offres APPROVED, une par une")
    ap.add_argument("--mode", choices=["dashboard", "terminal", "manual"], default="dashboard")
    args = ap.parse_args()

    if args.offer_id:
        run_for_offer(args.offer_id, args.mode)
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
