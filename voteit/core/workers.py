from django.db import close_old_connections
from rq import SimpleWorker


class DjangoSimpleWorker(SimpleWorker):
    """
    Runs jobs in the worker process instead of forking one for each, so the
    database connection is reused. Meant for the short jobs in the default queue.

    Django only drops dead or expired connections around requests, so without
    this every job after a lost connection would fail.
    """

    def perform_job(self, job, queue):
        close_old_connections()
        try:
            return super().perform_job(job, queue)
        finally:
            close_old_connections()
