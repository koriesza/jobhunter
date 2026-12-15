"""Répondeur (questions personnalisées) + module Ashby, sur une copie locale de la structure d'un vrai
formulaire Ashby (tests/fixtures/ashby_like.html). Aucun appel réseau, aucun vrai LLM."""
import json
import re
from pathlib import Path

import pytest

from app.agents.answerer import AnswerContext, Answerer, Memory, Question, build_facts, read_values
from app.agents.executor import ApplicantData, AshbyAdapter, fill_and_wait, pick_adapter
from app.llm import LLMClient, LLMError
from app.schemas import MasterProfile

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FORM = (Path(__file__).resolve().parent / "fixtures" / "ashby_like.html").as_uri()
CFG = {"actif": True, "seuil_confiance": 70, "modele": ""}
QUESTION_RE = re.compile(r"^\[(q\d+)\] \(([^)]*)\) « (.*) »$", re.M)


def profile(**reponses) -> MasterProfile:
    raw = json.loads((ROOT / "config" / "profil_maitre.example.json").read_text(encoding="utf-8"))
    raw["reponses_types"].update(reponses)
    return MasterProfile.model_validate(raw)


class ScriptedLLM(LLMClient):
    """Répond question par question selon un dict « morceau d'intitulé » -> réponse (ou une liste d'essais)."""

    def __init__(self, *rounds: dict):
        super().__init__(model="fake", provider="fake")
        self.rounds, self.calls = list(rounds), []

    def _call(self, system, messages, schema, temperature):
        self.calls.append([dict(m) for m in messages])
        rules = self.rounds.pop(0) if len(self.rounds) > 1 else self.rounds[0]
        out = []
        for qid, _, label in QUESTION_RE.findall(messages[0]["content"]):
            rule = next((v for k, v in rules.items() if k.lower() in label.lower()), None)
            cat, rep, src, conf, check = rule or ("ouverte", None, "aucune", 0, True)
            out.append({"qid": qid, "categorie": cat, "reponse": rep, "source": src, "confiance": conf, "a_valider": check})
        return json.dumps({"reponses": out}, ensure_ascii=False)


GOOD = {
    "fluent in english": ("choix", "Yes", "langue_anglais", 95, False),
    "public office": ("fait", None, "aucune", 0, True),
    "tools": ("choix", "Make | Zapier", "profil", 80, False),
    "relocate to paris": ("fait", "No: I am based in Rennes and open to full remote.", "mobilite", 85, False),
    "salary": ("fait", "45000", "pretentions_chiffre_unique", 95, False),
    "why do you want": ("ouverte", "Your growth role matches what I have built: paid acquisition and partnerships.",
                        "profil", 75, False),
    "years of experience": ("choix", "3-5", "profil", 85, False),
    "level of english": ("choix", "English: C1-C2", "langue_anglais", 90, False),
}


@pytest.fixture
def page():
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(FORM)
        yield pg
        b.close()


def fill_base(page, tmp_path) -> tuple[AshbyAdapter, object]:
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4\n%%EOF\n")
    ad = AshbyAdapter()
    ad.defer_questions = True
    ad.open_form(page)
    data = ApplicantData(first_name="Camille", last_name="Exemple", email="camille@example.org", phone="0600000000",
                         cv_path=cv, message="Message générique.")
    return ad, ad.fill(page, data)


def answerer(tmp_path, llm, mode="dashboard", prof=None) -> Answerer:
    ctx = AnswerContext(profile=prof or profile(), company="Kerlab", title="Growth Manager", offer_source="ashby",
                        description="Kerlab recrute un Growth Manager : acquisition payante et partenariats.")
    return Answerer(ctx, llm=llm, mode=mode, memory=Memory(tmp_path / "memoire.json"), cfg=CFG)


def pressed(page, label: str) -> str:
    return page.locator(".ashby-application-form-field-entry", has_text=label).locator(
        "button[aria-pressed=true]").inner_text()


# ─────────────────────────────────────────────────────────────────────────────

def test_faits_declares():
    f = build_facts(profile(pretentions_min=30000, pretentions_max=35000, disponibilite="2026-12-24"),
                    company="Alan", offer_source="ashby")
    assert f["pretentions"] == "30 000 € à 35 000 € brut annuel"
    assert f["pretentions_chiffre_unique"] == "35000"          # défaut : le haut de la fourchette
    assert f["disponibilite"].startswith("à partir du 24/12/2026")
    assert f["permis_b"] == "Oui" and f["source_offre"] == "Site carrières de Alan"
    assert "vehicule" not in f                                  # non déclaré = jamais deviné


