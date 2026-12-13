"""Onglet « Compétences » : annonces plafonnées à 65 et reprise des notes (app/competences_plafond.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData
from starlette.requests import Request

from app import competences_plafond as CP

LOT = 20

router = APIRouter()


def _db():
    from app.api.main import db
    yield from db()


def _templates():
    from app.api.main import templates
    return templates


async def _form(request: Request) -> FormData:
    return await request.form()


def _parse_int(val) -> int:
    try:
        return max(0, int(str(val or "0").strip()))
    except ValueError:
        return 0


def _etat(s: Session):
    choix = CP.lire_choix()
    profil = CP.profil_actuel(en_plus=choix["oui"].values())
    decidees = set(choix["oui"]) | set(choix["non"])
    liste = CP.plafonnees(s)
    props = CP.propositions(liste, profil, decidees)
    return choix, profil, liste, props


def _enregistrer_lot(s: Session, form: FormData) -> int:
    """Enregistre les choix valides du lot affiché et renvoie le nombre de propositions restées sans réponse."""
    _, _, _, props = _etat(s)
    par_cle = {p.cle: p.terme for p in props}
    decisions: dict[str, tuple[str, str]] = {}
    for champ, valeur in form.multi_items():
        if not champ.startswith("choix:"):
            continue
        k = champ[len("choix:"):]
        verdict = str(valeur).strip()
        if k in par_cle and verdict in ("oui", "non"):
            decisions[k] = (par_cle[k], verdict)
    if decisions:
        CP.enregistrer(decisions)

    lot_vus: list[str] = []
    for brut in form.getlist("lot"):
        k = str(brut)
        if k in par_cle and k not in lot_vus:
            lot_vus.append(k)
    return sum(1 for k in lot_vus if k not in decisions)


@router.get("/competences")
def page(request: Request, debut: int = 0, message: str = "", n: int = 0, s: Session = Depends(_db)):
    choix, profil, liste, props = _etat(s)
    if debut < 0 or debut >= len(props):
        debut = 0
    lot = props[debut : debut + LOT]
    a_reprendre = len(CP.recalculer(s, profil, simuler=True))
    return _templates().TemplateResponse(request, "competences.html", {
        "plafonnees": liste,
        "propositions_total": len(props),
        "lot": lot,
        "debut": debut,
        "fin": debut + len(lot),
        "a_suite": debut + len(lot) < len(props),
        "oui": choix["oui"],
        "non": choix["non"],
        "dernier": choix["dernier"],
        "a_reprendre": a_reprendre,
        "a_rediger": CP.a_rediger(s),
        "seuil": CP.seuil_acceptation(),
        "message": message,
        "n": max(0, n),
    })


@router.post("/competences/suite")
def suite(form: FormData = Depends(_form), s: Session = Depends(_db)):
    sans_reponse = _enregistrer_lot(s, form)
    debut = _parse_int(form.get("debut"))
    return RedirectResponse(f"/competences?debut={debut + sans_reponse}#verifier", status_code=303)


@router.post("/competences/terminer")
def terminer(form: FormData = Depends(_form), s: Session = Depends(_db)):
    _enregistrer_lot(s, form)
    CP.terminer(s)
    return RedirectResponse("/competences?message=repris#resultat", status_code=303)


@router.post("/competences/revoir")
def revoir(form: FormData = Depends(_form)):
    k = str(form.get("cle") or "").strip()
    if k:
        CP.oublier(k)
    return RedirectResponse("/competences#verifier", status_code=303)


@router.post("/competences/rediger")
def rediger(form: FormData = Depends(_form), s: Session = Depends(_db)):
    ids: list[int] = []
    for brut in form.getlist("offre"):
        try:
            ids.append(int(str(brut).strip()))
        except ValueError:
            continue
    faites = CP.rediger(s, ids)
    if faites:
        from app.worker.tasks import write_draft
        for oid in faites:
            write_draft.delay(oid, force=True)
    return RedirectResponse(f"/competences?message=redaction&n={len(faites)}#resultat", status_code=303)
