"""Tests de l'historique des refus : mots-clés, citations IA, faux refus conditionnels et tableau de bord."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import refus
from app.agents import inbox
from app.agents.inbox import Mail, ReponseRecruteur
from app.api import main as api_main
from app.api.main import app
from app.models import Application, Base, InboxMessage, Offer, OfferStatus, StatusHistory
from tests.conftest import FakeLLM

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def _offre_envoyee(
    s,
    entreprise: str = "Valora Tech",
    poste: str = "Responsable Produit",
    statut: OfferStatus = OfferStatus.APPLIED,
    applied_at: datetime | None = T0,
    **app_kw,
) -> Offer:
    """Crée une offre fictive dotée d'une candidature en base."""
    cle = uuid.uuid4().hex
    o = Offer(
        source="manual",
        external_id=cle,
        url=f"https://exemple.test/{cle}",
        title=poste,
        company=entreprise,
        location="Nantes",
        description="Annonce fictive pour les tests.",
        content_hash=cle,
        status=statut,
    )
    s.add(o)
    s.flush()
    o.application = Application(cv_json={}, letter_json={}, applied_at=applied_at, **app_kw)
    s.flush()
    return o


@pytest.fixture
def client_isole(tmp_path):
    """Client FastAPI branché sur une base SQLite dédiée (aucune fuite entre tests)."""
    eng = create_engine(
        f"sqlite:///{tmp_path / 'refus.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    local = sessionmaker(bind=eng, expire_on_commit=False)

    def _override_db():
        s = local()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    app.dependency_overrides[api_main.db] = _override_db
    try:
        yield TestClient(app), local
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


# ───────────────────────── 1. Détection par mots-clés ─────────────────────────

@pytest.mark.parametrize("texte, attendu", [
    ("Nous recherchons un profil plus expérimenté pour encadrer l'équipe.", "experience"),
    ("Vous n'avez pas l'expérience requise pour ce poste.", "experience"),
    ("We chose a more experienced applicant for this role.", "experience"),
    ("Votre niveau d'anglais ne suffit pas pour nos échanges internationaux.", "langue"),
    ("This position requires a fluent German speaker.", "langue"),
    ("Compte tenu de l'éloignement géographique, nous ne donnons pas suite.", "lieu"),
    ("We are looking for someone based in Lyon and cannot offer relocation.", "lieu"),
    ("Vos prétentions salariales dépassent notre grille interne.", "salaire"),
    ("Your salary expectations are above our current budget.", "salaire"),
    ("Le poste a été pourvu en interne cette semaine.", "poste_ferme"),
    ("This position has been filled and is no longer open.", "poste_ferme"),
    ("Nous avons décidé de poursuivre avec d'autres candidats.", "autre_candidat"),
    ("We decided to move forward with other candidates.", "autre_candidat"),
    ("Votre profil ne correspond pas aux compétences attendues.", "competences"),
    ("Your skills are not a strong match for this opening.", "competences"),
])
def test_motif_par_mots_cles_fr_et_en(texte: str, attendu: str):
    motif, detail = refus.motif_par_mots_cles(texte)
    assert motif == attendu
    assert detail is not None and len(detail) <= 300


def test_motif_par_mots_cles_cas_limites():
    assert refus.motif_par_mots_cles("Unfortunately, we will not be moving forward.") == ("non_precise", None)
    assert refus.motif_par_mots_cles("") == ("non_precise", None)
    assert refus.motif_par_mots_cles(None) == ("non_precise", None)

    css = "body { font-family: Arial; } @media (max-width: 600px) { .card { color: #333; } }"
    assert refus.motif_par_mots_cles(css) == ("non_precise", None)

    # Phrase coupée par un retour à la ligne isolé au milieu de la phrase
    coupe = "Bonjour,\n\nNous avons retenu un profil plus\nexpérimenté pour ce poste.\n\nCordialement."
    motif, detail = refus.motif_par_mots_cles(coupe)
    assert motif == "experience"
    assert detail == "Nous avons retenu un profil plus expérimenté pour ce poste."

    # Ordre des règles : « candidats plus expérimentés » -> experience, pas autre_candidat
    texte_ordre = "Nous poursuivons avec d'autres candidats plus expérimentés sur ce périmètre."
    assert refus.motif_par_mots_cles(texte_ordre)[0] == "experience"

    deux_phrases = "Nous avons retenu d'autres candidats.\n\nNous recherchions un profil plus senior."
    motif2, detail2 = refus.motif_par_mots_cles(deux_phrases)
    assert motif2 == "experience" and detail2 is not None and "plus senior" in detail2


# ───────────────────────── 2. Validation de la citation IA ─────────────────────────

def test_retenir_citation_reelle_inventee_et_motif_inconnu():
    corps = "Bonjour, vos prétentions salariales dépassent notre budget annuel. Cordialement."
    motif, detail = refus.retenir("salaire", "vos prétentions salariales dépassent notre budget annuel", corps)
    assert motif == "salaire"
    assert detail == "vos prétentions salariales dépassent notre budget annuel"

    # Motif « autre » accepté si la citation figure vraiment dans le mail
    corps_autre = "Bonjour, nous privilégions une prise de poste immédiate dès lundi."
    assert refus.retenir("autre", "prise de poste immédiate dès lundi", corps_autre) == (
        "autre", "prise de poste immédiate dès lundi",
    )

    # Citation inventée par l'IA -> rejetée, repli par mots-clés
    corps_generique = "Bonjour, nous ne pourrons malheureusement pas donner suite à votre candidature."
    assert refus.retenir("experience", "Vous manquez d'expérience sur ce poste", corps_generique) == (
        "non_precise", None,
    )

    corps_ferme = "Bonjour, le poste a été pourvu en interne."
    assert refus.retenir("experience", "Citation totalement inventée", corps_ferme) == (
        "poste_ferme", "Bonjour, le poste a été pourvu en interne.",
    )

    # Motif inconnu -> repli par mots-clés
    assert refus.retenir("motif_inconnu", "le poste a été pourvu en interne", corps_ferme) == (
        "poste_ferme", "Bonjour, le poste a été pourvu en interne.",
    )
    assert not refus.citation_presente("budget", corps)


# ───────────────────────── 3. Faux refus conditionnels dans classify ─────────────────────────

def _fausse_ia_refus() -> FakeLLM:
    return FakeLLM([{
        "concerne_candidature": True,
        "categorie": "refus",
        "resume": "Candidature non retenue.",
        "action": "Relancer le recruteur",
        "motif_refus": "autre_candidat",
        "citation_motif": "fausse citation",
    }])


def test_classify_faux_refus_conditionnels_et_vrais_refus(session):
    o = _offre_envoyee(session, entreprise="Kestrel Labs")

    # 1. Accusé conditionnel à 3 semaines -> reclassé en accusé de réception
    ack_3s = Mail(
        message_id="<ack3s@kestrel.test>",
        sender="rh@kestrel.test",
        subject="Votre candidature",
        body=(
            "Nous avons bien reçu votre candidature. Sans retour de notre part sous 3 semaines, "
            "considérez que votre candidature n'est pas retenue."
        ),
    )
    r1 = inbox.classify(ack_3s, o, llm=_fausse_ia_refus())
    assert r1.categorie == "accuse_reception"
    assert r1.motif_refus is None and r1.citation_motif is None and r1.action is None
    assert r1.resume == (
        "Accusé de réception : sans nouvelles dans le délai annoncé, "
        "considérer la candidature comme non retenue."
    )

    # 2. Accusé conditionnel à 15 jours avec « malheureusement impossible de fournir un retour personnalisé »
    ack_15j = Mail(
        message_id="<ack15j@cabinet.test>",
        sender="recrutement@cabinet.test",
        subject="Accusé de réception",
        body=(
            "Nous confirmons la bonne réception de votre dossier. Sans nouvelles de notre part sous 15 jours, "
            "veuillez considérer que votre candidature n'a pas été retenue. "
            "Il nous est malheureusement impossible de fournir un retour personnalisé."
        ),
    )
    r2 = inbox.classify(ack_15j, o, llm=_fausse_ia_refus())
    assert r2.categorie == "accuse_reception"
    assert r2.motif_refus is None and r2.citation_motif is None and r2.action is None

    # 3. Vrai refus avec mention RGPD « sans réponse de votre part sous 2 ans » -> reste un refus
    refus_rgpd = Mail(
        message_id="<rgpd@kestrel.test>",
        sender="rh@kestrel.test",
        subject="Suite à votre candidature",
        body=(
            "Bonjour, nous ne sommes malheureusement pas en mesure de donner suite à votre candidature. "
            "Sans réponse de votre part sous 2 ans, vos données seront supprimées."
        ),
    )
    assert inbox.classify(refus_rgpd, o, llm=_fausse_ia_refus()).categorie == "refus"

    # 4. Vrai refus simple -> reste un refus
    refus_simple = Mail(
        message_id="<simple@kestrel.test>",
        sender="rh@kestrel.test",
        subject="Votre candidature",
        body="Bonjour, nous avons décidé de retenir un autre candidat plus expérimenté.",
    )
    assert inbox.classify(refus_simple, o, llm=_fausse_ia_refus()).categorie == "refus"


# ───────────────────────── 4. apply_reply et rétrocompatibilité ─────────────────────────

def test_apply_reply_motif_et_compatibilite(session):
    o1 = _offre_envoyee(session, entreprise="Nordia Cloud")
    m1 = Mail(
        message_id="<r1@nordia.test>",
        sender="rh@nordia.test",
        sender_name="Équipe RH",
        subject="Votre candidature",
        date=T0 + timedelta(days=2),
        body="Bonjour, nous avons choisi un candidat plus expérimenté pour ce poste.",
    )
    r1 = ReponseRecruteur(
        concerne_candidature=True,
        categorie="refus",
        resume="Candidature non retenue.",
        motif_refus="experience",
        citation_motif="nous avons choisi un candidat plus expérimenté pour ce poste",
    )
    inbox.apply_reply(session, o1, m1, r1, "fil", notify=lambda _: None)
    assert o1.status == OfferStatus.EMPLOYER_REJECTED
    assert o1.application.refus_motif == "experience"
    assert o1.application.refus_detail == "nous avons choisi un candidat plus expérimenté pour ce poste"

    # Réponse d'IA sans les nouveaux champs facultatifs : toujours valide et repli par mots-clés
    o2 = _offre_envoyee(session, entreprise="Boreal Data")
    m2 = Mail(
        message_id="<r2@boreal.test>",
        sender="rh@boreal.test",
        subject="Votre candidature",
        date=T0 + timedelta(days=1),
        body="Bonjour, le poste a été pourvu en interne.",
    )
    r2 = ReponseRecruteur.model_validate({
        "concerne_candidature": True,
        "categorie": "refus",
        "resume": "Le poste a été pourvu.",
    })
    assert r2.motif_refus is None and r2.citation_motif is None
    inbox.apply_reply(session, o2, m2, r2, "domaine", notify=lambda _: None)
    assert o2.status == OfferStatus.EMPLOYER_REJECTED
    assert o2.application.refus_motif == "poste_ferme"
    assert o2.application.refus_detail == "Bonjour, le poste a été pourvu en interne."


# ───────────────────────── 5. historique et par_motif ─────────────────────────

def test_historique_et_par_motif(session):
    # A : motif enregistré en base + après entretien + reçu à J+3
    o_a = _offre_envoyee(
        session, entreprise="Atelier Solis", statut=OfferStatus.EMPLOYER_REJECTED,
        applied_at=T0, interview_at=T0 + timedelta(days=1),
        refus_motif="salaire", refus_detail="Budget dépassé.",
    )
    session.add(InboxMessage(
        message_id="<a@solis.test>", offer_id=o_a.id, category="refus",
        received_at=T0 + timedelta(days=3), body="Texte ignoré car motif déjà enregistré.",
    ))

    # B : refus_motif vide -> repli sur le texte de l'email (sans modifier la base), reçu à J+1
    o_b = _offre_envoyee(
        session, entreprise="Brume Studio", statut=OfferStatus.EMPLOYER_REJECTED,
        applied_at=T0,
    )
    session.add(InboxMessage(
        message_id="<b@brume.test>", offer_id=o_b.id, category="refus",
        received_at=T0 + timedelta(days=1), body="Votre niveau d'anglais est insuffisant.",
    ))

    # C : note manuelle dans l'historique (pas d'email), le jour même à J+5
    o_c = _offre_envoyee(
        session, entreprise="Cime Conseil", statut=OfferStatus.EMPLOYER_REJECTED,
        applied_at=T0 + timedelta(days=5),
    )
    session.add(StatusHistory(
        offer_id=o_c.id, from_status=OfferStatus.APPLIED,
        to_status=OfferStatus.EMPLOYER_REJECTED,
        note="Feeling moyen avec la direction", at=T0 + timedelta(days=5),
    ))

    # D : note par défaut « refus de l'employeur » -> non_precise ; délai jamais négatif
    o_d = _offre_envoyee(
        session, entreprise="Delta Forge", statut=OfferStatus.EMPLOYER_REJECTED,
        applied_at=T0 + timedelta(days=4),
    )
    session.add(StatusHistory(
        offer_id=o_d.id, from_status=OfferStatus.APPLIED,
        to_status=OfferStatus.EMPLOYER_REJECTED,
        note="refus de l'employeur", at=T0 + timedelta(days=2),
    ))

    # E : aucune date -> placé à la fin
    o_e = _offre_envoyee(
        session, entreprise="Eclat Numérique", statut=OfferStatus.EMPLOYER_REJECTED,
        applied_at=T0,
    )

    # Offres hors périmètre : autres statuts, ou refus sans candidature
    _offre_envoyee(session, entreprise="Faro", statut=OfferStatus.APPLIED)
    _offre_envoyee(session, entreprise="Gala", statut=OfferStatus.INTERVIEW)
    _offre_envoyee(session, entreprise="Helios", statut=OfferStatus.REJECTED)
    session.add(Offer(
        source="manual", external_id="sans-app", url="https://exemple.test/sa",
        title="Sans app", company="Iota", description="x", content_hash="sa",
        status=OfferStatus.EMPLOYER_REJECTED,
    ))
    session.flush()

    liste = refus.historique(session)
    assert [r.offer_id for r in liste] == [o_c.id, o_a.id, o_d.id, o_b.id, o_e.id]

    par_id = {r.offer_id: r for r in liste}
    assert par_id[o_a.id].jours == 3 and par_id[o_a.id].motif == "salaire"
    assert par_id[o_a.id].detail == "Budget dépassé." and par_id[o_a.id].apres_entretien is True

    assert par_id[o_b.id].jours == 1 and par_id[o_b.id].motif == "langue"
    assert par_id[o_b.id].detail == "Votre niveau d'anglais est insuffisant."
    assert par_id[o_b.id].apres_entretien is False
    assert o_b.application.refus_motif is None          # historique() ne modifie jamais la base

    assert par_id[o_c.id].jours == 0 and par_id[o_c.id].motif == "autre"
    assert par_id[o_c.id].detail == "Feeling moyen avec la direction"

    assert par_id[o_d.id].jours == 0 and par_id[o_d.id].motif == "non_precise"
    assert par_id[o_d.id].detail is None

    assert par_id[o_e.id].le is None and par_id[o_e.id].jours is None

    # par_motif : tri par fréquence, ordre de MOTIFS à égalité, « non_precise » toujours dernier
    echantillon = [
        refus.Refus(1, "P", "E", T0, 1, "non_precise", refus.MOTIFS["non_precise"], None, False),
        refus.Refus(2, "P", "E", T0, 1, "non_precise", refus.MOTIFS["non_precise"], None, False),
        refus.Refus(3, "P", "E", T0, 1, "non_precise", refus.MOTIFS["non_precise"], None, False),
        refus.Refus(4, "P", "E", T0, 1, "competences", refus.MOTIFS["competences"], "x", False),
        refus.Refus(5, "P", "E", T0, 1, "competences", refus.MOTIFS["competences"], "x", False),
        refus.Refus(6, "P", "E", T0, 1, "experience", refus.MOTIFS["experience"], "x", False),
        refus.Refus(7, "P", "E", T0, 1, "experience", refus.MOTIFS["experience"], "x", False),
        refus.Refus(8, "P", "E", T0, 1, "salaire", refus.MOTIFS["salaire"], "x", False),
    ]
    assert refus.par_motif(echantillon) == [
        ("experience", "Expérience insuffisante", 2),
        ("competences", "Profil ou compétences", 2),
        ("salaire", "Salaire", 1),
        ("non_precise", "Motif non donné", 3),
    ]


# ───────────────────────── 6. Tableau de bord et reopen ─────────────────────────

def test_dashboard_bloc_refus_echappement_et_reopen(client_isole):
    client, local = client_isole

    # Sans refus : bloc absent de la page d'accueil
    page_vide = client.get("/")
    assert page_vide.status_code == 200
    assert 'id="refus"' not in page_vide.text
    assert '<span class="refus-titre">' not in page_vide.text

    # Crée une candidature envoyée et un refus par email contenant du HTML dangereux
    with local() as s:
        o_mail = _offre_envoyee(
            s, entreprise="Lumen Tech", poste="Chef de Projet",
            statut=OfferStatus.EMPLOYER_REJECTED, applied_at=T0,
        )
        s.add(InboxMessage(
            message_id="<xss@lumen.test>", offer_id=o_mail.id, category="refus",
            received_at=T0 + timedelta(days=3),
            body="Le poste a été pourvu <script>alert(1)</script>.",
        ))
        o_man = _offre_envoyee(
            s, entreprise="Miralis", poste="Product Owner",
            statut=OfferStatus.APPLIED, applied_at=T0,
        )
        s.commit()
        id_mail, id_man = o_mail.id, o_man.id

    # Refus manuel avec note -> remplit refus_motif et refus_detail
    r_rej = client.post(
        f"/offers/{id_man}/employer-reject",
        data={"note": "Profil plus senior retenu"},
        follow_redirects=False,
    )
    assert r_rej.status_code == 303
    with local() as s:
        a = s.get(Offer, id_man).application
        assert a.refus_motif == "experience"
        assert a.refus_detail == "Profil plus senior retenu"

    # Page / : bloc présent (replié), raisons, liens et détail échappé
    page = client.get("/").text
    assert '<details class="refus" id="refus">' in page
    assert "Historique des refus" in page
    assert "Poste pourvu ou annulé" in page
    assert "Expérience insuffisante" in page
    assert f'href="/offers/{id_mail}"' in page and f'href="/offers/{id_man}"' in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page

    # Filtre ?status=EMPLOYER_REJECTED : le bloc est ouvert
    page_ouverte = client.get("/?status=EMPLOYER_REJECTED").text
    assert '<details class="refus" id="refus" open>' in page_ouverte

    # reopen sans entretien : vide refus_motif et refus_detail
    assert client.post(f"/offers/{id_man}/reopen", follow_redirects=False).status_code == 303
    with local() as s:
        o = s.get(Offer, id_man)
        assert o.status == OfferStatus.APPLIED
        assert o.application.refus_motif is None and o.application.refus_detail is None

    # reopen après entretien : repasse à INTERVIEW et vide aussi les deux colonnes
    client.post(
        f"/offers/{id_man}/interview",
        data={"interview_at": "2027-01-15T14:00", "tz": "-60", "note": "Échange équipe"},
    )
    client.post(f"/offers/{id_man}/employer-reject", data={"note": "Autre piste retenue"})
    with local() as s:
        a = s.get(Offer, id_man).application
        assert a.refus_motif == "autre" and a.refus_detail == "Autre piste retenue"
    assert "après entretien" in client.get("/").text

    assert client.post(f"/offers/{id_man}/reopen", follow_redirects=False).status_code == 303
    with local() as s:
        o = s.get(Offer, id_man)
        assert o.status == OfferStatus.INTERVIEW
        assert o.application.refus_motif is None and o.application.refus_detail is None

    # Refus manuel sans note : ne remplit ni refus_motif ni refus_detail
    client.post(f"/offers/{id_man}/employer-reject")
    with local() as s:
        a = s.get(Offer, id_man).application
        assert a.refus_motif is None and a.refus_detail is None


@pytest.mark.parametrize("texte", [
    "Vos compétences sont remarquables. Nous ne donnerons pas suite à votre candidature.",
    "We will not be moving forward. Acme is a company based in Paris.",
    "Nous ne donnons pas suite. N'hésitez pas à déposer d'autres candidatures sur notre site.",
])
def test_formules_de_politesse_ne_sont_pas_des_raisons(texte):
    assert refus.motif_par_mots_cles(texte) == ("non_precise", None)


def test_offres_suggerees_en_fin_de_mail():
    """Un accusé suivi d'annonces (« d'autres candidats ont postulé ») reste un accusé, sans fausse raison."""
    corps = ("Nous avons bien reçu votre candidature. Sans contact de notre part dans un délai de 15 jours, veuillez "
             "considérer que votre profil n'a pas été retenu. Il nous est malheureusement impossible de répondre à "
             "chacun.\n\nD'autres candidats ont postulé\n\nResponsable des budgets médias et de la performance.")
    m = inbox.Mail(message_id="<s@ex>", sender="rh@exemple.fr", subject="Votre candidature", body=corps)
    r = inbox.ReponseRecruteur(concerne_candidature=True, categorie="refus", resume="Refus")
    assert inbox._corriger_faux_refus(m, r).categorie == "accuse_reception"
    m.body += " Après étude, votre candidature n'est pas retenue."
    assert inbox._corriger_faux_refus(m, r).categorie == "refus"
    assert refus.motif_par_mots_cles("Responsable des budgets médias.") == ("non_precise", None)
