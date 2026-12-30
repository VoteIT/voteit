from __future__ import annotations

from typing import TYPE_CHECKING

from rest_framework.request import Request

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.contrib.auth.models import AnonymousUser

    from voteit.core.models import User


class AuthenticatedRequest(Request):
    """
    For annotations only: DRF still creates a plain Request.

    Use it where permissions guarantee a logged in user. On a view it covers every
    action, so not when any of them allows anonymous users.
    """

    if TYPE_CHECKING:

        @property
        def user(self) -> User: ...

        @user.setter
        def user(self, value: AbstractBaseUser | AnonymousUser) -> None: ...