def test_ashby_adapter_et_bouton_envoi(page, tmp_path):
    assert isinstance(pick_adapter("https://jobs.ashbyhq.com/alan/123"), AshbyAdapter)
    ad, rep = fill_base(page, tmp_path)
    assert rep.uploaded == {"#_systemfield_resume": "cv.pdf"}  # pas dans l'encart « Autofill from resume »
    assert ad.submit_button(page).inner_text() == "Submit Application"   # pas « Upload file »
    # Sans balise <form>, seules les règles Ashby voient les questions obligatoires vides
    problems = ad.problems(page, ad.submit_button(page))
    assert "Are you fluent in English?" in problems and "Why do you want to join Kerlab?" in problems
    assert page.input_value("#u-why") == ""                      # question précise laissée au Répondeur


def test_remplissage_complet(page, tmp_path):
    ad, rep = fill_base(page, tmp_path)
    a = answerer(tmp_path, ScriptedLLM(GOOD))
    a.run(page, rep)

    assert pressed(page, "fluent in English") == "Yes"
    assert page.input_value("#u-salary") == "45000"
    assert page.locator("#u-exp option:checked").inner_text() == "3-5"
    assert page.is_checked("input[value=make]") and page.is_checked("input[value=zapier]")
    assert not page.is_checked("input[value=salesforce]")
    assert page.is_checked("#l2") and not page.is_checked("#l1")   # cases Ashby : un nom par option
    assert page.locator("#u-gender option:checked").inner_text() == "I prefer not to answer"   # sans modèle
    assert page.is_checked("input[name=u-news][value=n]")                                      # opt-in refusé
    # Fonction publique : aucun fait déclaré -> pas deviné, reste pour toi
    assert ad.problems(page, ad.submit_button(page)) == ["Have you held a public office in the last 5 years?"]
    assert any(e.startswith("Have you held a public office") for e in rep.left_for_you)
    assert "Why do you want to join Kerlab?" in rep.to_review     # réponse rédigée : à relire
    prompt = a.llm.calls[0][0]["content"]
    assert "Gender" not in prompt and "Newsletter" not in prompt  # jamais envoyées au modèle
    assert "pretentions_chiffre_unique : 45000" in prompt


def test_garde_fous_puis_correction(page, tmp_path):
    bad = dict(GOOD)
    bad["salary"] = ("fait", "52000", "pretentions_chiffre_unique", 90, False)        # chiffre inventé
    bad["years of experience"] = ("choix", "4-6", "profil", 90, False)                # option inexistante
    bad["relocate to paris"] = ("fait", "Yes", "intuition", 90, False)                # fait non déclaré
    llm = ScriptedLLM(bad, GOOD)
    _, rep = fill_base(page, tmp_path)
    answerer(tmp_path, llm).run(page, rep)
    assert len(llm.calls) == 2
    feedback = llm.calls[1][-1]["content"]
    assert "52000" in feedback and "'4-6'" in feedback and "intuition" in feedback
    assert page.input_value("#u-salary") == "45000"


def test_reponse_toujours_fautive_ecartee_seule(page, tmp_path):
    stubborn = dict(GOOD)
    stubborn["salary"] = ("fait", "99000", "pretentions_chiffre_unique", 90, False)
    llm = ScriptedLLM(stubborn)
    _, rep = fill_base(page, tmp_path)
    answerer(tmp_path, llm).run(page, rep)
    assert len(llm.calls) == 3                                    # tous les essais utilisés
    assert page.input_value("#u-salary") == ""                    # la fautive est écartée…
    assert pressed(page, "fluent in English") == "Yes"            # …les autres réponses sont gardées
    assert any(e.startswith("What are your salary") and "garde-fous" in e for e in rep.left_for_you)


def test_modele_indisponible_rien_ne_casse(page, tmp_path):
    class Down(LLMClient):
        def __init__(self):
            super().__init__(model="fake", provider="fake")

        def _call(self, *a):
            raise LLMError("503")

    _, rep = fill_base(page, tmp_path)
    answerer(tmp_path, Down()).run(page, rep)
    assert page.is_checked("input[name=u-news][value=n]")          # les règles sans modèle passent quand même
    assert any("modèle indisponible" in e for e in rep.left_for_you)


def test_pilote_auto_seuil_de_confiance(page, tmp_path):
    unsure = dict(GOOD)
    unsure["why do you want"] = ("ouverte", "I like growth.", "profil", 40, False)
    ad, rep = fill_base(page, tmp_path)
    answerer(tmp_path, ScriptedLLM(unsure), mode="auto").run(page, rep)
    assert page.input_value("#u-why") == ""                       # pas saisie : la candidature reste pour toi
    assert "Why do you want to join Kerlab?" in ad.problems(page, ad.submit_button(page))


