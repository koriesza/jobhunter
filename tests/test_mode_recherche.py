"""Mode de recherche « Qualité » / « Quantité » (Réglages → Notation)."""
from app.config import load_criteres
from tests.test_reglages import _data, _set, cfg_files, client, env_file, form_of


def _post_notation(client, fields):
    return client.post("/reglages/criteres/notation", data=_data(fields), follow_redirects=False)


def test_mode_qualite(client, cfg_files):
    fields = _set(form_of(client, "/reglages/criteres/notation"), "mode", "qualite")
    r = _post_notation(client, fields)
    assert r.status_code == 303
    c = load_criteres()                      # relu à chaud : pas de cache à vider, le fichier est relu à chaque appel
    assert c["scoring"]["mode"] == "qualite"
    assert c["scoring"]["seuil_acceptation"] == 80
    assert c["envoi_automatique"]["max_par_jour"] == 3


def test_mode_quantite(client, cfg_files):
    fields = _set(form_of(client, "/reglages/criteres/notation"), "mode", "quantite")
    r = _post_notation(client, fields)
    assert r.status_code == 303
    c = load_criteres()
    assert c["scoring"]["mode"] == "quantite"
    assert c["scoring"]["seuil_acceptation"] == 60
    assert c["envoi_automatique"]["max_par_jour"] == 10


def test_mode_personnalise(client, cfg_files):
    avant = load_criteres()["envoi_automatique"]["max_par_jour"]
    fields = _set(form_of(client, "/reglages/criteres/notation"), "mode", "personnalise")
    fields = _set(fields, "seuil", "72")
    r = _post_notation(client, fields)
    assert r.status_code == 303
    c = load_criteres()
    assert c["scoring"].get("mode", "personnalise") == "personnalise"
    assert c["scoring"]["seuil_acceptation"] == 72
    assert c["envoi_automatique"]["max_par_jour"] == avant


def test_mode_inconnu(client, cfg_files):
    avant = (cfg_files / "criteres.yaml").read_bytes()
    fields = _set(form_of(client, "/reglages/criteres/notation"), "mode", "nimporte")
    r = client.post("/reglages/criteres/notation", data=_data(fields))
    assert r.status_code == 400
    assert (cfg_files / "criteres.yaml").read_bytes() == avant


def test_radios_affichees(client, cfg_files, env_file):
    page = client.get("/reglages").text
    assert 'name="mode"' in page
    assert 'value="qualite"' in page
