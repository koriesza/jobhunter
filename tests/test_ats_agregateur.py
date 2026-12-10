"""Source agrégateur ATS (job-board-aggregator sur GitHub) : filtres, complément et état, sans réseau."""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agents import ats_agregateur, ats_boards, dedup, sourcer
from app.config import get_settings

C = {"postes_cibles": ["Chef de projet marketing"]}
NOW = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
DEPUIS = NOW - timedelta(days=3)


def _gz(jobs: list[dict]) -> bytes:
    return gzip.compress(json.dumps(jobs).encode("utf-8"))


def _job(**over) -> dict:
    return {
        "title": "Chef de projet marketing",
        "company": "Acme",
        "location": "Paris, France",
        "url": "https://join.com/companies/acme/42",
        "ats": "Join",
        "remote": False,
        "first_seen": "2026-12-09T12:00:00Z",
        "is_recruiter": False,
    } | over


@pytest.fixture(autouse=True)
def _isoler(monkeypatch):
    """Neutralise la pause réseau et repart d'un état vide à chaque test."""
    monkeypatch.setattr(sourcer, "polite_pause", lambda *a, **k: None)
    etat = get_settings().data_dir / ats_agregateur.ETAT
    etat.unlink(missing_ok=True)
    yield
    etat.unlink(missing_ok=True)


# 1. en_france
def test_en_france():
    assert ats_agregateur.en_france({"location": "Paris, France"}) is True
    assert ats_agregateur.en_france({"location": "Lyon"}) is True
    assert ats_agregateur.en_france({"location": "Brussels, Belgium"}) is False
    assert ats_agregateur.en_france({"location": "Southlake, TX"}) is False
    assert ats_agregateur.en_france({"location": "Not specified", "coords": [48.85, 2.35]}) is True
    assert ats_agregateur.en_france({"location": "Brussels", "coords": [50.85, 4.35]}) is False
    assert ats_agregateur.en_france({"location": "Medan", "coords": [48.9554, 1.9949]}) is False
    assert ats_agregateur.en_france({"location": "Dardilly, Auvergne-Rhône-Alpes", "coords": [45.81, 4.75]}) is True


# 2. teletravail_europe
def test_teletravail_europe():
    assert ats_agregateur.teletravail_europe({"location": "Remote, EMEA"}) is True
    assert ats_agregateur.teletravail_europe({"location": "Remote (Global)"}) is True
    assert ats_agregateur.teletravail_europe({"location": "Remote - Europe"}) is True
    assert ats_agregateur.teletravail_europe({"location": "Remote", "remote": True}) is False
    assert ats_agregateur.teletravail_europe({"location": "Remote Germany"}) is False
    assert ats_agregateur.teletravail_europe({"location": "Remote, Spain"}) is False
    assert ats_agregateur.teletravail_europe({"location": "US, Remote"}) is False


# 3. retenir
def test_retenir():
    assert ats_agregateur.retenir(_job(), C, {}, DEPUIS) is True
    assert ats_agregateur.retenir(_job(title="Senior Backend Engineer"), C, {}, DEPUIS) is False
    assert ats_agregateur.retenir(_job(is_recruiter=True), C, {}, DEPUIS) is False
    assert ats_agregateur.retenir(_job(first_seen="2026-12-01T00:00:00Z"), C, {}, DEPUIS) is False
    assert ats_agregateur.retenir(_job(first_seen="date-invalide"), C, {}, DEPUIS) is False
    assert ats_agregateur.retenir(_job(company="Acme SAS"), C, {"entreprises_exclues": ["acme sas"]}, DEPUIS) is False
    assert ats_agregateur.retenir(_job(company="Jobgether"), C, {}, DEPUIS) is False


# 4. external_id
def test_external_id():
    assert ats_agregateur.external_id(
        {"url": "https://job-boards.greenhouse.io/acme/jobs/123", "ats": "Greenhouse"}
    ) == "acme:123"
    assert ats_agregateur.external_id(
        {"url": "https://jobs.lever.co/qonto/a1b2c3d4-5678", "ats": "Lever"}
    ) == "qonto:a1b2c3d4-5678"
    assert ats_agregateur.external_id(
        {"url": "https://jobs.ashbyhq.com/alan/uuid-999", "ats": "Ashby"}
    ) == "alan:uuid-999"
    assert ats_agregateur.external_id(
        {"url": "https://acme.wd3.myworkdayjobs.com/fr-FR/External/job/Paris/Chef_R1?utm=1#haut", "ats": "Workday"}
    ) == "https://acme.wd3.myworkdayjobs.com/fr-FR/External/job/Paris/Chef_R1"


# 5. _workday_api
def test_workday_api():
    assert ats_agregateur._workday_api(
        "https://acme.wd3.myworkdayjobs.com/fr-FR/External/job/Paris/Chef-de-projet_R123"
    ) == "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External/job/Paris/Chef-de-projet_R123"
    assert ats_agregateur._workday_api(
        "https://acme.wd5.myworkdayjobs.com/Careers/job/Lyon/Chef_456"
    ) == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/job/Lyon/Chef_456"
    assert ats_agregateur._workday_api("https://jobs.lever.co/acme/123") is None


