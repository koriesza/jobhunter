"""Pilote automatique : approuve et envoie les candidatures sans intervention, dans des limites fixées.

Réglages : section `envoi_automatique` de config/criteres.yaml.

Cycle (tâche de fond toutes les 10 min, app/worker/runtime.py) :
  1. Les brouillons DRAFT_READY assez bien notés, sans signal d'alerte, avec un canal d'envoi
     utilisable, sont approuvés automatiquement (plafond quotidien respecté) et programmés après
     un délai d'annulation. Tu reçois une notification avec le lien pour annuler.
  2. À l'échéance, en jours ouvrés et dans la plage horaire, l'envoi part :
       - email   : offre avec adresse de contact -> email depuis ta boîte mail, CV + lettre en PJ ;
       - formulaire : ATS (Greenhouse, Lever, Ashby, Workable, Teamtailor…) -> Chromium sans écran,
         envoi seulement si tout est rempli et sans CAPTCHA.
  3. Tout ce qui ne peut pas partir proprement retombe en manuel, avec une notification qui dit pourquoi.

Jamais d'envoi automatique sur LinkedIn, Indeed, WTTJ, France Travail, HelloWork, APEC ou Workday :
ces plateformes exigent ton compte candidat et interdisent l'automatisation ; ces offres te sont
signalées avec le lien pour postuler toi-même (CV et lettre déjà prêts). Avant cela, on cherche la même
offre sur la page carrières de l'employeur (use_direct_form) : trouvée, la candidature passe par son formulaire.
"""
from __future__ import annotations

import logging
import tempfile
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import urls
from app.config import get_settings, load_criteres
from app.models import Application, Offer, OfferStatus

log = logging.getLogger(__name__)
PARIS = ZoneInfo("Europe/Paris")
FORM_ATS = {"greenhouse", "lever", "ashby", "workable", "teamtailor", "smartrecruiters", "recruitee",
            "welcomekit", "personio", "generic"}
PLATFORM_ATS = {"linkedin", "indeed", "wttj", "france_travail", "hellowork", "apec", "workday", "email"}
PLATFORM_HOSTS = ("linkedin.com", "indeed.", "welcometothejungle.com", "francetravail.fr", "hellowork.com",
                  "apec.fr", "myworkdayjobs.com")
DEFAULTS: dict[str, Any] = {
    "actif": False, "score_min": 85, "max_par_jour": 5, "delai_annulation_minutes": 120,
    "cocher_consentements": False, "canaux": ["email", "formulaire"], "heures": [9, 18],
    "jours_ouvres_seulement": True, "refuser_si_red_flags": True,
    # Délivrabilité (app/suivi.py) : plafond d'emails qui monte chaque semaine, envois étalés
    "montee_en_charge": {"actif": True, "depart": 5, "hausse_par_semaine": 5},
    "espacement_minutes": 15,
    # Une seule candidature par entreprise sur cette période (0 = pas de limite)
    "delai_meme_entreprise_jours": 60,
}



def _opposed(address) -> bool:
    """Adresse qui a répondu « stop » (data/oppositions.json, voir decideurs.py)."""
    from app.agents.decideurs import is_opposed
    return bool(address) and is_opposed(address)

def profile_is_example() -> bool:
    """Verrou : jamais d'envoi réel avec le profil fictif de l'exemple, ni avec un profil que tu n'as
    pas relu et validé (clé "valide": true dans profil_maitre.json)."""
    from app.config import load_profil_raw
    raw = load_profil_raw()
    ident = raw.get("identite") or {}
    is_example = ident.get("email", "").endswith("exemple@mail.fr") or ident.get("nom", "") == "Exemple"
    return is_example or raw.get("valide") is not True


def config() -> dict[str, Any]:
    return DEFAULTS | (load_criteres().get("envoi_automatique") or {})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


# ───────────────────────── Décisions ─────────────────────────

