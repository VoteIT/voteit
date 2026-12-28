import os
import sys
from importlib.util import find_spec
from pathlib import Path

from voteit.settings_tpl import *

# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() in ("true", "1")
VERBOSE_PERMISSIONS = DEBUG
LOCALE_PATHS = [os.path.join(BASE_DIR, "locales")]
MEDIA_URL = "media/"
MEDIA_ROOT = os.path.join(BASE_DIR, "media")
# Auditlog archives from archive_auditlog. Not public, keep them out of MEDIA_ROOT.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "auditlog_archive": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {
            "location": os.getenv(
                "AUDITLOG_ARCHIVE_ROOT",
                os.path.join(BASE_DIR, "var", "auditlog_archive"),
            ),
            "base_url": None,
        },
    },
}

STATIC_ROOT = "/app/static/"
ALLOWED_HOSTS = [
    "127.0.0.1",
    ".voteit.se",
    ".betahaus.net",
] + os.getenv("HOST", "").split()

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise ValueError("DJANGO_SECRET_KEY not set")

_marker = object()
for env_setting in (
    "EXPORT_SECRET_KEY",
    "ID_HOST",
    "ID_HOST_BACKEND",
    "ID_PROXY_API_KEY",
    "EMAIL_BACKEND",
    "EMAIL_HOST",
    "DEFAULT_FROM_EMAIL",
    "EMAIL_PORT",
    "EMAIL_HOST_USER",
    "EMAIL_HOST_PASSWORD",
    "EMAIL_USE_TLS",
    "EMAIL_USE_SSL",
    "EMAIL_TIMEOUT",
    "EMAIL_SSL_KEYFILE",
    "EMAIL_SSL_CERTFILE",
    "AUDITLOG_TWO_STEP_MIGRATION",
    "AUDITLOG_USE_TEXT_CHANGES_IF_JSON_IS_NOT_PRESENT",
):
    val = os.getenv(env_setting, _marker)
    if val is not _marker:
        setattr(sys.modules[__name__], env_setting, val)

# Application definition
INSTALLED_APPS += os.getenv("DJANGO_INSTALLED_APPS", "").split()


# Enable tools if there's a mounted volume with that name
if find_spec("voteit_tools"):
    INSTALLED_APPS.append("voteit_tools")

ROOT_URLCONF = "project.urls"
WSGI_APPLICATION = "project.wsgi.application"
ASGI_APPLICATION = "project.asgi.application"


# Auth & "social" auth
SITE_ID = 1
SOCIAL_AUTH_JSONFIELD_ENABLED = True
SOCIAL_AUTH_FIELDS_STORED_IN_SESSION = ["next"]
SOCIAL_AUTH_USERNAME_IS_FULL_EMAIL = False
#: Everything user_details would otherwise set in a second save
SOCIAL_AUTH_USER_FIELDS = ["username", "email", "first_name", "last_name", "img_url"]
#: Users may change their names locally. user_details only fills in empty ones.
SOCIAL_AUTH_IMMUTABLE_USER_FIELDS = ["first_name", "last_name"]
#: social_django's 0020_backfill_id_keys only knows the built-in backends.
#: Must match each backend's ID_KEY, or old associations stop resolving.
SOCIAL_AUTH_OLD_ID_KEYS = {
    "idproxy": "identity_id",
    "scoutid": "scoutnet_member_no",
}
# Load all SOCIAL_AUTH__
for env_k, env_v in os.environ.items():
    if env_k.startswith("SOCIAL_AUTH_"):
        if env_k.endswith("_SCOPE"):
            env_v = env_v.split()
        setattr(sys.modules[__name__], env_k, env_v)

SOCIAL_AUTH_PIPELINE = [
    "voteit.organisation.pipeline.org_active",
    "social_core.pipeline.social_auth.social_details",
    "social_core.pipeline.social_auth.social_names",
    "social_core.pipeline.social_auth.social_uid",
    # "social_core.pipeline.social_auth.auth_allowed",
    # "social_core.pipeline.social_auth.social_user",
    # Before social_user, while `user` is still only the session's user.
    "voteit.organisation.pipeline.require_connect_intent",
    "voteit.organisation.pipeline.social_user",
    "voteit.organisation.pipeline.resolve_identity_accounts",
    "voteit.organisation.pipeline.match_existing_user",
    "voteit.organisation.pipeline.stop_if_removal_requested",
    # After the user is resolved, before one is created
    "voteit.organisation.pipeline.require_tos_accept",
    "social_core.pipeline.user.get_username",
    "voteit.organisation.pipeline.create_user",
    "social_core.pipeline.social_auth.associate_user",
    "social_core.pipeline.social_auth.load_extra_data",
    "social_core.pipeline.user.user_details",
    # create_user sets the userid; this covers existing users without one
    "voteit.organisation.pipeline.ensure_userid",
    "voteit.organisation.pipeline.inherit_users",
    "voteit.organisation.pipeline.bump_permissions",
    "voteit.organisation.pipeline.remove_nonmatching_email",
    "voteit.organisation.pipeline.log_new_association",
    "voteit.organisation.pipeline.store_tos_accept",
]

