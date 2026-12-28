from unittest.mock import patch

import django_rq
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from rq.job import JobStatus

from voteit.core import RQ_DEFAULT_QUEUE
from voteit.core.workers import DjangoSimpleWorker


def query_job():
    return get_user_model().objects.exists()


class DjangoSimpleWorkerTests(TransactionTestCase):
    def setUp(self):
        self.queue = django_rq.get_queue(RQ_DEFAULT_QUEUE)
        self.queue.empty()
        self.addCleanup(self.queue.empty)
        self.addCleanup(connection.close)

    def run_job(self) -> JobStatus:
        job = self.queue.enqueue(query_job)
        worker = django_rq.get_worker(RQ_DEFAULT_QUEUE, worker_class=DjangoSimpleWorker)
        # Leave the test runner's own signal handlers in place
        with patch.object(worker, "_install_signal_handlers"):
            worker.work(burst=True, logging_level="CRITICAL")
        return job.get_status(refresh=True)

    def test_recovers_from_lost_connection(self):
        self.assertEqual(JobStatus.FINISHED, self.run_job())

        connection.ensure_connection()
        other = connection.copy()
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute(
                "SELECT pg_terminate_backend(%s)",
                [connection.connection.info.backend_pid],
            )

        self.assertEqual(JobStatus.FINISHED, self.run_job())