# 6. completer Greenhouse
def test_completer_greenhouse():
    calls = []
    board = ats_boards.Board(
        ats="greenhouse",
        slug="acme",
        company_name="Acme Corp",
        jobs=[
            {
                "id": 123,
                "title": "Chef de projet marketing",
                "url": "https://job-boards.greenhouse.io/acme/jobs/123",
                "apply_url": "https://job-boards.greenhouse.io/acme/jobs/123",
                "location": "Paris",
                "description": "Annonce complète 1",
            },
            {
                "id": 456,
                "title": "Chef de projet marketing digital",
                "url": "https://job-boards.greenhouse.io/acme/jobs/456",
                "apply_url": "https://job-boards.greenhouse.io/acme/jobs/456",
                "location": "Lyon",
                "description": "Annonce complète 2",
            },
        ],
    )

    def fake_fetch(ats, slug, want=lambda t: True):
        calls.append((ats, slug))
        return board

    boards: dict = {}
    j1 = _job(ats="Greenhouse", company="Acme France", url="https://job-boards.greenhouse.io/acme/jobs/123")
    j2 = _job(ats="Greenhouse", company="Acme France", url="https://job-boards.greenhouse.io/acme/jobs/456")
    j_absent = _job(ats="Greenhouse", company="Acme France", url="https://job-boards.greenhouse.io/acme/jobs/999")

    f1 = ats_agregateur.completer(j1, C, boards, fetch_board=fake_fetch)
    assert f1 is not None
    assert f1["source"] == "greenhouse"
    assert f1["external_id"] == "acme:123"
    assert f1["company"] == "Acme Corp"
    assert f1["description"] == "Annonce complète 1"

    f2 = ats_agregateur.completer(j2, C, boards, fetch_board=fake_fetch)
    assert f2 is not None and f2["external_id"] == "acme:456"
    assert len(calls) == 1

    assert ats_agregateur.completer(j_absent, C, boards, fetch_board=fake_fetch) is None
    assert len(calls) == 1

    # Board sans company_name : slug seul -> titre ; nom distinct de l'agrégateur -> conservé
    board_sans_nom = ats_boards.Board(ats="greenhouse", slug="acme", company_name=None, jobs=board.jobs)
    j_slug = _job(ats="Greenhouse", company="acme", url="https://job-boards.greenhouse.io/acme/jobs/123")
    f_slug = ats_agregateur.completer(j_slug, C, {}, fetch_board=lambda a, s, want=None: board_sans_nom)
    assert f_slug is not None and f_slug["company"] == "Acme"

    f_agg = ats_agregateur.completer(j1, C, {}, fetch_board=lambda a, s, want=None: board_sans_nom)
    assert f_agg is not None and f_agg["company"] == "Acme France"


# 7. completer Workday
def test_completer_workday():
    j = _job(
        ats="Workday",
        company="AB InBev",
        url="https://abinbev.wd1.myworkdayjobs.com/fr-FR/External/job/Paris/Chef_R1",
    )
    payload = {
        "jobPostingInfo": {
            "title": "Chef de projet marketing H/F",
            "jobDescription": "<p>Vous pilotez nos campagnes.</p><ul><li>Acquisition</li></ul>",
            "location": "Paris, France",
            "externalUrl": "https://abinbev.wd1.myworkdayjobs.com/fr-FR/External/job/Paris/Chef_R1",
            "timeType": "Full time",
        },
        "hiringOrganization": {"name": "FR11 AB InBev France"},
    }

    f = ats_agregateur.completer(j, C, {}, get_json=lambda u: payload)
    assert f is not None
    assert f["source"] == "workday" and f["ats_type"] == "workday"
    assert f["company"] == "AB InBev"
    assert f["contract_type"] == "Full time"
    assert "Vous pilotez nos campagnes." in f["description"]
    assert "- Acquisition" in f["description"]
    assert "<p>" not in f["description"]
    assert f["external_id"] == ats_agregateur.external_id(j)

    # JSON incomplet -> offre partielle marquée
    f_part = ats_agregateur.completer(j, C, {}, get_json=lambda u: {"jobPostingInfo": {"title": "Incomplet"}})
    assert f_part is not None
    assert f_part["source"] == "workday"
    assert f_part["description"].startswith(dedup.PARTIAL_MARK)


# 8. completer Join
def test_completer_join():
    j = _job(ats="Join", url="https://join.com/companies/acme/99", company="Acme", location="Paris, France")
    f = ats_agregateur.completer(j, C, {})
    assert f is not None
    assert f["source"] == "join" and f["ats_type"] == "join"
    assert f["description"].startswith(dedup.PARTIAL_MARK)
    # Télétravail à l'étranger sans annonce complète : écarté
    distant = _job(ats="Join", url="https://join.com/companies/acme/98", location="Berlin, Germany (remote)", remote=True)
    assert ats_agregateur.completer(distant, C, {}) is None


