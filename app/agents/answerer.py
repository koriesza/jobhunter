"""Agent 4 bis — Répondeur : remplit les questions personnalisées des formulaires de candidature.

Appelé par l'Exécuteur (executor.py) une fois les champs classiques remplis (identité, CV, lettre).

  1. Lit TOUTES les questions restantes : intitulé complet, aide, limite de caractères, obligatoire ou
     non, options des listes / boutons / cases.
  2. Trie avant tout appel au modèle :
       - questions sensibles (genre, handicap, origine…) : « je préfère ne pas répondre » ou rien ;
       - cases « recevoir nos newsletters / SMS » : Non ;
       - questions déjà validées par toi (même intitulé) : ta réponse est reprise telle quelle.
  3. Envoie le reste en UN appel (réponses cohérentes entre elles), avec l'offre, ton profil, la lettre
     déjà écrite, tes FAITS (profil_maitre.json → reponses_types) et tes réponses passées à des
     questions proches.
  4. Garde-fous dans le code : option inexistante, chiffre absent du profil, fait non déclaré,
     limite de caractères, format nombre / date → refus et nouvel essai.
  5. Seuil de confiance : en pilote automatique, une réponse incertaine n'est pas saisie (la candidature
     reste pour toi) ; en mode visible elle est saisie mais listée « à relire ».
  6. Après l'envoi, les valeurs finales (y compris tes corrections) vont dans
     data/reponses_validees.json : la prochaine question proche repart de ta version.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import get_settings, load_criteres
from app.profile import current_employer
from app.schemas import MasterProfile, ReponsesFormulaire

log = logging.getLogger("answerer")

PROMPT = (Path(__file__).resolve().parent.parent / "prompts" / "answers_system.md").read_text(encoding="utf-8")
DEFAULTS: dict[str, Any] = {"actif": True, "seuil_confiance": 70, "modele": ""}
CHOICE_KINDS = {"select", "radio", "buttons", "checkboxes", "checkbox"}
KIND_LABEL = {
    "text": "texte court", "textarea": "texte long", "number": "number", "date": "date", "email": "email",
    "tel": "téléphone", "url": "url", "select": "liste", "radio": "choix unique", "buttons": "choix unique",
    "checkboxes": "cases multiples", "checkbox": "case unique",
}
MAX_MEMORY = 500
TRUSTED_SOURCES = ("memoire", "regle_optin", "regle_profil")   # saisies sans relecture, même en pilote auto


def config() -> dict[str, Any]:
    return DEFAULTS | (load_criteres().get("questions_personnalisees") or {})


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().strip()


# ───────────────────────── Lecture des questions dans la page ─────────────────────────

_JS_HELPERS = r"""
  const txt = n => ((n && (n.innerText || n.textContent)) || '').replace(/\s+/g, ' ').trim();
  const vis = el => { if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const ENTRY = '.ashby-application-form-field-entry, fieldset[class*="ashby-application-form-input"], ' +
                '.application-question, .field, .form-group, fieldset, li';
  const box = el => el.closest(ENTRY);
  const labelFor = el => el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
  const optLabel = el => txt(labelFor(el)) || txt(el.closest('label')) || el.value || '';
"""

COLLECT_JS = "() => {" + _JS_HELPERS + r"""
  const CONSENT = /accept|agree|consent|rgpd|gdpr|privacy|confidentialit|conditions g|terms|j'ai lu|politique de/i;
  const titleOf = el => {
    let label = txt(labelFor(el));
    const b = box(el);
    if (!label && b) label = txt(b.querySelector('.ashby-application-form-question-title, legend, label, .application-label'));
    if (!label && el.closest('label')) label = txt(el.closest('label'));
    if (!label) label = el.getAttribute('aria-label') || el.placeholder || el.name || '';
    return label.slice(0, 500);
  };
  const helpOf = el => {
    const b = box(el);
    const h = b && b.querySelector('[class*="description"], .help, .hint, small');
    return h ? txt(h).slice(0, 300) : '';
  };
  const reqOf = (el, title) => {
    const b = box(el);
    const t = b && b.querySelector('.ashby-application-form-question-title');
    return !!(el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(title)
              || (t && /_required_/.test(t.className)));
  };
  const out = []; const seen = new Set(); let n = 0;
  const add = (q, els) => { q.qid = 'q' + (++n); els.forEach(e => e.dataset.jhq = q.qid); out.push(q); };
  const skip = el => el.dataset.jh === '1' || el.dataset.jhq || el.closest('.ashby-application-form-autofill-pane');

  // 1. Boutons Oui / Non (Ashby : boutons aria-pressed + case cachée)
  const groups = new Map();
  for (const b of document.querySelectorAll('button[aria-pressed]')) {
    if (skip(b)) continue;
    const c = box(b) || b.parentElement;
    if (!groups.has(c)) groups.set(c, []);
    groups.get(c).push(b);
  }
  for (const [c, btns] of groups) {
    if (btns.length < 2 || btns.length > 6) continue;   // pas un groupe de réponses (bouton bascule isolé…)
    c.querySelectorAll('input').forEach(i => seen.add(i));
    if (!btns.some(vis)) continue;
    const t = c.querySelector('.ashby-application-form-question-title, legend, label');
    const title = txt(t).slice(0, 500);
    const on = btns.find(b => b.getAttribute('aria-pressed') === 'true');
    add({kind: 'buttons', label: title, help: helpOf(btns[0]), maxlength: null, options: btns.map(txt),
         required: !!(t && /_required_/.test(t.className)) || /\*\s*$/.test(title), value: on ? txt(on) : ''}, btns);
  }

  // 2. Boutons radio et cases à cocher : groupés par nom partagé, sinon par question
  //    (Ashby : une case par option, chacune avec son propre nom, dans le même bloc question)
  const byName = new Map(); const boxes = new Map();
  for (const el of document.querySelectorAll('input[type=radio], input[type=checkbox]')) {
    if (seen.has(el) || skip(el)) continue;
    const shared = el.name && document.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`).length > 1;
    const b = box(el);
    let key;
    if (shared) key = 'n:' + el.type + ':' + el.name;
    else if (b && !CONSENT.test(optLabel(el))) {
      if (!boxes.has(b)) boxes.set(b, boxes.size);
      key = 'b:' + el.type + ':' + boxes.get(b);
    } else key = 'x:' + (el.id || byName.size);
    if (!byName.has(key)) byName.set(key, []);
    byName.get(key).push(el);
  }
  for (const els of byName.values()) {
    els.forEach(e => seen.add(e));
    if (!els.some(e => vis(e) || vis(labelFor(e)) || vis(e.closest('label')))) continue;
    const opts = els.map(optLabel);
    if (els[0].type === 'checkbox' && els.length === 1) {
      const title = titleOf(els[0]);
      if (CONSENT.test(opts[0]) || CONSENT.test(title)) continue;   // consentements : réglage à part
      add({kind: 'checkbox', label: title || opts[0], help: helpOf(els[0]), maxlength: null, options: ['Oui', 'Non'],
           required: reqOf(els[0], title), value: els[0].checked ? 'Oui' : ''}, els);
      continue;
    }
    const b = box(els[0]);
    let title = b ? txt(b.querySelector('.ashby-application-form-question-title, legend, .application-label, label')) : '';
    if (!title || opts.includes(title)) {
      const fs = els[0].closest('fieldset');
      title = fs ? txt(fs.querySelector('legend')) : (title || els[0].name);
    }
    add({kind: els[0].type === 'radio' ? 'radio' : 'checkboxes', label: title.slice(0, 500), help: helpOf(els[0]),
         maxlength: null, options: opts, required: els.some(e => e.required) || reqOf(els[0], title),
         value: els.filter(e => e.checked).map(optLabel).join(' | ')}, els);
  }

  // 3. Listes déroulantes et champs texte encore vides
  for (const el of document.querySelectorAll('input, textarea, select')) {
    if (seen.has(el) || skip(el)) continue;
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'file', 'radio', 'checkbox', 'search', 'password'].includes(type)) continue;
    if (!vis(el)) continue;
    const title = titleOf(el);
    if (el.tagName === 'SELECT') {
      if (el.value && el.selectedIndex > 0) continue;
      const options = [...el.options].map(o => o.text.trim())
        .filter(t => t && !/^[-—–\s]*$|^(select|choisi|sélection|selection|--)/i.test(t));
      add({kind: 'select', label: title, help: helpOf(el), maxlength: null, options, required: reqOf(el, title), value: ''}, [el]);
      continue;
    }
    if (el.value) continue;
    const kind = el.tagName === 'TEXTAREA' ? 'textarea' : (['number', 'date', 'email', 'tel', 'url'].includes(type) ? type : 'text');
    add({kind, label: title, help: helpOf(el), maxlength: el.maxLength > 0 ? el.maxLength : null, options: [],
         required: reqOf(el, title), value: ''}, [el]);
  }
  return out;
}"""

# Installé dans la page : relit les valeurs finales (au moment où TU cliques sur Envoyer)
DEFINE_READ_JS = "() => { window.__jhRead = () => {" + _JS_HELPERS + r"""
  const res = {};
  for (const el of document.querySelectorAll('[data-jhq]')) {
    const id = el.dataset.jhq;
    if (!(id in res)) res[id] = [];
    if (el.tagName === 'BUTTON') { if (el.getAttribute('aria-pressed') === 'true') res[id].push(txt(el)); }
    else if (el.dataset.jhsingle === '1') { if (el.checked) res[id].push('Oui'); }
    else if (el.type === 'radio' || el.type === 'checkbox') { if (el.checked) res[id].push(optLabel(el)); }
    else if (el.tagName === 'SELECT') { if (el.value && el.selectedIndex >= 0) res[id].push(el.options[el.selectedIndex].text.trim()); }
    else if (el.value) res[id].push(el.value);
  }
  return Object.fromEntries(Object.entries(res).map(([k, v]) => [k, v.join(' | ')]));
}; }"""


@dataclass
class Question:
    qid: str
    kind: str
    label: str
    required: bool = False
    help: str = ""
    maxlength: Optional[int] = None
    options: list[str] = field(default_factory=list)
    value: str = ""
    # remplis par le Répondeur
    categorie: Optional[str] = None
    proposed: Optional[str] = None
    source: Optional[str] = None
    confiance: Optional[int] = None
    a_valider: bool = False
    filled: bool = False
    why: str = ""

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "qid", "kind", "label", "required", "options", "categorie", "proposed", "source", "confiance",
            "a_valider", "filled", "why")}


def collect_questions(page) -> list[Question]:
    qs = [Question(**{k: v for k, v in q.items()}) for q in page.evaluate(COLLECT_JS)]
    for q in qs:   # repère des cases uniques pour la relecture finale
        if q.kind == "checkbox":
            page.locator(f'[data-jhq="{q.qid}"]').evaluate_all("els => els.forEach(e => e.dataset.jhsingle = '1')")
    page.evaluate(DEFINE_READ_JS)
    return [q for q in qs if q.label or q.options]


def read_values(page) -> dict[str, str]:
    try:
        return page.evaluate("() => window.__jhRead ? window.__jhRead() : {}") or {}
    except Exception:  # noqa: BLE001 — page partie vers la confirmation
        return {}


# ───────────────────────── Tri sans modèle ─────────────────────────

SENSITIVE_RE = re.compile(
    r"\bgenre\b|gender|\bsexe\b|\bsex\b|pronom|pronoun|handicap|disabilit|rqth|accommodat|amenagement|"
    r"ethni|origine raciale|racial|\brace\b|religio|orientation sexuelle|sexual orientation|veteran|"
    r"nationalit|date de naissance|birth|\bage\b|quel age|situation familiale|marital|enceinte|pregnan|"
    r"\bsante\b|health condition|casier|criminal|condamnation")
PREFER_NOT_RE = re.compile(r"pref\w* (ne pas|not)|ne souhaite pas|ne pas (repondre|preciser)|decline|rather not|"
                           r"pas de reponse|non communique")
OPTIN_RE = re.compile(r"consent to receiv|recevoir (des|nos|les)? ?(infos|informations|offres|actualites|newsletters?)|"
                      r"newsletter|marketing|whatsapp|\bsms\b|per e-mail erhalten|keep me (informed|updated)|"
                      r"tenir informe|communications? (commerciales|marketing)")
NO_RE = re.compile(r"^(no|non|nein)\b|do not|don't|ne pas|je refuse|pas d")


def _pick(options: list[str], rx: re.Pattern) -> Optional[str]:
    return next((o for o in options if rx.search(_norm(o))), None)


def pre_classify(q: Question) -> bool:
    """Décide sans modèle quand c'est possible. Retourne True si la question est réglée."""
    text = _norm(f"{q.label} {q.help}")
    if SENSITIVE_RE.search(text):
        q.categorie, q.source, q.confiance = "sensible", "aucune", 100
        q.proposed = _pick(q.options, PREFER_NOT_RE) if q.kind in CHOICE_KINDS - {"checkbox"} else None
        q.why = "question sensible : jamais remplie automatiquement" if not q.proposed else "question sensible"
        q.a_valider = q.proposed is None
        return True
    if q.kind in CHOICE_KINDS - {"checkbox"} and OPTIN_RE.search(_norm(f"{text} {' '.join(q.options)}")):
        if no := _pick(q.options, NO_RE):
            q.categorie, q.proposed, q.source, q.confiance = "choix", no, "regle_optin", 100
            q.why = "communication commerciale : refusée par défaut"
            return True
    return False


# ───────────────────────── Questions simples réglées par ton profil ─────────────────────────
# Droit de travailler, langues, « comment avez-vous connu l'offre » : la réponse est dans ton profil, pas
# besoin du modèle (et elles restent remplies quand il est en panne). Réponse sûre seulement : au moindre
# doute (pays non cité, langue absente du profil, niveau illisible), la question passe au modèle.

YES_OPT_RE = re.compile(r"^(yes|oui|ja|si)\b")
NO_OPT_RE = re.compile(r"^(no|non|nein)\b")
WORK_RE = re.compile(r"(legally|authori[sz]ed|eligible|entitled|right|permitted|able) to (work|live and work)|"
                     r"work (permit|authori[sz]ation|visa)|autorise\S* a travailler|droit de travailler|"
                     r"permis de travail|autorisation de travail|titre de sejour")
SPONSOR_RE = re.compile(r"sponsor|parrainage|(need|require)\w* (a )?visa|besoin d.un visa")
FRANCE_RE = re.compile(r"\bfrance\b")
LANG_RX = {
    "anglais": r"english|anglais|englisch", "francais": r"french|francais|franzosisch",
    "allemand": r"german|allemand|deutsch", "espagnol": r"spanish|espagnol|espanol",
    "italien": r"italian|italien", "portugais": r"portuguese|portugais", "neerlandais": r"dutch|neerlandais",
}
LANG_QUESTION_RE = re.compile(r"fluen|courant|speak|parle|level|niveau|proficien|native|maternelle|bilingu|maitris|basi|notions?|"
                              r"command of|knowledge of|intermedia|conversational|\b[abc][12]\b")
HEAR_RE = re.compile(r"how did you (hear|find|learn|discover|come across)|where did you (hear|find|see)|"
                     r"comment (avez|as)[- ](vous|tu) (connu|entendu|trouve|decouvert)|par quel (biais|moyen|canal)|"
                     r"source (of|de) (the |l.)?(offre|annonce|job|application|candidature)")
HEAR_OPTION_RX = {
    "LinkedIn": r"linkedin", "Welcome to the Jungle": r"welcome|jungle|wttj", "Indeed": r"indeed",
    "HelloWork": r"hellowork", "Apec": r"\bapec\b",
}
HEAR_AVOID_RE = re.compile(r"recommand|referr|referral|coopt|employee|salarie|friend|\bami\b|other|autre|^$")
CAREER_OPTION_RE = re.compile(r"career|carriere|site (web|internet)|website|company (site|page)|job board|"
                              r"(notre|our) site|site de l.entreprise")


def _level(text: str) -> Optional[int]:
    """Niveau de langue : 4 langue maternelle, 3 courant, 2 intermédiaire, 1 notions ; None si illisible."""
    t = _norm(text)
    if re.search(r"maternel|native|natif|mother tongue|bilingu", t):
        return 4
    if m := re.search(r"toeic\D{0,5}(\d{3})", t):
        return 3 if int(m.group(1)) >= 785 else 2 if int(m.group(1)) >= 550 else 1
    if m := re.search(r"ielts\D{0,5}(\d(?:[.,]\d)?)", t):
        return 3 if float(m.group(1).replace(",", ".")) >= 7 else 2
    if re.search(r"\bc[12]\b|courant|fluen|professionnel|professional|avance|advanced|excellent|toefl|cambridge", t):
        return 3
    if re.search(r"\bb[12]\b|intermedia|bon niveau|conversation|working", t):
        return 2
    if re.search(r"\ba[12]\b|scolaire|notions?|basi|debutant|elementa", t):
        return 1
    return None


def _yes_no(q: Question) -> tuple[Optional[str], Optional[str]]:
    opts = ["Oui", "Non"] if q.kind == "checkbox" else q.options
    return (next((o for o in opts if YES_OPT_RE.search(_norm(o))), None),
            next((o for o in opts if NO_OPT_RE.search(_norm(o))), None))


def profile_rule(q: Question, profile: MasterProfile, facts: dict[str, str]) -> bool:
    """Répond depuis ton profil quand la réponse est certaine. Retourne True si la question est réglée."""
    text = _norm(f"{q.label} {q.help}")
    answer, why = None, ""
    yes, no = _yes_no(q) if q.kind in CHOICE_KINDS - {"checkboxes"} else (None, None)

    if HEAR_RE.search(text):
        # Peu importe pour toi : la vraie source si elle est connue et proposée, sinon une option neutre
        # (jamais « recommandé par un salarié », faux ; ni « autre », qui ouvre une question « précisez »)
        src = facts.get("source_offre") or ""
        if q.kind in ("text", "textarea"):
            answer = src or "Site carrières de l'entreprise"
        elif q.kind in CHOICE_KINDS - {"checkbox", "checkboxes"}:
            rx = HEAR_OPTION_RX.get(src)
            rx = re.compile(rx) if rx else CAREER_OPTION_RE if src.startswith("Site carrières") else None
            answer = ((_pick(q.options, rx) if rx else None) or _pick(q.options, CAREER_OPTION_RE)
                      or _pick(q.options, re.compile("linkedin"))
                      or next((o for o in q.options if not HEAR_AVOID_RE.search(_norm(o))), None))
        why = "source de l'offre" if src else "source de l'offre inconnue : option neutre (sans importance)"
    elif yes and no and (WORK_RE.search(text) or SPONSOR_RE.search(text)) and FRANCE_RE.search(text):
        auth = profile.reponses_types.autorisation_travail_france
        if SPONSOR_RE.search(text):
            answer = no if auth else None          # sans autorisation, le besoin de visa dépend du cas : pour toi
        elif auth is not None:
            answer = yes if auth else no
        why = "autorisation de travail en France (profil)"
    elif yes and no and LANG_QUESTION_RE.search(text):
        langs = [k for k, rx in LANG_RX.items() if re.search(rx, text)]
        if len(langs) == 1:
            mine = next((l for l in profile.langues if _norm(l.langue) == langs[0]), None)
            have = _level(mine.niveau) if mine else None
            need = (4 if re.search(r"native|maternel|mother tongue", text) else
                    1 if re.search(r"basi|notions?|elementa|\ba[12]\b", text) else
                    2 if re.search(r"intermedia|conversational|\bb[12]\b|working", text) else
                    3 if re.search(r"fluen|courant|bilingu|proficien|advanced|avance|\bc[12]\b|professional", text) else 2)
            if have is not None:
                answer = yes if have >= need else no
                why = f"langue : {mine.langue} ({mine.niveau}) dans ton profil"
    if not answer:
        return False
    q.categorie, q.proposed, q.source, q.confiance, q.why = "fait", answer, "regle_profil", 100, why
    return True


# ───────────────────────── Faits déclarés ─────────────────────────

def _eur(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " €"


SOURCE_LABELS = {
    "linkedin": "LinkedIn", "linkedin_alert": "LinkedIn", "indeed": "Indeed", "wttj": "Welcome to the Jungle",
    "welcometothejungle": "Welcome to the Jungle", "hellowork": "HelloWork", "apec": "Apec",
}


def build_facts(profile: MasterProfile, company: str = "", offer_source: str = "") -> dict[str, str]:
    i, r = profile.identite, profile.reponses_types
    f: dict[str, str] = {
        "prenom": i.prenom, "nom": i.nom, "nom_complet": f"{i.prenom} {i.nom}", "email": i.email,
        "telephone": i.telephone, "ville": i.ville, "linkedin": i.linkedin, "portfolio": i.portfolio,
        "entreprise_actuelle_ou_derniere": current_employer(profile),
    }
    for lang in profile.langues:
        f[f"langue_{_norm(lang.langue)}"] = lang.niveau
    if r.pretentions_min or r.pretentions_max:
        lo, hi = r.pretentions_min or r.pretentions_max, r.pretentions_max or r.pretentions_min
        f["pretentions"] = f"{_eur(lo)} brut annuel" if lo == hi else f"{_eur(lo)} à {_eur(hi)} brut annuel"
        f["pretentions_chiffre_unique"] = str(r.pretentions_chiffre_unique or hi)
    if r.disponibilite:
        try:
            d = date.fromisoformat(r.disponibilite)
            f["disponibilite"] = f"à partir du {d:%d/%m/%Y} ({d.isoformat()})"
        except ValueError:
            f["disponibilite"] = r.disponibilite
    for key in ("preavis", "teletravail_souhaite", "mobilite"):
        if getattr(r, key):
            f[key] = getattr(r, key)
    for key in ("permis_b", "vehicule", "autorisation_travail_france"):
        if getattr(r, key) is not None:
            f[key] = "Oui" if getattr(r, key) else "Non"
    if r.jours_sur_site_max is not None:
        f["jours_sur_site_max"] = f"{r.jours_sur_site_max} jour(s) par semaine maximum"
    src = _norm(offer_source)
    if src in SOURCE_LABELS:
        f["source_offre"] = SOURCE_LABELS[src]
    elif src in {"greenhouse", "lever", "ashby", "workable", "teamtailor", "smartrecruiters", "recruitee"}:
        f["source_offre"] = f"Site carrières de {company}" if company else "Site carrières de l'entreprise"
    for q, a in r.autres.items():
        f[f"autre:{q}"[:110]] = a
    return {k: v for k, v in f.items() if v}


# ───────────────────────── Mémoire de tes réponses ─────────────────────────

STOP = set("a au aux avec ce ces dans de des du en et est etes vous votre vos le la les leur un une pour par "
           "pourquoi quel quelle quels quelles qui que quoi sur ou the a an and are you your do does for of to in "
           "is what why how which with this our we us at on be have has".split())


def _tokens(s: str, drop: set[str] = frozenset()) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", _norm(s)) if len(t) > 1 and t not in STOP and t not in drop}


class Memory:
    def __init__(self, path: Optional[Path] = None):
        self.path = path or get_settings().data_dir / "reponses_validees.json"
        try:
            self.entries: list[dict] = json.loads(self.path.read_text(encoding="utf-8")).get("entrees", [])
        except (OSError, ValueError):
            self.entries = []

    def similar(self, label: str, company: str = "", k: int = 3, min_score: float = 0.35) -> list[tuple[float, dict]]:
        drop = _tokens(company)
        qt = _tokens(label, drop)
        if not qt:
            return []
        scored = []
        for e in self.entries:
            et = _tokens(e["question"], _tokens(e.get("entreprise", "")) | drop)
            if et:
                s = len(qt & et) / len(qt | et)
                if s >= min_score:
                    scored.append((s, e))
        scored.sort(key=lambda x: x[1].get("date", ""), reverse=True)          # la plus récente d'abord…
        scored.sort(key=lambda x: (-round(x[0], 2), x[1].get("origine") == "auto"))  # …à score égal
        return scored[:k]

    def add(self, entries: list[dict]) -> None:
        for new in entries:
            key = (_norm(new["question"]), new.get("entreprise", ""))
            self.entries = [e for e in self.entries if (_norm(e["question"]), e.get("entreprise", "")) != key]
            self.entries.append(new)
        self.entries = self.entries[-MAX_MEMORY:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "entrees": self.entries}, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)


# ───────────────────────── Répondeur ─────────────────────────

@dataclass
class AnswerContext:
    profile: MasterProfile
    company: str = ""
    title: str = ""
    location: str = ""
    description: str = ""
    letter: str = ""
    message: str = ""
    offer_source: str = ""
    offer_id: Optional[int] = None


def unavailable_reason(e: Exception) -> str:
    """Raison courte et lisible (notification, fiche) quand le modèle n'a pas pu répondre."""
    from app.llm import transient

    m = re.match(r"(\w+) HTTP (\d{3})", str(e))
    if m:
        what = "panne passagère, réessaie plus tard" if transient(int(m.group(2))) else "requête refusée"
        return f"modèle indisponible ({m.group(1)}, erreur {m.group(2)} : {what})"
    return f"modèle indisponible ({str(e).splitlines()[0][:80] if str(e) else e.__class__.__name__})"


def _same_label(entry: str, label: str) -> bool:
    """« Intitulé (précision) » du rapport et intitulé de question : l'un peut être tronqué."""
    a, b = (re.sub(r"\s+", " ", x).strip() for x in (entry, label))
    if not a or not b:
        return False
    return a.startswith(b) or (len(a) >= 10 and b.startswith(a.split(" (")[0]))


def _same(a: str, b: str) -> bool:
    return _norm(a).strip(" .") == _norm(b).strip(" .")


class Answerer:
    def __init__(self, ctx: AnswerContext, llm=None, mode: str = "dashboard", memory: Optional[Memory] = None,
                 cfg: Optional[dict] = None, precomputed: Optional[list[dict]] = None):
        self.ctx, self.mode = ctx, mode
        self.cfg = cfg or config()
        self.seuil = int(self.cfg["seuil_confiance"])
        self._llm = llm
        self.memory = memory or Memory()
        self.facts = build_facts(ctx.profile, ctx.company, ctx.offer_source)
        self.precomputed: list[dict] = precomputed or []
        self.questions: list[Question] = []

    @property
    def llm(self):
        if self._llm is None:
            from app.llm import LLMClient, LLMError
            s = get_settings()
            key = {"mistral": s.mistral_api_key, "gemini": s.gemini_api_key, "anthropic": s.anthropic_api_key,
                   "openai": s.openai_api_key}
            if not key.get(s.llm_provider.lower(), "x"):
                raise LLMError(f"clé API {s.llm_provider} absente du .env")
            self._llm = LLMClient(model=self.cfg.get("modele") or s.llm_model_writer)
        return self._llm

    # ─────────── étapes ───────────

    def run(self, page, report) -> list[Question]:
        self.questions = collect_questions(page)
        todo = []
        for q in self.questions:
            if (q.value or pre_classify(q) or self._from_memory(q) or profile_rule(q, self.ctx.profile, self.facts)
                    or self._from_precomputed(q)):
                continue
            todo.append(q)
        for q in self.questions:   # réponses sûres (profil, mémoire, règles) saisies avant d'attendre le modèle
            if q.proposed and self._should_fill(q):
                q.filled = self._apply(page, q, q.proposed)
        if todo:
            try:
                self._ask_llm(todo)
            except Exception as e:  # noqa: BLE001 — sans modèle, les questions restent simplement pour toi
                log.warning("Répondeur indisponible : %s", e)
                for q in todo:
                    q.why, q.a_valider = unavailable_reason(e), True
        for q in todo:
            if q.proposed and self._should_fill(q):
                q.filled = self._apply(page, q, q.proposed)
        self._update_report(report)
        return self.questions

    def _from_memory(self, q: Question) -> bool:
        """Réponse que tu as déjà validée pour la même question : reprise telle quelle (hors questions ouvertes)."""
        for score, e in self.memory.similar(q.label, self.ctx.company, k=1, min_score=0.9):
            if e.get("origine") == "auto" or e.get("categorie") == "ouverte":
                continue
            ans = e["reponse"]
            if q.kind in CHOICE_KINDS:
                parts = [p.strip() for p in ans.split("|")]
                match = [next((o for o in q.options if _same(o, p)), None) for p in parts]
                if None in match:
                    continue
                ans = " | ".join(match)
            q.categorie, q.proposed, q.source, q.confiance = e.get("categorie") or "fait", ans, "memoire", 95
            q.why = f"déjà répondu ({e.get('entreprise') or 'candidature précédente'})"
            return True
        return False

    def _from_precomputed(self, q: Question) -> bool:
        """Réponse déjà préparée par le pilote automatique (file CAPTCHA) : évite un second appel au modèle."""
        for e in self.precomputed:
            if not isinstance(e, dict):
                continue
            if not _same(e.get("label") or "", q.label) or e.get("kind") != q.kind:
                continue
            raw = e.get("proposed")
            ans = str(raw).strip() if raw is not None else ""
            if not ans:
                continue
            if q.kind in CHOICE_KINDS:
                parts = [p.strip() for p in ans.split("|")]
                match = [next((o for o in q.options if _same(o, p)), None) for p in parts]
                if None in match:
                    continue
                ans = " | ".join(match)
            q.categorie = e.get("categorie")
            q.proposed = ans
            q.source = e.get("source")
            q.confiance = e.get("confiance")
            q.a_valider = bool(e.get("a_valider"))
            q.why = "réponse préparée par le pilote automatique"
            return True
        return False

    def _prompt(self, todo: list[Question]) -> str:
        c = self.ctx
        from app.profile import profile_for_prompt

        lines = [f"# OFFRE\nEntreprise : {c.company}\nPoste : {c.title}\nLieu : {c.location}\n\n{c.description[:6000]}",
                 f"\n# PROFIL DU CANDIDAT\n{profile_for_prompt(c.profile)}",
                 "\n# FAITS (seule source autorisée pour les questions factuelles)"]
        lines += [f"- {k} : {v}" for k, v in self.facts.items()] or ["(aucun)"]
        if c.letter or c.message:
            lines.append(f"\n# LETTRE DÉJÀ ENVOYÉE AVEC CETTE CANDIDATURE\n{c.letter or c.message}")
        examples = []
        for q in todo:
            for _, e in self.memory.similar(q.label, c.company):
                if e.get("origine") != "auto":
                    examples.append(f"[pour {q.qid}] « {e['question']} » ({e.get('entreprise', '?')}, {e['origine']})\n"
                                    f"→ {e['reponse']}")
        if examples:
            lines.append("\n# RÉPONSES VALIDÉES PAR LE CANDIDAT À DES QUESTIONS PROCHES\n" + "\n".join(examples[:12]))
        lines.append("\n# QUESTIONS DU FORMULAIRE")
        for q in todo:
            meta = [KIND_LABEL.get(q.kind, q.kind), "obligatoire" if q.required else "facultative"]
            if q.maxlength:
                meta.append(f"{q.maxlength} caractères max")
            lines.append(f"[{q.qid}] ({', '.join(meta)}) « {q.label} »" + (f"\n    aide : {q.help}" if q.help else ""))
            if q.options:
                lines.append(f"    options : {json.dumps(q.options, ensure_ascii=False)}")
        return "\n".join(lines)

    def _validator(self, todo: list[Question]):
        from app.agents.writer import banned_found, numbers_in

        by_id = {q.qid: q for q in todo}
        corpus = " ".join([*self.facts.values(), self.ctx.description, self.ctx.letter, self.ctx.message,
                           self.ctx.profile.model_dump_json(), *(e["reponse"] for e in self.memory.entries),
                           *(f"{q.label} {q.help} {' '.join(q.options)}" for q in todo)])
        allowed = numbers_in(corpus) | {str(i) for i in range(11)}

        self._rejected: set[str] = set()
        attempts = {"n": 0}
        max_attempts = get_settings().llm_max_retries

        def check(out: ReponsesFormulaire) -> list[str]:
            attempts["n"] += 1
            errors: list[str] = []
            bad_qids: set[str] = set()
            got = [r.qid for r in out.reponses]
            if missing := [i for i in by_id if i not in got]:
                errors.append(f"qid manquants : {missing} (une entrée par question)")
            if unknown := [i for i in got if i not in by_id]:
                errors.append(f"qid inconnus : {unknown}")
            if len(got) != len(set(got)):
                errors.append("un qid apparaît plusieurs fois")
            for r in out.reponses:
                q = by_id.get(r.qid)
                if q is None or r.reponse is None:
                    continue
                v = r.reponse.strip()
                before = len(errors)
                if q.kind in CHOICE_KINDS:
                    parts = [p.strip() for p in v.split("|")] if q.kind == "checkboxes" else [v]
                    if bad := [p for p in parts if not any(_same(p, o) for o in q.options)]:
                        errors.append(f"[{q.qid}] {bad} n'est pas une option. Options exactes : {q.options}")
                        bad_qids.add(q.qid)
                    continue
                if r.categorie == "fait" and r.source not in self.facts:
                    errors.append(f"[{q.qid}] source '{r.source}' n'est pas une clé des FAITS "
                                  f"({sorted(self.facts)}) : mets reponse null si aucun fait ne répond")
                if q.kind == "number" and not re.fullmatch(r"\d+([.,]\d+)?", v):
                    errors.append(f"[{q.qid}] champ numérique : chiffres seuls, sans espace ni symbole")
                if q.kind == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                    errors.append(f"[{q.qid}] champ date : format AAAA-MM-JJ")
                if q.maxlength and len(v) > q.maxlength:
                    errors.append(f"[{q.qid}] {len(v)} caractères pour {q.maxlength} max : raccourcis")
                if extra := numbers_in(v) - allowed:
                    errors.append(f"[{q.qid}] chiffre(s) {sorted(extra)} absent(s) du profil, de l'offre et des faits")
                if r.categorie == "ouverte" and (hits := banned_found(v)):
                    errors.append(f"[{q.qid}] expressions interdites : {hits}")
                if len(errors) > before:
                    bad_qids.add(q.qid)
            # Dernier essai : on garde les bonnes réponses et on écarte seulement les fautives
            structural = any(e.startswith("qid ") or "plusieurs fois" in e for e in errors)
            if errors and not structural and attempts["n"] >= max_attempts:
                self._rejected = bad_qids
                return []
            return errors

        return check

    def _ask_llm(self, todo: list[Question]) -> None:
        out = self.llm.complete_json(PROMPT, self._prompt(todo), ReponsesFormulaire, self._validator(todo),
                                     temperature=0.3)
        by_id = {q.qid: q for q in todo}
        for r in out.reponses:
            q = by_id[r.qid]
            q.categorie, q.source, q.confiance, q.a_valider = r.categorie, r.source, r.confiance, r.a_valider
            if r.qid in self._rejected:
                q.proposed, q.a_valider, q.why = None, True, "réponse refusée par les garde-fous"
                continue
            v = (r.reponse or "").strip() or None
            if v and q.kind in CHOICE_KINDS:   # recopie la casse exacte de l'option
                parts = [p.strip() for p in v.split("|")] if q.kind == "checkboxes" else [v]
                v = " | ".join(next(o for o in q.options if _same(o, p)) for p in parts)
            q.proposed = v
            if v is None:
                q.why = "le modèle ne sait pas" if r.categorie != "fait" else "aucun fait déclaré pour cette question"

    def _should_fill(self, q: Question) -> bool:
        if self.mode != "auto":
            return True
        if q.source in TRUSTED_SOURCES or q.categorie == "sensible":
            return True
        if q.a_valider or (q.confiance or 0) < self.seuil:
            q.why = q.why or f"confiance {q.confiance} < {self.seuil} : laissée pour toi"
            return False
        return True

    # ─────────── saisie dans la page ───────────

    def _apply(self, page, q: Question, value: str) -> bool:
        loc = page.locator(f'[data-jhq="{q.qid}"]')
        try:
            if q.kind == "buttons":
                for i in range(loc.count()):
                    b = loc.nth(i)
                    if _same(b.inner_text(), value):
                        if b.get_attribute("aria-pressed") != "true":
                            b.click()
                        return True
                return False
            if q.kind == "checkbox":
                if value == "Oui":
                    loc.first.evaluate("e => { if (!e.checked) e.click(); }")
                elif value == "Non":
                    loc.first.evaluate("e => { if (e.checked) e.click(); }")
                return True
            if q.kind in ("radio", "checkboxes"):
                wanted = [p.strip() for p in value.split("|")]
                done = 0
                for i in range(loc.count()):
                    el = loc.nth(i)
                    lab = el.evaluate("e => {" + _JS_HELPERS + " return optLabel(e); }")
                    if any(_same(lab, w) for w in wanted):
                        el.evaluate("e => { if (!e.checked) e.click(); }")
                        done += 1
                return done > 0
            if q.kind == "select":
                loc.first.select_option(label=value)
                return True
            loc.first.fill(value)
            return True
        except Exception as e:  # noqa: BLE001 — un champ récalcitrant reste pour toi, le reste continue
            log.warning("Saisie impossible pour « %s » : %s", q.label, e)
            q.why = f"saisie impossible : {str(e)[:80]}"
            return False

    def _update_report(self, report) -> None:
        answered_labels = {q.label for q in self.questions if q.filled}
        kept = [e for e in report.left_for_you if not any(_same_label(e, q.label) for q in self.questions)]
        left = [f"{q.label} ({q.why})" if q.why else q.label
                for q in self.questions if q.required and not q.filled and not q.value]
        report.left_for_you = kept + left
        report.answered = {q.label: q.proposed for q in self.questions if q.filled}
        report.to_review = [q.label for q in self.questions if q.filled and q.source not in TRUSTED_SOURCES
                            and (q.categorie == "ouverte" or q.a_valider or (q.confiance or 0) < self.seuil)]
        report.questions = [q.as_dict() for q in self.questions]
        if answered_labels:
            log.info("%d question(s) remplie(s) par le Répondeur", len(answered_labels))

    # ─────────── apprentissage ───────────

    def remember(self, final_values: dict[str, str], human: bool) -> int:
        """Enregistre les valeurs réellement envoyées. Tes corrections priment sur la proposition."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        new = []
        for q in self.questions:
            final = (final_values.get(q.qid) or "").strip()
            if not final or q.categorie == "sensible" or SENSITIVE_RE.search(_norm(q.label)):
                continue
            if not human:
                origine = "auto"
            elif not q.proposed:
                origine = "toi"
            else:
                origine = "validee" if _same(final, q.proposed) else "corrigee"
            new.append({"question": q.label, "reponse": final, "type": q.kind,
                        "categorie": q.categorie or ("fait" if q.kind in CHOICE_KINDS else "ouverte"),
                        "origine": origine, "entreprise": self.ctx.company, "offre_id": self.ctx.offer_id,
                        "date": now})
        if new:
            self.memory.add(new)
        return len(new)


def context_for_offer(offer, profile: MasterProfile) -> AnswerContext:
    """Construit le contexte à partir d'une Offer (et de sa candidature) de la base."""
    a = offer.application
    letter = ""
    if a is not None and a.letter_json:
        letter = "\n\n".join(a.letter_json.get("paragraphes") or [])
    return AnswerContext(
        profile=profile, company=offer.company, title=offer.title, location=offer.location or "",
        description=offer.description or "", letter=letter, message=(a.short_message if a else "") or "",
        offer_source=offer.source or "", offer_id=offer.id,
    )
