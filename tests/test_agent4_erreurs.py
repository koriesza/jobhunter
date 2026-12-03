"""Erreurs réelles du remplissage des formulaires (Agent 4), revues le 3 décembre 2026 :
  - Mistral en panne passagère (HTTP 520 de Cloudflare) : aucune nouvelle tentative, 7 questions laissées
    vides chez Alan, et une page HTML recopiée dans la notification ;
  - questions simples (droit de travailler, langues, « comment avez-vous connu l'offre ») laissées vides
    alors que la réponse est dans le profil ;
  - offres Jooble / Himalayas / LinkedIn toujours « à envoyer toi-même », même quand l'employeur publie la
    même offre sur un ATS que l'Agent 4 sait remplir.
Aucun appel réseau, aucun vrai LLM."""
import json
from pathlib import Path

import httpx
import pytest

from app import llm as llm_mod
from app.agents import ats_boards, autopilot, enrich
from app.agents.answerer import Question, build_facts, profile_rule, unavailable_reason
from app.config import get_settings
from app.db import SessionLocal
from app.llm import LLMClient, LLMError, error_detail, transient
from app.models import Offer, OfferStatus
from app.schemas import MasterProfile
from tests.test_autopilot import CFG, MARDI_10H, _offer

ROOT = Path(__file__).resolve().parent.parent
CLOUDFLARE_520 = ("<!DOCTYPE html>\n<!--[if lt IE 7]> <html class=\"no-js ie6 oldie\" lang=\"en-US\"> <![endif]-->\n"
                  "<head><title>mistral.ai | 520: Web server is returning an unknown error</title></head><body>…</body>")


def _http_error(code: int, body: str = CLOUDFLARE_520) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://api.mistral.ai/v1/chat/completions")
    return httpx.HTTPStatusError(str(code), request=req, response=httpx.Response(code, text=body, request=req))


class Flaky(LLMClient):
    """Erreurs HTTP successives, puis « ok » ; avec `down_model`, ce modèle-là reste en panne."""

    def __init__(self, codes: list[int], down_model: str = "", **kw):
        super().__init__(model="principal", provider="fake", **kw)
        self.codes, self.down_model, self.calls = list(codes), down_model, []

    def _call(self, *a):
        self.calls.append(self.model)
        if self.model == self.down_model or self.codes:
            raise _http_error(self.codes.pop(0) if self.codes else 520)
        return "ok"


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)


# ───────────── 1. Panne passagère du modèle ─────────────

def test_erreurs_passageres():
    assert all(transient(c) for c in (429, 500, 502, 503, 520, 522, 524, 529))
    assert not any(transient(c) for c in (400, 401, 403, 404, 422))


def test_page_html_resumee_par_son_titre():
    assert error_detail(CLOUDFLARE_520) == "page d'erreur du service (mistral.ai | 520: Web server is returning an unknown error)"
    assert error_detail('{"message": "quota"}') == '{"message": "quota"}'


def test_520_reessaye_puis_reussit(no_sleep):
    c = Flaky([520, 522])
    assert c._call_with_backoff("s", [], None, 0) == "ok" and len(c.calls) == 3


def test_520_persistant_message_lisible(no_sleep):
    c = Flaky([520] * 10)
    with pytest.raises(LLMError) as e:
        c._call_with_backoff("s", [], None, 0)
    assert "HTTP 520" in str(e.value) and "<" not in str(e.value) and "DOCTYPE" not in str(e.value)


def test_520_bascule_sur_le_modele_de_secours(no_sleep):
    c = Flaky([], down_model="principal", settings=get_settings().model_copy(update={"llm_fallback_model": "secours"}))
    assert c._call_with_backoff("s", [], None, 0) == "ok"
    assert c.calls[-1] == "secours"


def test_erreur_definitive_pas_de_nouvel_essai(no_sleep):
    c = Flaky([401])
    with pytest.raises(LLMError):
        c._call_with_backoff("s", [], None, 0)
    assert len(c.calls) == 1


def test_raison_lisible_dans_la_notification():
    r = unavailable_reason(LLMError(f"mistral HTTP 520 : {error_detail(CLOUDFLARE_520)}"))
    assert r == "modèle indisponible (mistral, erreur 520 : panne passagère, réessaie plus tard)"
    assert unavailable_reason(LLMError("mistral injoignable : ReadTimeout")) == "modèle indisponible (mistral injoignable : ReadTimeout)"


# ───────────── 2. Questions simples réglées par le profil ─────────────

def profile(langues=None, **reponses) -> MasterProfile:
    raw = json.loads((ROOT / "config" / "profil_maitre.example.json").read_text(encoding="utf-8"))
    raw["reponses_types"].update(reponses)
    if langues is not None:
        raw["langues"] = [{"langue": l, "niveau": n} for l, n in langues]
    return MasterProfile.model_validate(raw)