def channel_for(offer: Offer, c: dict) -> Optional[str]:
    canaux = c["canaux"]
    if offer.contact_email and "email" in canaux:
        return "email"
    if "formulaire" not in canaux:
        return None
    ats = (offer.ats_type or "").lower()
    if ats in FORM_ATS:
        return "formulaire"
    url = offer.apply_url or ""
    host = urls.host(url)
    if url.startswith("http") and ats not in PLATFORM_ATS and not any(h in host for h in PLATFORM_HOSTS):
        return "formulaire"   # page carrière d'entreprise : adaptateur générique
    return None


def find_direct_form(offer: Offer) -> Optional[dict]:
    """La même offre publiée sur la page carrières de l'employeur (réseau : remplacé dans les tests)."""
    from app.agents.enrich import direct_apply
    return direct_apply(offer)


def use_direct_form(offer: Offer, c: dict) -> bool:
    """Offre sans canal (agrégateur comme Jooble ou Himalayas, plateforme à compte candidat) : si l'employeur
    publie la même offre sur son propre ATS, le lien de candidature pointe désormais vers ce formulaire.
    Retourne True si le lien a changé."""
    if "formulaire" not in c["canaux"] or (offer.ats_type or "").lower() == "email" or not offer.company:
        return False
    try:
        found = find_direct_form(offer)
    except Exception as e:  # noqa: BLE001 — page carrières en panne : l'offre reste simplement manuelle
        log.info("Formulaire direct de %s introuvable : %s", offer.company, e)
        return False
    if not found or (found["ats_type"] or "").lower() not in FORM_ATS:
        return False
    log.info("Offre %s : formulaire de l'employeur trouvé (%s), à la place de %s",
             offer.id, found["apply_url"], offer.apply_url or offer.url)
    offer.apply_url, offer.ats_type = found["apply_url"], found["ats_type"]
    return True


def in_send_window(c: dict, now: Optional[datetime] = None) -> bool:
    local = (now or utcnow()).astimezone(PARIS)
    if c["jours_ouvres_seulement"] and local.weekday() >= 5:
        return False
    h0, h1 = c["heures"]
    return dtime(h0) <= local.time() < dtime(h1)


def auto_count_today(db: Session, now: Optional[datetime] = None) -> int:
    local_midnight = (now or utcnow()).astimezone(PARIS).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.scalar(select(func.count(Application.id)).where(
        Application.channel.is_not(None), Application.approved_at >= local_midnight.astimezone(timezone.utc)
    )) or 0


def maybe_auto_approve(db: Session, offer: Offer, c: Optional[dict] = None, now: Optional[datetime] = None) -> str:
    """Retourne : 'off', 'profil_exemple', 'score', 'red_flags', 'ats', 'date_limite', 'meme_entreprise', 'manuel',
    'rebond', 'plafond' ou le canal ('email'/'formulaire')."""
    from app import suivi
    c = c or config()
    now = now or utcnow()
    if not c["actif"]:
        return "off"
    if profile_is_example():
        return "profil_exemple"
    if offer.status != OfferStatus.DRAFT_READY or not offer.score or not offer.application:
        return "off"
    if offer.score.total < c["score_min"]:
        return "score"
    if c["refuser_si_red_flags"] and offer.score.red_flags:
        return "red_flags"
    rep = offer.application.ats_report or {}
    ats_cfg = load_criteres().get("ats") or {}
    if rep and (rep.get("score", 0) < int(ats_cfg.get("score_min_envoi_auto", 70))
                or rep.get("ai_decision") == "rejete"):
        return "ats"
    if suivi.deadline_passed(offer, now):
        return "date_limite"
    if offer.source == "spontanee":
        from app.agents.spontaneous import config as spont_config
        if not spont_config().get("envoi_automatique"):
            return "spontanee_manuelle"           # relue et approuvée par toi (réglage Sources → Spontanées)
    days = int(c.get("delai_meme_entreprise_jours") or 0)
    if days and suivi.recent_applications_same_company(db, offer, days):
        return "meme_entreprise"
    ch = channel_for(offer, c) or (channel_for(offer, c) if use_direct_form(offer, c) else None)
    if ch is None:
        return "manuel"
    if ch == "email" and suivi.address_bounced(db, offer.contact_email):
        return "rebond"
    if ch == "email" and _opposed(offer.contact_email):
        return "opposition"
    if auto_count_today(db, now) >= c["max_par_jour"]:
        return "plafond"
    if ch == "email" and suivi.email_budget_left(db, c, now) <= 0:
        return "plafond"
    app = offer.application
    app.channel = ch
    app.approved_at = now
    app.auto_send_at = now + timedelta(minutes=int(c["delai_annulation_minutes"]))
    app.send_log = None
    offer.set_status(OfferStatus.APPROVED, f"pilote automatique ({ch})")
    db.flush()
    return ch


