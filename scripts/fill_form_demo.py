"""Démo autonome de l'Agent 4 sur un formulaire local — aucune base, aucun LLM, rien n'est envoyé en ligne.

    python scripts/fill_form_demo.py                       # navigateur visible, tu cliques toi-même sur Envoyer
    python scripts/fill_form_demo.py --mode terminal       # le script demande « Envoyer ? [o/N] »
    python scripts/fill_form_demo.py --url https://jobs.lever.co/xxx/yyy   # sur un vrai ATS (s'arrête avant l'envoi)

Prérequis (Windows, PowerShell) :
    py -3.11 -m venv .venv ; .venv\\Scripts\\Activate.ps1
    pip install -r requirements.txt ; playwright install chromium
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agents.executor import ApplicantData, fill_and_wait  # noqa: E402


def demo_pdf(path: Path, title: str) -> Path:
    """PDF minimal valide, pour tester l'upload sans dépendre de WeasyPrint."""
    content = f"BT /F1 18 Tf 72 760 Td ({title}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(out)
    return path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=(ROOT / "scripts" / "demo_form.html").as_uri())
    ap.add_argument("--mode", choices=["manual", "terminal"], default="manual")
    ap.add_argument("--headless", action="store_true", help="tests automatisés uniquement")
    ap.add_argument("--auto-confirm", action="store_true", help="tests automatisés : simule ta validation")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="jobhunter_demo_"))
    data = ApplicantData(
        first_name="Camille", last_name="Exemple", email="camille.exemple@mail.fr",
        phone="+33 6 00 00 00 00", city="Rennes", linkedin="https://www.linkedin.com/in/camille-exemple",
        cv_path=demo_pdf(tmp / "CV_Camille_Exemple.pdf", "CV Camille Exemple"),
        letter_path=demo_pdf(tmp / "Lettre_Camille_Exemple.pdf", "Lettre Camille Exemple"),
        message="Je candidate au poste de Growth Manager : chez SaaSco, j'ai réduit le CAC de 28 % "
                "sur 15 k€ mensuels de Google Ads et LinkedIn Ads. Échangeons 20 minutes ?",
    )

    def on_ready(report, shot):
        print("\n=== Formulaire pré-rempli ===")
        for label, key in report.filled.items():
            print(f"  ✔ {label} ← {key}")
        for label, name in report.uploaded.items():
            print(f"  📎 {label} ← {name}")
        for label in report.left_for_you:
            print(f"  ✋ À toi : {label}")
        print(f"  Bouton d'envoi détecté : {report.submit_found}   Capture : {shot}")

    mode = "dashboard" if args.auto_confirm else args.mode
    poll = (lambda: "confirm") if args.auto_confirm else None
    if args.auto_confirm:  # le formulaire de démo exige consentement + liste : on simule tes 2 clics
        import app.agents.executor as ex
        original = ex._wait_for_decision

        def with_human_clicks(page, *a, **k):
            page.check("input[name=gdpr]")
            page.select_option("#source", "LinkedIn")
            return original(page, *a, **k)
        ex._wait_for_decision = with_human_clicks

    outcome, report, shot = fill_and_wait(
        args.url, data, mode=mode, poll_decision=poll, on_ready=on_ready,
        headless=args.headless, screenshot_dir=tmp, user_data_dir=tmp / "profile", timeout_s=600,
    )
    print(f"\nIssue : {outcome}   Capture finale : {shot}")


if __name__ == "__main__":
    main()
