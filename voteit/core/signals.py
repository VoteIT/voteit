from __future__ import annotations

from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import class_prepared
from django.db.models.signals import post_save
from django.db.models.signals import pre_delete
from django.dispatch import Signal
from django.dispatch import receiver
from voteit.core import models_to_register

if TYPE_CHECKING:
    from django.db.models import Model
    from voteit.core.models import User as UserType


# The following signals will provide arguments "sender", "instance" and "roles"
roles_added = Signal()
roles_removed = Signal()
# Sends signals based on python-statemachine transitions. Use helper in utils to send signal
# sender    instance class
# instance  the wrapped model
# source    source state instance
# target    target state instance
# event     sm event instance
before_sm_transition = Signal()
after_sm_transition = Signal()


@receiver(class_prepared)
def deferred_register_model(sender: Model, **kw):
    """Prep register models in content registry.
    Done in apps ready()
    """

    models_to_register.add(sender)


def post_init_registrations():
    User = get_user_model()
    from voteit.core.anonymise import blank_actor_details
    from voteit.core.anonymise import blank_mentions
    from voteit.core.messages.user import InvalidateUserCache
    from voteit.organisation.channels import OrganisationChannel

    @receiver(pre_delete, sender=User)
    @receiver(post_save, sender=User)
    def invalidate_user_cache(*, instance: UserType, created=False, **kwargs):
        # The user's own organisation channel reaches everyone who could be
        # holding a cached copy of them: every socket joins it on connect.
        if created or not instance.organisation_id:
            return
        msg = InvalidateUserCache(payload={"pk": instance.pk})
        OrganisationChannel(instance.organisation_id).sync_publish(msg)

    @receiver(pre_delete, sender=User)
    def blank_actor_details_on_delete(*, instance: UserType, **kwargs):
        # Before the delete sets LogEntry.actor to null, after that the
        # entries can't be found.
        blank_actor_details(instance.pk)

    @receiver(pre_delete, sender=User)
    def blank_mentions_on_delete(*, instance: UserType, **kwargs):
        blank_mentions(instance)


@receiver(user_logged_in)
def remember_session_key(*, request, user, **kwargs):
    """Note the session key so "log out everywhere" can find it later.

    Connected to ``user_logged_in`` rather than to any one view, so every way
    in -- password, social auth, the switch-user action, force_login in tests
    -- is covered. ``login()`` cycles the key before sending the signal, so
    what is recorded here is the final one.
    """
    from voteit.core.sessions import remember_session

    if key := getattr(getattr(request, "session", None), "session_key", None):
        remember_session(user.pk, key)