# 9. Télétravail hors de France avec exigence de résidence aux États-Unis -> None
def test_teletravail_hors_france_restriction_us():
    j = _job(
        ats="Workday",
        location="Remote, EMEA",
        remote=True,
        url="https://acme.wd3.myworkdayjobs.com/External/job/Remote/Chef_R9",
    )
    payload = {
        "jobPostingInfo": {
            "title": "Chef de projet marketing",
            "jobDescription": "<p>You must be based in the United States to apply for this position.</p>",
            "location": "Remote, EMEA",
            "externalUrl": j["url"],
            "timeType": "Full time",
        }
    }
    assert ats_agregateur.completer(j, C, {}, get_json=lambda u: payload) is None


# 10a. from_ats_agregateur : manifeste inchangé -> rien n'est produit et get_bytes n'est pas appelé
def test_from_ats_agregateur_manifeste_inchange():
    manifest = {"last_updated": "2026-12-10T06:00:00Z", "chunks": ["chunk_0.json.gz"]}
    chunk = _gz([_job()])
    calls = []

    def fake_bytes(url: str) -> bytes:
        calls.append(url)
        return chunk

    first = list(ats_agregateur.from_ats_agregateur(C, get_json=lambda u: manifest, get_bytes=fake_bytes, now=NOW))
    assert len(first) == 1 and len(calls) == 1

    calls.clear()
    second = list(ats_agregateur.from_ats_agregateur(C, get_json=lambda u: manifest, get_bytes=fake_bytes, now=NOW))
    assert second == [] and calls == []


# 10b. from_ats_agregateur : offre déjà dans vus non recomplétée au passage suivant (nouveau last_updated)
def test_from_ats_agregateur_deja_vus():
    gh_job = _job(ats="Greenhouse", url="https://job-boards.greenhouse.io/acme/jobs/123")
    board = ats_boards.Board(
        "greenhouse", "acme", "Acme",
        jobs=[{"id": 123, "title": "Chef de projet marketing", "url": gh_job["url"], "apply_url": gh_job["url"],
               "location": "Paris", "description": "Description complète"}],
    )
    chunk = _gz([gh_job])
    fetch_calls = []

    def fake_fetch(ats, slug, want=lambda t: True):
        fetch_calls.append((ats, slug))
        return board

    m1 = {"last_updated": "2026-12-09T06:00:00Z", "chunks": ["c0.json.gz"]}
    out1 = list(ats_agregateur.from_ats_agregateur(
        C, get_json=lambda u: m1, get_bytes=lambda u: chunk, fetch_board=fake_fetch, now=NOW
    ))
    assert len(out1) == 1 and len(fetch_calls) == 1

    m2 = {"last_updated": "2026-12-10T06:00:00Z", "chunks": ["c0.json.gz"]}
    out2 = list(ats_agregateur.from_ats_agregateur(
        C, get_json=lambda u: m2, get_bytes=lambda u: chunk, fetch_board=fake_fetch, now=NOW
    ))
    assert out2 == [] and len(fetch_calls) == 1


# 10c. from_ats_agregateur : max_offres=1 avec 2 offres retenues -> la plus récente, last_updated non enregistré
def test_from_ats_agregateur_max_offres():
    ancienne = _job(title="Chef de projet marketing ancien", url="https://join.com/companies/acme/1",
                    first_seen="2026-12-08T08:00:00Z")
    recente = _job(title="Chef de projet marketing récent", url="https://join.com/companies/acme/2",
                   first_seen="2026-12-10T08:00:00Z")
    manifest = {"last_updated": "2026-12-10T09:00:00Z", "chunks": ["c0.json.gz"]}
    chunk = _gz([ancienne, recente])
    c_limite = C | {"sourcing": {"agregateur_ats": {"max_offres": 1, "jours": 3}}}

    out = list(ats_agregateur.from_ats_agregateur(
        c_limite, get_json=lambda u: manifest, get_bytes=lambda u: chunk, now=NOW
    ))
    assert len(out) == 1
    assert out[0]["title"] == "Chef de projet marketing récent"

    etat = json.loads((get_settings().data_dir / ats_agregateur.ETAT).read_text(encoding="utf-8"))
    assert etat.get("last_updated") is None
    assert "https://join.com/companies/acme/2" in etat["vus"]


# 10d. from_ats_agregateur : un fichier en erreur HTTP n'arrête pas les autres
def test_from_ats_agregateur_fichier_en_erreur():
    manifest = {"last_updated": "2026-12-10T09:00:00Z", "chunks": ["bad.json.gz", "good.json.gz"]}
    good_chunk = _gz([_job(url="https://join.com/companies/acme/77")])

    def fake_bytes(url: str) -> bytes:
        if url.endswith("bad.json.gz"):
            raise httpx.ConnectError("erreur réseau simulée")
        return good_chunk

    out = list(ats_agregateur.from_ats_agregateur(
        C, get_json=lambda u: manifest, get_bytes=fake_bytes, now=NOW
    ))
    assert len(out) == 1
    assert out[0]["external_id"] == "https://join.com/companies/acme/77"


# 11. sourcer._batch_label
def test_batch_label():
    gen = ats_agregateur.from_ats_agregateur(C)
    assert sourcer._batch_label(gen) == "Agrégateur ATS (GitHub)"