ME = profile(langues=[("Français", "Langue maternelle"), ("Anglais", "TOEIC 900 (2025)"), ("Allemand", "Niveau scolaire")],
             autorisation_travail_france=True)


def ask(label: str, options=("Yes", "No"), kind: str = "buttons", prof: MasterProfile = ME, source: str = "ashby"):
    q = Question(qid="q1", kind=kind, label=label, options=list(options))
    done = profile_rule(q, prof, build_facts(prof, "Alan", source))
    return q.proposed if done else None


@pytest.mark.parametrize("label, expected", [
    # les questions du vrai formulaire Alan (offre 68)
    ("Are you legally able to work from France, Belgium or Spain for any employer?", "Yes"),
    ("Are you fluent in English?", "Yes"),
    ("Do you've at least intermediate level in French?", "Yes"),
    # autres formulations
    ("Will you now or in the future require visa sponsorship to work in France?", "No"),
    ("Do you speak German fluently?", "No"),                     # niveau scolaire : réponse honnête
    ("Do you have at least basic German?", "Yes"),
    # pas de réponse sûre : laissé au modèle
    ("Are you authorized to work in the United States?", None),  # pays non couvert par le profil
    ("Do you speak Italian?", None),                             # langue absente du profil
    ("How many years of experience do you have in Growth Marketing?", None),
])
def test_questions_oui_non(label, expected):
    assert ask(label) == expected


def test_reponses_en_francais():
    assert ask("Parlez-vous anglais couramment ?", ("Oui", "Non"), kind="select") == "Oui"
    assert ask("Êtes-vous autorisé(e) à travailler en France ?", ("Oui", "Non"), kind="radio") == "Oui"


def test_autorisation_inconnue_ou_refusee():
    assert ask("Are you legally authorized to work in France?", prof=profile(autorisation_travail_france=None)) is None
    sans = profile(autorisation_travail_france=False)
    assert ask("Are you legally authorized to work in France?", prof=sans) == "No"
    assert ask("Will you require visa sponsorship to work in France?", prof=sans) is None   # dépend du cas : pour toi


def test_comment_avez_vous_connu_l_offre():
    opts = ["LinkedIn", "Alan Careers Page", "Employee Recommendation", "Company Blog", "Other"]
    assert ask("How did you hear about opportunities at Alan?", opts, kind="radio") == "Alan Careers Page"
    assert ask("How did you hear about this job?", opts, kind="radio", source="linkedin") == "LinkedIn"
    assert ask("Comment avez-vous connu cette offre ?", [], kind="text", source="wttj") == "Welcome to the Jungle"
    assert ask("How did you hear about us?", ["Friend", "Other"], kind="radio") is None      # pas d'option sûre
    # source inconnue (Jooble…) : peu importe, une option neutre plutôt que rien
    assert ask("How did you hear about us?", opts, kind="radio", source="jooble") == "Alan Careers Page"
    assert ask("How did you hear about us?", ["Employee Recommendation", "LinkedIn", "Other"], kind="radio",
               source="jooble") == "LinkedIn"
    assert ask("Comment avez-vous connu cette offre ?", ["Cooptation", "Salon", "Autre"], kind="select",
               source="jooble") == "Salon"
    assert ask("Comment as-tu connu l'offre ?", [], kind="text", source="jooble") == "Site carrières de l'entreprise"


def test_reponse_du_profil_saisie_meme_en_pilote_auto(tmp_path):
    from app.agents.answerer import AnswerContext, Answerer, Memory
    a = Answerer(AnswerContext(profile=ME, company="Alan", offer_source="ashby"), llm=object(), mode="auto",
                 memory=Memory(tmp_path / "m.json"), cfg={"actif": True, "seuil_confiance": 70, "modele": ""})
    q = Question(qid="q1", kind="buttons", label="Are you fluent in English?", options=["Yes", "No"])
    assert profile_rule(q, ME, a.facts) and a._should_fill(q)
    a.questions = [q]
    q.filled = True

    class R:
        left_for_you: list = []
    a._update_report(R)
    assert R.to_review == []          # réponse tirée du profil : rien à relire


# ───────────── 3. Formulaire de l'employeur au lieu de l'agrégateur ─────────────

JOB = dict(id="v1", title="Growth Manager", url="https://jobs.ashbyhq.com/voodoo/93fa", apply_url="https://jobs.ashbyhq.com/voodoo/93fa/application",
           location="Paris, France", description="Annonce complète. " * 30)


@pytest.fixture
def ats(monkeypatch):
    state = {"board": ats_boards.Board("ashby", "voodoo", "Voodoo", [JOB]), "detect": {"ats": "ashby", "slug": "voodoo"}}
    monkeypatch.setattr(ats_boards, "detect", lambda name, cache=None: state["detect"])
    monkeypatch.setattr(ats_boards, "fetch_board", lambda a, s, want=None: state["board"])
    return state