# ───────────────────────── Envoi ─────────────────────────

def _applicant(offer: Offer):
    from app.agents.executor import ApplicantData
    from app.profile import current_employer, get_profile

    s, p, a = get_settings(), get_profile(), offer.application
    ident = p.identite
    return ApplicantData(
        first_name=ident.prenom, last_name=ident.nom, email=ident.email, phone=ident.telephone,
        city=ident.ville, linkedin=ident.linkedin, portfolio=ident.portfolio,
        current_company=current_employer(p),
        cv_path=s.data_dir / a.cv_pdf_path if a.cv_pdf_path else None,
        letter_path=s.data_dir / a.letter_pdf_path if a.letter_pdf_path else None,
        message=a.short_message or "",
    )


# Texte du dernier email de candidature envoyé, par offre : gardé pour la Messagerie (suivi.record_sent)
_derniers_corps: dict[int, str] = {}


def send_by_email(offer: Offer) -> str:
    from app import mailer
    from app.agents.contacts import transparency_ps

    d = _applicant(offer)
    a = offer.application
    spontaneous = (a.letter_json or {}).get("kind") == "spontane"
    ps = (a.letter_json or {}).get("ps") or transparency_ps(offer, a.langue)
    body = mailer.candidature_body(a.short_message or "", d.full_name, d.phone, d.linkedin, a.langue, complete=spontaneous,
                                   ps=ps)
    msg = mailer.build_message(
        offer.contact_email, a.email_subject or f"Candidature : {offer.title}", body,
        [p for p in (d.cv_path, d.letter_path) if p and Path(p).exists()],
        sender_name=d.full_name, reply_to=d.email if d.email != get_settings().mail_address else None,
    )
    mid = mailer.send(msg)
    _derniers_corps[offer.id] = body
    return mid


def send_by_form(offer: Offer, c: dict, headless: bool = True) -> tuple[str, dict, Optional[Path]]:
    from app import envoi
    from app.agents.executor import fill_and_wait, make_answerer
    from app.profile import get_profile

    d = _applicant(offer)
    answerer = make_answerer(offer, get_profile(), "auto")
    out_dir = d.cv_path.parent if d.cv_path else get_settings().output_dir
    c_criteres = load_criteres()   # contrat refusé lu sur la page de l'offre avant tout remplissage
    with tempfile.TemporaryDirectory(prefix="jh_auto_") as profile_dir:
        outcome, report, shot = fill_and_wait(
            offer.apply_url or offer.url, d, ats_type=offer.ats_type, mode="auto", headless=headless,
            check_consents=bool(c["cocher_consentements"]), screenshot_dir=out_dir, user_data_dir=Path(profile_dir),
            answerer=answerer, on_step=lambda texte: envoi.etape(offer.id, texte), criteres=c_criteres,
        )
    return outcome, report.as_dict(), shot


ENVOI_INTERROMPU = (
    "Envoi interrompu : JobHunter s'est arrêté pendant l'envoi. La candidature est peut-être partie : "
    "vérifie tes emails envoyés ou l'accusé de réception. Si elle est partie, clique « Marquer comme envoyée » ; "
    "sinon, relance l'envoi."
)


