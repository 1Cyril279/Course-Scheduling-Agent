from apps.worker.celery_app import celery_app


def test_beat_maintenance_tasks_reach_the_deployed_default_worker() -> None:
    for entry in celery_app.conf.beat_schedule.values():
        route = celery_app.amqp.router.route({}, entry["task"])
        assert route["queue"].name == "default"


def test_business_tasks_use_their_dedicated_workers() -> None:
    for task, queue in {
        "scheduler.run_schedule_job": "scheduler",
        "scheduler.run_ai_conversion": "ai",
        "scheduler.generate_export": "default",
    }.items():
        assert celery_app.amqp.router.route({}, task)["queue"].name == queue