def test_direct_apply_trouve_le_formulaire(ats):
    o = Offer(source="jooble", title="Growth Manager", company="Voodoo", location="Paris", url="https://fr.jooble.org/desc/1")
    assert enrich.direct_apply(o) == {"apply_url": "https://jobs.ashbyhq.com/voodoo/93fa/application", "ats_type": "ashby"}
    ats["board"] = ats_boards.Board("ashby", "voodoo", "Voodoo", [dict(JOB, title="Data Engineer")])
    assert enrich.direct_apply(o) is None               # autre poste : on ne devine pas
    ats["detect"] = None
    assert enrich.direct_apply(o) is None


JOOBLE = "https://fr.jooble.org/desc/-3606209280299440634"   # comme en base : url seule, pas de apply_url


@pytest.fixture
def profil_ok(monkeypatch):
    import app.config as appconfig
    monkeypatch.setattr(autopilot, "profile_is_example", lambda: False)
    monkeypatch.setattr(autopilot, "config", lambda: CFG)
    monkeypatch.setattr(appconfig, "load_profil_raw",
                        lambda: {"identite": {"prenom": "Alex", "nom": "Martin", "email": "alex@gmail.com"}})


def test_approuver_offre_jooble_passe_par_le_formulaire_de_l_employeur(monkeypatch, profil_ok):
    monkeypatch.setattr(autopilot, "find_direct_form",
                        lambda o: {"apply_url": "https://jobs.ashbyhq.com/voodoo/93fa/application", "ats_type": "ashby"})
    sent = []
    monkeypatch.setattr(autopilot, "send_one", lambda db, o, c, notify=None: sent.append(o.apply_url) or "blocked")
    oid = _offer(contact_email=None, url=JOOBLE, apply_url=None, ats_type=None)
    s = SessionLocal()
    o = s.get(Offer, oid)
    o.set_status(OfferStatus.APPROVED, "test")
    assert autopilot.send_after_approval(s, o, notify=lambda m: None) == "blocked"
    assert sent == ["https://jobs.ashbyhq.com/voodoo/93fa/application"]
    assert o.ats_type == "ashby" and o.application.channel == "formulaire" and o.url == JOOBLE
    s.close()


def test_pilote_auto_offre_jooble_programmee_en_formulaire(monkeypatch, profil_ok):
    monkeypatch.setattr(autopilot, "find_direct_form",
                        lambda o: {"apply_url": "https://assoconnect.teamtailor.com/jobs/7411064", "ats_type": "teamtailor"})
    oid = _offer(contact_email=None, url=JOOBLE, apply_url=None, ats_type=None)
    s = SessionLocal()
    assert autopilot.maybe_auto_approve(s, s.get(Offer, oid), CFG, MARDI_10H) == "formulaire"
    assert s.get(Offer, oid).apply_url == "https://assoconnect.teamtailor.com/jobs/7411064"
    s.close()


@pytest.mark.parametrize("found", [None, {"apply_url": "https://x.wd3.myworkdayjobs.com/job/1", "ats_type": "workday"}])
def test_sans_formulaire_utilisable_reste_manuelle(monkeypatch, profil_ok, found):
    monkeypatch.setattr(autopilot, "find_direct_form", lambda o: found)
    oid = _offer(contact_email=None, url=JOOBLE, apply_url=None, ats_type=None)
    s = SessionLocal()
    assert autopilot.maybe_auto_approve(s, s.get(Offer, oid), CFG, MARDI_10H) == "manuel"
    assert s.get(Offer, oid).apply_url is None
    s.close()


def test_page_carrieres_en_panne_reste_manuelle(monkeypatch, profil_ok):
    def boom(o):
        raise httpx.ConnectError("hors ligne")
    monkeypatch.setattr(autopilot, "find_direct_form", boom)
    oid = _offer(contact_email=None, url=JOOBLE, apply_url=None, ats_type=None)
    s = SessionLocal()
    assert autopilot.maybe_auto_approve(s, s.get(Offer, oid), CFG, MARDI_10H) == "manuel"
    s.close()


# ───────────── 4. Retour sur le formulaire Alan rempli (prénom, entreprise, attente) ─────────────

from app.agents.executor import TEXT_PATTERNS, AshbyAdapter, ApplicantData, _match, name_key  # noqa: E402
from app.profile import current_employer  # noqa: E402


@pytest.mark.parametrize("label, key", [
    ("First name", "first_name"), ("Prénom", "first_name"), ("Name", "full_name"), ("Full name", "full_name"),
    ("Nom et prénom", "full_name"), ("Nom complet", "full_name"), ("Last name", "last_name"), ("", "full_name"),
])
def test_champ_nom_renomme_par_l_entreprise(label, key):
    assert name_key(label) == key