def test_apprend_de_tes_corrections(tmp_path):
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(FORM)
        _, rep = fill_base(pg, tmp_path)
        a = answerer(tmp_path, ScriptedLLM(GOOD))
        a.run(pg, rep)
        pg.fill("#u-why", "Kerlab builds the CRM automations I used to build by hand.")   # tu corriges
        pg.locator(".ashby-application-form-field-entry", has_text="public office").locator(
            "button", has_text="No").click()                                               # tu complètes
        assert a.remember(read_values(pg), human=True) >= 6

        mem = json.loads((tmp_path / "memoire.json").read_text(encoding="utf-8"))["entrees"]
        orig = {e["question"]: e["origine"] for e in mem}
        assert orig["Why do you want to join Kerlab?"] == "corrigee"
        assert orig["Have you held a public office in the last 5 years?"] == "toi"
        assert orig["What are your salary expectations annually?"] == "validee"
        assert "Gender" not in orig                                   # rien de sensible n'est gardé

        # Candidature suivante : ce que tu as tranché est repris tel quel, sans repasser par le modèle
        pg.goto(FORM)
        _, rep2 = fill_base(pg, tmp_path)
        llm2 = ScriptedLLM(GOOD)
        a2 = answerer(tmp_path, llm2)
        a2.run(pg, rep2)
        assert pressed(pg, "public office") == "No"
        prompt = llm2.calls[0][0]["content"]
        assert "« Have you held a public office" not in prompt and "« What are your salary" not in prompt
        # La question ouverte repasse par le modèle, avec ta version corrigée en exemple de style
        assert "« Why do you want to join Kerlab? »" in prompt and "CRM automations I used to build" in prompt
        b.close()


def test_envoi_auto_de_bout_en_bout(tmp_path):
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4\n%%EOF\n")
    prof = profile(autres={"Have you held a public office in the last 5 years?": "No"})
    rules = dict(GOOD)
    rules["public office"] = ("fait", "No", "autre:Have you held a public office in the last 5 years?", 95, False)
    a = answerer(tmp_path, ScriptedLLM(rules), mode="auto", prof=prof)
    data = ApplicantData(first_name="Camille", last_name="Exemple", email="camille@example.org", cv_path=cv)
    outcome, report, shot = fill_and_wait(FORM, data, ats_type="ashby", mode="auto", headless=True,
                                          screenshot_dir=tmp_path, user_data_dir=tmp_path / "browser", answerer=a)
    assert outcome == "submitted" and report.confirmed is True
    assert report.answered["What are your salary expectations annually?"] == "45000"
    assert report.remembered >= 7
    mem = json.loads((tmp_path / "memoire.json").read_text(encoding="utf-8"))["entrees"]
    assert {e["origine"] for e in mem} == {"auto"}      # envoyé sans relecture : jamais repris tel quel ensuite


def test_case_unique_coche_et_decoche(page, tmp_path):
    page.set_content("""
      <form>
        <label><input id="c1" type="checkbox" data-jhq="q1" checked> Pré-cochée Non</label>
        <label><input id="c2" type="checkbox" data-jhq="q2"> Décochée Non</label>
        <label><input id="c3" type="checkbox" data-jhq="q3"> Décochée Oui</label>
        <label><input id="c4" type="checkbox" data-jhq="q4" checked> Pré-cochée Oui</label>
      </form>
      <script>
        window.__clicks = {c1: 0, c2: 0, c3: 0, c4: 0};
        for (const id of Object.keys(window.__clicks)) {
          document.getElementById(id).addEventListener('click', () => { window.__clicks[id] += 1; });
        }
      </script>
    """)
    a = answerer(tmp_path, ScriptedLLM({}))
    assert a._apply(page, Question(qid="q1", kind="checkbox", label="Pré-cochée Non"), "Non") is True
    assert a._apply(page, Question(qid="q2", kind="checkbox", label="Décochée Non"), "Non") is True
    assert a._apply(page, Question(qid="q3", kind="checkbox", label="Décochée Oui"), "Oui") is True
    assert a._apply(page, Question(qid="q4", kind="checkbox", label="Pré-cochée Oui"), "Oui") is True

    assert not page.is_checked("#c1")
    assert not page.is_checked("#c2")
    assert page.is_checked("#c3")
    assert page.is_checked("#c4")
    assert page.evaluate("() => window.__clicks") == {"c1": 1, "c2": 0, "c3": 1, "c4": 0}