#: social_core's default, minus ``allowed_to_disconnect``. Nobody here has a
#: password -- accounts are SSO-only. The UI warns instead of blocking.
SOCIAL_AUTH_DISCONNECT_PIPELINE = [
    "social_core.pipeline.disconnect.get_entries",
    "social_core.pipeline.disconnect.revoke_tokens",
    "social_core.pipeline.disconnect.disconnect",
]


AUTHENTICATION_BACKENDS = [
    "voteit.organisation.backends.IDProxyOAuth2",
    "voteit.app.scouterna.backends.ScoutIDOpenIdConnect",
] + AUTHENTICATION_BACKENDS
LOGIN_REDIRECT_URL = "/"
LOGIN_ERROR_URL = "/error"
#: Where match_existing_user sends someone when it has to ask which account
#: is theirs. The SPA reads the options from /api/account-link-options/.
LINK_ACCOUNT_URL = "/link-account"
#: Where resolve_identity_accounts sends someone with several accounts on one
#: id proxy identity. The SPA reads the options from /api/identity-account-options/.
CHOOSE_ACCOUNT_URL = "/choose-account"
#: Where require_tos_accept sends someone who hasn't accepted the terms of service.
ACCEPT_TOS_URL = "/accept-tos"
#: Frontend page linked from the removal email, it POSTs the token to
#: /api/user/abort-removal/.
ABORT_REMOVAL_URL = "/abort-removal"

# RQ
REDIS_RQ_HOST = os.getenv("REDIS_RQ_HOST", "redis_rq")
RQ_QUEUES["default"]["HOST"] = REDIS_RQ_HOST
RQ_QUEUES["long"]["HOST"] = REDIS_RQ_HOST

# Channels
REDIS_CHANNEL_HOST = os.getenv("REDIS_CHANNEL_HOST", "redis")
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [
                {
                    "address": f"redis://{REDIS_CHANNEL_HOST}:6379/0",
                    "protocol": 2,
                    # redis-py 8 defaults to 5s, which cuts off channels-redis'
                    # blocking BZPOPMIN (also 5s) and ends idle consumers.
                    "socket_timeout": None,
                }
            ],
            "capacity": 1500,  # default 100
            "expiry": 60,  # default 60
            "group_expiry": 86400,  # default 86400
        },
    },
}


# Database
#
# Set PGBOUNCER when HOST/PORT point at a pgbouncer running in transaction
# pooling mode. That mode multiplexes many client connections onto few backends,
# which rules out anything that carries session state across transactions:
#
# - psycopg's own pool is redundant behind it (and Django refuses to combine a
#   pool with persistent connections), so drop it and keep the cheap client
#   connection open instead -- pgbouncer does the real pooling.
# - Named cursors span transactions, hence DISABLE_SERVER_SIDE_CURSORS. The one
#   .iterator() in the codebase lives in a data migration, and migrations must
#   bypass pgbouncer anyway.
#
# Health checks matter more here than usual: a pgbouncer restart leaves every
# cached connection dead.
PGBOUNCER = bool(os.getenv("PGBOUNCER"))
# Off in rq workers (docker-entrypoint.sh). They run one job at a time, and the
# default worker forks for each one, so a pool would be opened and thrown away
# with every job. DjangoSimpleWorker reuses its connection, which needs a
# CONN_MAX_AGE above 0.
DB_POOL = not PGBOUNCER and os.getenv("DB_POOL", "true").lower() in ("true", "1")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "postgres",
        "USER": "postgres",
        "PASSWORD": os.getenv("POSTGRES_PASSWORD"),
        "HOST": os.getenv("POSTGRES_HOST", "db"),
        # Empty means the driver's default. The test targets in the Makefile
        # point this at the db-test service in compose.yaml.
        "PORT": os.getenv("POSTGRES_PORT", ""),
        "CONN_MAX_AGE": None if PGBOUNCER else 0 if DB_POOL else 60,
        "CONN_HEALTH_CHECKS": True,
        "DISABLE_SERVER_SIDE_CURSORS": PGBOUNCER,
        # psycopg_pool defaults to min_size=4 and max_size=None, and max_size=None
        # means max == min -- so a bare {"pool": True} caps every Django process at
        # four concurrent DB-touching requests and queues the rest until
        # PoolTimeout. Under ASGI nothing else applies backpressure (Django mints a
        # fresh single-worker thread pool per request), so this number is the
        # process's real concurrency limit. 20 per process against
        # max_connections=600 leaves plenty of headroom at the scale we run.
        "OPTIONS": {"pool": {"min_size": 4, "max_size": 20}} if DB_POOL else {},
    }
}

# Cache
if REDIS_CACHE_LOCATION := os.getenv("REDIS_CACHE_LOCATION"):
    SESSION_ENGINE = "django.contrib.sessions.backends.cache"
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_CACHE_LOCATION,  # "redis://127.0.0.1:6379"
        }
    }


# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Europe/Stockholm"
USE_I18N = True
USE_L10N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "static")
MEETING_DIALECTS_DIR = os.path.join(BASE_DIR, "dialects")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "rq_console": {
            "format": "%(asctime)s %(message)s",
            "datefmt": "%H:%M:%S",
        },
        "json": {
            # Must be () otherwise timestamp won't be passed along!
            "()": "pythonjsonlogger.jsonlogger.JsonFormatter",
            "format": "%(message)s",
            "datefmt": "%H:%M:%S",
            "timestamp": True,
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
        "rq_console": {
            "level": "DEBUG",
            "class": "rq.logutils.ColorizingStreamHandler",
            "formatter": "rq_console",
            "exclude": ["%(asctime)s"],
        },
        "json": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
            "propagate": False,
        },
        "voteit": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "chanx": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "voteit.messaging": {
            "handlers": ["json"],
            "level": "DEBUG",
            "propagate": False,
        },
        "rq.worker": {
            "handlers": [
                "rq_console",
            ],
            "level": "INFO",
            "propagate": False,
        },
        # "rules": {
        #     "handlers": ["console"],
        #     "level": "DEBUG",
        #     "propagate": False,
        # },
    },
}

if SLACK_WEBHOOK_URL := os.getenv("SLACK_LOGGER_WEBHOOK"):
    LOGGING["formatters"]["slack"] = {
        "()": "slack_logger.SlackFormatter",
    }
    LOGGING["handlers"]["slack"] = {
        "()": "slack_logger.SlackHandler",
        "level": "DEBUG",
        "formatter": "slack",
        "username": "logger",
        "icon_emoji": ":robot_face:",
        "url": SLACK_WEBHOOK_URL,
    }
    LOGGING["loggers"]["voteit.notification"] = {
        "handlers": ["slack"],
        "level": "INFO",
        "propagate": False,
    }


# Set SENTRY_DSN env variable to enable sentry logging.
if SENTRY_DSN := os.getenv("SENTRY_DSN"):  # pragma: no cover
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.scrubber import DEFAULT_DENYLIST
    from sentry_sdk.scrubber import EventScrubber

    # Tells Sentry which account an error belongs to. Needed because
    # send_default_pii is off below, which stops the Django integration
    # attaching a user at all.
    MIDDLEWARE = MIDDLEWARE + ["voteit.core.middleware.SentryUserMiddleware"]

    #: The scrubber matches key names exactly, and its defaults stop at
    #: "secret" and "token" -- so "client_secret" and "access_token" would sail
    #: straight through. Everything an OAuth round trip puts in a local
    #: variable or a stored dict is named here.
    SENTRY_DENYLIST = DEFAULT_DENYLIST + [
        "client_secret",
        "access_token",
        "refresh_token",
        "id_token",
        "id_token_hint",
        "code_verifier",
        "extra_data",
        "user_data",
        "partial_token",
        "swedish_ssn",
        # Not a secret, but it is the thing that identifies a person, and
        # send_default_pii does not reach into frame locals. Drop it from the
        # list if it ever makes a real bug harder to read.
        "email",
    ]

    SENTRY_TRACES_SAMPLERATE = float(os.getenv("SENTRY_TRACES_SAMPLERATE", 1.0))
    SENTRY_PROFILES_SAMPLERATE = float(os.getenv("SENTRY_PROFILES_SAMPLERATE", 1.0))
    # Remember trailing slash!
    SENTRY_IGNORE_PATHS = os.getenv("SENTRY_IGNORE_PATHS", "/api/health/").split(",")
    SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", "local_dev")
    SENTRY_RELEASE = os.getenv("BACKEND_VERSION", "local_dev")

    def traces_sampler(sampling_context: dict):
        if (
            sampling_context.get("wsgi_environ", {}).get("PATH_INFO")
            in SENTRY_IGNORE_PATHS
        ):
            return 0
        return SENTRY_TRACES_SAMPLERATE

    def before_send(event, hint):
        """
        Belt and braces over ``send_default_pii=False``: whatever put a user on
        the event, only the id leaves.
        """
        if user := event.get("user"):
            event["user"] = {"id": user.get("id")}
        return event

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        # Set traces_sample_rate to 1.0 to capture 100%
        # of transactions for performance monitoring.
        # We recommend adjusting this value in production.
        traces_sample_rate=SENTRY_TRACES_SAMPLERATE,
        profiles_sample_rate=SENTRY_PROFILES_SAMPLERATE,
        # Off: it is what would send request bodies, headers, cookies and IP
        # addresses. SentryUserMiddleware puts the user id back, which is the
        # only part of a person we want there.
        send_default_pii=False,
        # Frame locals carry the tokens and the client secret through the auth
        # pipeline, and they arrive nested inside dicts like PSA's request
        # params -- so recursive, or the scrubber only reads the outer name.
        event_scrubber=EventScrubber(denylist=SENTRY_DENYLIST, recursive=True),
        before_send=before_send,
        # Filter out specific endpoints to avoid spamming
        traces_sampler=traces_sampler,
        # Env tag
        environment=SENTRY_ENVIRONMENT,
        # Release tag
        release=SENTRY_RELEASE,
    )