@pytest.mark.parametrize("label, key", [
    ("Current or last company", "current_company"), ("Most recent employer", "current_company"),
    ("Dernier employeur", "current_company"), ("Current company", "current_company"),
    ("Last name", "last_name"), ("Company you want to join", None),
])
def test_champ_entreprise_actuelle_ou_derniere(label, key):
    assert _match(label, TEXT_PATTERNS) == key


def _exp(i, entreprise, debut, fin):
    return {"id": f"e{i}", "poste": "Poste", "entreprise": entreprise, "debut": debut, "fin": fin, "realisations": []}


def test_entreprise_actuelle_sans_les_projets_personnels():
    raw = json.loads((ROOT / "config" / "profil_maitre.example.json").read_text(encoding="utf-8"))
    raw["experiences"] = [_exp(1, "Projets personnels", "2026-11", None), _exp(2, "RIVRS", "2026-10", "2026-11"),
                          _exp(3, "Nybble Security", "2024-01", "2025-09")]
    p = MasterProfile.model_validate(raw)
    assert current_employer(p) == "RIVRS"
    assert build_facts(p)["entreprise_actuelle_ou_derniere"] == "RIVRS"
    raw["experiences"].append(_exp(4, "Kerlab", "2026-12", None))          # vrai poste en cours : il gagne
    assert current_employer(MasterProfile.model_validate(raw)) == "Kerlab"


ALAN_NAME = """<div class="ashby-application-form-field-entry">
  <label class="ashby-application-form-question-title _required_x" for="_systemfield_name">First name</label>
  <input id="_systemfield_name" required></div>
<div class="ashby-application-form-field-entry">
  <label class="ashby-application-form-question-title _required_x" for="ln">Last name</label>
  <input id="ln" required></div>
<div class="ashby-application-form-field-entry">
  <label class="ashby-application-form-question-title _required_x" for="co">Current or last company</label>
  <input id="co" required></div>
<button class="ashby-application-form-submit-button">Submit</button>"""


def test_formulaire_alan_prenom_nom_entreprise():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        pg.set_content(ALAN_NAME)
        AshbyAdapter().fill(pg, ApplicantData(first_name="Corentin", last_name="Rosnarho", email="c@example.org",
                                              current_company="RIVRS"))
        assert pg.input_value("#_systemfield_name") == "Corentin"
        assert pg.input_value("#ln") == "Rosnarho"
        assert pg.input_value("#co") == "RIVRS"
        b.close()


def test_reponses_sures_saisies_meme_si_le_modele_tombe(tmp_path):
    """Formulaire de type Ashby : « fluent in English » réglé par le profil, avant (et sans) le modèle."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    from tests.test_answerer import FORM, answerer, fill_base, pressed

    class Down(LLMClient):
        def __init__(self):
            super().__init__(model="fake", provider="fake")

        def _call(self, *a):
            raise LLMError("mistral HTTP 520 : page d'erreur du service")

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        pg.goto(FORM)
        _, rep = fill_base(pg, tmp_path)
        answerer(tmp_path, Down()).run(pg, rep)
        assert pressed(pg, "fluent in English") == "Yes"
        assert any("erreur 520 : panne passagère" in e for e in rep.left_for_you)
        b.close()


# ───────────── 5. Envoi cliqué par toi : confirmation et fiche à jour ─────────────

from app.agents.executor import BANNER_JS, confirm_phrases, submitted_log, wait_confirmation  # noqa: E402


def test_confirmation_attendue_apres_le_clic():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        # formulaire qui contient déjà « Merci » + bandeau JobHunter qui cite une question « Thank you… »
        pg.set_content("<p>Merci de joindre ton CV.</p><button>Submit</button>")
        pg.evaluate(BANNER_JS, ["À relire : Thank you for applying, anything to add?"])
        before = frozenset(confirm_phrases(pg))
        assert wait_confirmation(pg, before, timeout_ms=1500, step_ms=500) is False   # rien de nouveau : pas confirmé
        # l'ATS répond 2 s après le clic (bouton qui tourne, puis page « merci »)
        pg.evaluate("() => setTimeout(() => { document.body.innerHTML = "
                    "'<h1>Thank you for applying!</h1><p>Your application was successfully submitted.</p>'; }, 1500)")
        assert wait_confirmation(pg, before, timeout_ms=8000, step_ms=500) is True
        b.close()


def test_message_de_la_fiche_apres_envoi():
    assert "confirmation du site vue" in submitted_log(True)
    for doubt in (False, None):
        assert "Vérifie l'email d'accusé de réception" in submitted_log(doubt)
        assert "Non envoyée" not in submitted_log(doubt)
