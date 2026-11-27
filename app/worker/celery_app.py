from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

celery = Celery("jobhunter", broker=get_settings().redis_url, backend=get_settings().redis_url,
                include=["app.worker.tasks"])
celery.conf.update(
    timezone="Europe/Paris",
    task_acks_late=True,              # une tâche interrompue (redémarrage) est rejouée
    worker_prefetch_multiplier=1,
    task_default_rate_limit="20/m",   # plafond d'appels LLM
    beat_schedule={
        "sourcing-quotidien": {"task": "app.worker.tasks.source_all", "schedule": crontab(hour=7, minute=40)},
        "rattrapage-offres-en-attente": {"task": "app.worker.tasks.process_pending", "schedule": crontab(minute=15)},
        "alertes-email": {"task": "app.worker.tasks.source_alerts", "schedule": crontab(minute=5, hour="7-21/2")},
        "pilote-automatique": {"task": "app.worker.tasks.autopilot_tick", "schedule": crontab(minute="*/10")},
    },
)
app = celery  # `celery -A app.worker.celery_app` trouve `app` ou `celery`