def _reserver(db: Session, offer: Offer, programme: bool) -> bool:
    """Réserve l'envoi en base (UPDATE conditionnel + commit) : empêche tout double envoi."""
    a = offer.application
    if a is None:
        return False
    db.flush()
    conds = [
        Application.id == a.id,
        Application.send_started_at.is_(None),
        Application.applied_at.is_(None),
        Application.offer_id.in_(select(Offer.id).where(Offer.id == offer.id, Offer.status == OfferStatus.APPROVED)),
    ]
    if programme:
        conds.append(Application.auto_send_at.is_not(None))
    res = db.execute(
        update(Application)
        .where(*conds)
        .values(send_started_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(offer)
    db.refresh(offer.application)
    return res.rowcount == 1


def send_one(db: Session, offer: Offer, c: dict, notify=None, programme: bool = False) -> str:
    from app import envoi, suivi
    from app.notify import notify as default_notify, offer_link

    notify = notify or default_notify
    a = offer.application
    label = f"{offer.title} — {offer.company}"
    if suivi.deadline_passed(offer):
        a.auto_send_at = None
        a.send_log = "Non envoyée : la date limite de candidature est dépassée."
        db.commit()
        return "date_limite"
    if not _reserver(db, offer, programme):
        log.info("Envoi ignoré pour l'offre %s : déjà en cours, envoyée, annulée ou rejetée", offer.id)
        return "deja_en_cours"
    a = offer.application
    try:
        mid: Optional[str] = None
        try:
            if a.channel == "email":
                envoi.etape(offer.id, f"Envoi de l'email à {offer.contact_email}")
                if suivi.address_bounced(db, offer.contact_email):
                    raise RuntimeError(f"l'adresse {offer.contact_email} a déjà renvoyé un email en erreur (rebond)")
                if _opposed(offer.contact_email):
                    raise RuntimeError(f"{offer.contact_email} a demandé à ne plus être contacté (« stop »)")
                mid = send_by_email(offer)
                outcome, shot, report = "submitted", None, {}
            else:
                outcome, report, shot = send_by_form(offer, c)
        except Exception as e:  # noqa: BLE001 — un envoi raté ne doit pas bloquer les suivants
            log.exception("Envoi automatique en échec (offre %s)", offer.id)
            a.send_started_at = None
            a.auto_send_at = None
            a.send_log = f"Erreur : {e}"[:2000]
            msg = f"⛔ Envoi automatique impossible : {label}\n{e}\nÀ faire toi-même : {offer_link(offer.id)}"
            db.commit()
            notify(msg)
            return "error"

        if a.channel == "email":
            suivi.record_sent(db, offer.id, offer.contact_email, a.email_subject or f"Candidature : {offer.title}", mid,
                              body=_derniers_corps.pop(offer.id, None))
            a.send_log = f"Email envoyé à {offer.contact_email} ({mid})"
        else:
            a.fill_report = report

        a.send_started_at = None
        if outcome == "contrat_refuse":
            # La page de l'offre indique un contrat refusé (stage, alternance…) : rien n'a été rempli, l'offre part en Rejetées
            a.auto_send_at = None
            reasons = report.get("blocked") or [outcome]
            a.send_log = "Non envoyée : " + " ; ".join(reasons)
            offer.set_status(OfferStatus.REJECTED,
                             f"Contrat refusé d'après la page de candidature ({report.get('contrat_detecte')})", force=True)
            msg = (f"⛔ Candidature arrêtée : {label}\nLa page de l'offre indique un contrat que tu refuses "
                   f"({report.get('contrat_detecte')}). L'offre est passée en Rejetées.\n{offer_link(offer.id)}")
        elif outcome == "submitted":
            a.applied_at = utcnow()
            a.auto_send_at = None
            if shot:
                a.submission_screenshot = shot.relative_to(get_settings().data_dir).as_posix()
            offer.set_status(OfferStatus.APPLIED, f"envoyée automatiquement ({a.channel})")
            doubt = "" if report.get("confirmed") in (True, None) else \
                "\n⚠️ Pas de page de confirmation détectée : jette un œil à la capture."
            consents = report.get("consents_checked") or []
            cons = f"\nCases cochées pour toi : {', '.join(consents)}" if consents else ""
            msg = f"✅ Candidature envoyée ({a.channel}) : {label}{doubt}{cons}\n{offer_link(offer.id)}"
        else:
            a.auto_send_at = None
            reasons = report.get("blocked") or [outcome]
            a.send_log = "Non envoyée : " + " ; ".join(reasons)
            if report.get("captcha_bloque"):
                msg = (f"🧩 En file CAPTCHA : {label}\nTout est prêt, il ne manque que le CAPTCHA. Valide-les toutes d'un coup : "
                       f"tableau de bord → « Valider mes CAPTCHA ».\n{offer_link(offer.id)}")
            else:
                msg = (f"✋ Pas envoyée automatiquement : {label}\nRaison : {'; '.join(reasons)}\n"
                       f"Pour finir : sur la fiche, clique « Remplir le formulaire pour moi » (il remplit le formulaire, "
                       f"tu cliques Envoyer)\n"
                       f"{offer_link(offer.id)}")
        db.commit()
        notify(msg)
        return outcome
    finally:
        envoi.fin(offer.id)


def reprendre_interrompus(db: Session, avant: datetime, notify=None) -> int:
    """Candidatures dont l'envoi a été interrompu avant `avant` : libère le verrou, coupe l'envoi auto et prévient."""
    from app.notify import notify as default_notify, offer_link

    notify = notify or default_notify
    avant = _aware(avant)
    rows = db.scalars(
        select(Offer).join(Offer.application).where(
            Application.send_started_at.is_not(None),
            Application.send_started_at < avant,
        )
    ).all()
    count = 0
    for offer in rows:
        a = offer.application
        a.send_started_at = None
        a.auto_send_at = None
        msg: Optional[str] = None
        if a.applied_at is None and offer.status == OfferStatus.APPROVED:
            a.send_log = ENVOI_INTERROMPU
            msg = (f"⚠️ Envoi interrompu : {offer.title} — {offer.company}\n"
                   f"Elle est peut-être partie : vérifie avant de la renvoyer.\n{offer_link(offer.id)}")
        db.commit()
        if msg:
            notify(msg)
        count += 1
    return count


def consider(db: Session, offer: Offer, c: Optional[dict] = None, now: Optional[datetime] = None, notify=None) -> str:
    """Décide pour UN brouillon et prévient. Retourne le résultat de maybe_auto_approve."""
    from app.notify import notify as default_notify, offer_link

    notify, c = notify or default_notify, c or config()
    res = maybe_auto_approve(db, offer, c, now)
    db.commit()
    msg: Optional[str] = None
    if res in ("email", "formulaire"):
        when = _aware(offer.application.auto_send_at).astimezone(PARIS)
        window = "" if in_send_window(c, when) else " (parti au prochain créneau ouvré)"
        msg = (f"🤖 Envoi automatique programmé ({res}, {offer.score.total}/100) vers {when:%H:%M}{window} : "
               f"{offer.title} — {offer.company}\nPour annuler : {offer_link(offer.id)}")
    elif res == "ats":
        r = offer.application.ats_report or {}
        offer.application.send_log = f"Contrôle ATS insuffisant pour un envoi automatique ({r.get('score')}/100, tri IA : {r.get('ai_decision')})"
        msg = (f"🔎 CV sous le seuil ATS ({r.get('score')}/100, tri IA : {r.get('ai_decision') or 'n/a'}) : "
               f"{offer.title} — {offer.company}\nÀ relire avant envoi : {offer_link(offer.id)}")
    elif res == "meme_entreprise":
        from app import suivi
        others = suivi.recent_applications_same_company(db, offer, int(c.get("delai_meme_entreprise_jours") or 0))
        names = ", ".join(f"« {o.title} »" for o in others[:3])
        offer.application.send_log = (f"Déjà une candidature récente chez {offer.company} ({names}) : pas d'envoi "
                                      "automatique. Approuve-la toi-même si tu veux vraiment postuler une seconde fois.")
        msg = (f"🔁 Déjà candidat chez {offer.company} ({names}) : {offer.title} reste en attente de ta décision\n"
               f"{offer_link(offer.id)}")
    elif res == "date_limite":
        offer.application.send_log = "Date limite de candidature dépassée : pas d'envoi automatique."
    elif res == "rebond":
        offer.application.send_log = (f"L'adresse {offer.contact_email} a déjà renvoyé un email en erreur : "
                                      "trouve une autre façon de postuler.")
        msg = f"📭 Adresse invalide pour {offer.title} — {offer.company} (rebond déjà reçu)\n{offer_link(offer.id)}"
    elif res == "opposition":
        offer.application.send_log = f"{offer.contact_email} a demandé à ne plus être contacté : pas d'envoi."
    elif res == "manuel":
        offer.application.send_log = "Plateforme à compte candidat : à envoyer toi-même"
        msg = (f"🖐️ À envoyer toi-même ({offer.score.total}/100) : {offer.title} — {offer.company}\n"
               f"CV et lettre prêts : {offer_link(offer.id)}\nPostuler : {offer.apply_url or offer.url}")
    db.commit()
    if msg:
        notify(msg)
    return res


def tick(db: Session, now: Optional[datetime] = None, notify=None) -> dict:
    """Une passe du pilote : approbations puis envois échus. Appelé toutes les 10 min par le planning."""
    from app.notify import notify as default_notify, offer_link

    notify = notify or default_notify
    c, now = config(), now or utcnow()
    stats = {"approuvees": 0, "envoyees": 0, "bloquees": 0}
    if not c["actif"] or profile_is_example():
        return stats

    drafts = db.scalars(select(Offer).join(Offer.application).where(
        Offer.status == OfferStatus.DRAFT_READY, Application.channel.is_(None), Application.send_log.is_(None)
    )).all()
    for offer in sorted(drafts, key=lambda o: -(o.score.total if o.score else 0)):
        db.refresh(offer)
        if offer.application is not None:
            db.refresh(offer.application)
        res = consider(db, offer, c, now, notify)
        if res in ("email", "formulaire"):
            stats["approuvees"] += 1
        elif res == "plafond":
            break

    if not in_send_window(c, now):
        db.commit()
        return stats
    from app import suivi
    due = db.scalars(select(Offer).join(Offer.application).where(
        Offer.status == OfferStatus.APPROVED, Application.auto_send_at.is_not(None), Application.auto_send_at <= now
    ).order_by(Application.auto_send_at)).all()
    emails_this_tick = 0
    for offer in due:
        is_email = offer.application.channel == "email"
        if is_email:
            # étalement : un email par passage au plus, et un écart minimum entre deux emails
            spread = int(c.get("espacement_minutes") or 0) > 0
            if (spread and emails_this_tick) or not suivi.spacing_ok(db, c, now):
                continue
        out = send_one(db, offer, c, notify, programme=True)
        if out == "deja_en_cours":
            continue
        if is_email:
            emails_this_tick += 1
        stats["envoyees" if out == "submitted" else "bloquees"] += 1
    db.commit()
    return stats


def send_after_approval(db: Session, offer: Offer, notify=None) -> str:
    """Clic « Approuver » dans le dashboard = tu as relu ce CV et cette lettre : la candidature part
    tout de suite (sans délai d'annulation ni plage horaire). Le verrou "valide" du profil ne concerne
    que le pilote automatique ; seul le profil d'exemple bloque.
    Retourne 'submitted', 'manuel', 'profil_exemple', 'error' ou la raison du blocage du formulaire."""
    from app.notify import notify as default_notify, offer_link

    notify = notify or default_notify
    c = config()
    a = offer.application
    from app.config import load_profil_raw
    ident = (load_profil_raw().get("identite") or {})
    if ident.get("email", "").endswith("exemple@mail.fr") or ident.get("nom", "") == "Exemple":
        a.send_log = "Non envoyée : le profil est encore celui de l'exemple (config/profil_maitre.json)."
        db.commit()
        return "profil_exemple"
    both = c | {"canaux": ["email", "formulaire"]}
    ch = channel_for(offer, both) or (channel_for(offer, both) if use_direct_form(offer, both) else None)
    if ch is None:
        a.send_log = ("À envoyer toi-même : ce site demande ton compte candidat (LinkedIn, Indeed, WTTJ…). "
                      "Clique « Postuler sur le site », joins le CV et la lettre, puis « Marquer comme envoyée ».")
        msg = (f"🖐️ À envoyer toi-même : {offer.title} — {offer.company}\n"
               f"Postuler : {offer.apply_url or offer.url}\nCV et lettre : {offer_link(offer.id)}")
        db.commit()
        notify(msg)
        return "manuel"
    a.channel = ch
    a.send_log = None
    return send_one(db, offer, c, notify)

