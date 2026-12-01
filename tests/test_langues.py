"""« English » exigé par une offre : prouvé par la rubrique Langues du profil, écrit « English » sur un CV en anglais."""
from app import ats
from app.pdf.render import language_name
from app.profile import get_profile
from app.schemas import Langue


def test_langue_du_profil_prouve_english():
    p = get_profile().model_copy(deep=True)
    p.langues = [Langue(langue="Anglais", niveau="TOEIC 900 (2025)")]
    corpus = ats.profile_corpus(p)
    assert ats.proven_in_profile("English", corpus) and ats.proven_in_profile("anglais", corpus)
    p.langues = []
    p.certifications = []
    assert not ats.proven_in_profile("English", ats.profile_corpus(p))


def test_nom_de_langue_traduit_sur_un_cv_en_anglais():
    assert language_name("Anglais", "en") == "English" and language_name("Français", "en") == "French"
    assert language_name("Anglais", "fr") == "Anglais" and language_name("Breton", "en") == "Breton"
