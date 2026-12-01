"""Exigences de langue d'une offre (« English », « fluent English », « anglais courant »…) prouvées par la rubrique
Langues du profil, et écrites comme l'ATS les cherche sur le CV."""
import pytest

from app import ats
from app.pdf.render import language_name
from app.profile import get_profile
from app.schemas import Langue


def corpus(*langues):
    p = get_profile().model_copy(deep=True)
    p.langues, p.certifications = list(langues), []
    return ats.profile_corpus(p)


TOEIC_900 = Langue(langue="Anglais", niveau="TOEIC 900 (2025)")


@pytest.mark.parametrize("terme", ["English", "Anglais", "fluent English", "English fluent", "anglais courant",
                                   "anglais professionnel", "professional English", "business English",
                                   "Professional working proficiency", "TOEIC"])
def test_toeic_900_prouve_l_anglais_courant(terme):
    assert ats.proven_in_profile(terme, corpus(TOEIC_900))


@pytest.mark.parametrize("terme", ["bilingual English", "anglais bilingue", "native English", "German fluent"])
def test_pas_plus_que_le_niveau_reel(terme):
    assert not ats.proven_in_profile(terme, corpus(TOEIC_900, Langue(langue="Allemand", niveau="Niveau scolaire")))


@pytest.mark.parametrize("niveau,rang", [("TOEIC 900 (2025)", 3), ("TOEIC 960", 4), ("C1", 4), ("B2", 3),
                                         ("Langue maternelle", 5), ("Bilingue", 5), ("Niveau scolaire", 1),
                                         ("Courant", 3), ("IELTS 7.5", 4), ("", 0)])
def test_rang_du_niveau(niveau, rang):
    assert ats.language_rank(niveau) == rang


def test_francais_langue_maternelle():
    c = corpus(Langue(langue="Français", niveau="Langue maternelle"))
    assert all(ats.proven_in_profile(t, c) for t in ("French fluent", "native French", "français courant", "bilingue français"))


def test_niveau_affiche_sur_le_cv():
    assert ats.language_level_label(TOEIC_900, "fr") == "courant – TOEIC 900 (2025)"
    assert ats.language_level_label(TOEIC_900, "en") == "fluent – TOEIC 900 (2025)"
    assert ats.language_level_label(Langue(langue="Anglais", niveau="Courant"), "fr") == "Courant"     # déjà décrit
    assert ats.language_level_label(Langue(langue="Allemand", niveau="Niveau scolaire"), "fr") == "Niveau scolaire"
    assert ats.language_level_label(Langue(langue="Français", niveau="Langue maternelle"), "en") == "native"
    assert ats.language_level_label(Langue(langue="Allemand", niveau="Niveau scolaire"), "en") == "basic"


def test_nom_de_langue_traduit_sur_un_cv_en_anglais():
    assert language_name("Anglais", "en") == "English" and language_name("Français", "en") == "French"
    assert language_name("Anglais", "fr") == "Anglais" and language_name("Breton", "en") == "Breton"
