"""Login with the e-mail address of the account as well as with the username."""

import logging

from axes.conf import settings as axes_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied

logger = logging.getLogger(__name__)
UserModel = get_user_model()


class EmailBackend(ModelBackend):
    """Authenticate a login name that contains '@' as an e-mail address (any letter case).

    When an account has that address this backend decides alone: it returns the user, or raises
    PermissionDenied (wrong password, inactive account, address shared by several accounts). That stops Django
    from also trying ModelBackend with the same value, so a failed e-mail login costs one password hash, like an
    unknown address, and axes still counts it (Django sends user_login_failed). Without such an account it
    returns None and ModelBackend tries the value as a username: usernames containing '@' keep working."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if username is None or password is None or '@' not in username:
            return None
        users = list(UserModel._default_manager.filter(email__iexact=username.strip())[:2])
        if not users:
            return None
        if len(users) > 1:
            logger.warning('Login with an e-mail address that several accounts have was refused')
            UserModel().set_password(password)          # same response time as a single account
            raise PermissionDenied
        user = users[0]
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        raise PermissionDenied


def axes_username(request, credentials):
    """AXES_USERNAME_CALLABLE: the login name as typed, stripped and in lower case, so that variants of an
    e-mail address count as one name (only relevant when AXES_LOCKOUT_PARAMETERS includes "username")."""
    field = axes_settings.AXES_USERNAME_FORM_FIELD
    if credentials:
        value = credentials.get(field)
    else:
        value = getattr(request, 'data', request.POST).get(field)
    return value.strip().lower() if isinstance(value, str) else value
