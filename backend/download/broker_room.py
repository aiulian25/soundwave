"""How many download messages may still be sent to the broker.

The queue rows are the durable record of what is wanted. A message only tells a worker to look,
so a long backlog does not need one for each row: resume_pending_downloads sends more as the
waiting ones are used up. Without a bound, one account's backlog could fill the shared broker,
and rows removed by unsubscribing would leave their messages behind.
"""
from django.conf import settings
from redis import Redis, RedisError

# Enough to keep several workers busy between two runs of resume_pending_downloads.
MAX_WAITING_DOWNLOAD_MESSAGES = 100
BROKER_TIMEOUT_SECONDS = 2


def download_message_room():
    """A broker that cannot be read gets the full allowance, so sending reports the outage as usual."""
    from config.celery import DOWNLOAD_QUEUE_NAME

    client = Redis.from_url(
        settings.CELERY_BROKER_URL,
        socket_connect_timeout=BROKER_TIMEOUT_SECONDS,
        socket_timeout=BROKER_TIMEOUT_SECONDS,
    )
    try:
        waiting = client.llen(DOWNLOAD_QUEUE_NAME)
    except (RedisError, OSError):
        waiting = 0
    finally:
        client.close()
    return max(0, MAX_WAITING_DOWNLOAD_MESSAGES - waiting)
