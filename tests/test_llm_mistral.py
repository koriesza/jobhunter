"""Réponses de Mistral : contenu en liste de morceaux (réflexion + texte)."""
from app.llm import extract_json


def test_contenu_en_morceaux():
    content = [{"type": "thinking", "thinking": [{"type": "text", "text": "je réfléchis {pas ça}"}]},
               {"type": "text", "text": '{"note": 7}'}]
    assert extract_json(content) == '{"note": 7}'


def test_contenu_texte_simple():
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'
