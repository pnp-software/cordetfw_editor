"""Generated passwords sent by e-mail, as in FW Profile Editor: self-registration (editor/registration.py), an
account added in /pnpAdmin/ and the admin action "Send new password" (editor/admin.py)."""

import logging
import secrets

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.urls import reverse

logger = logging.getLogger(__name__)

CONSONANTS = 'bcdfghjklmnprstvxz'
VOWELS = 'aeiou'
PASSWORD_LENGTH = 12


def email_taken(email, exclude_pk=None):
    """True when an account (other than exclude_pk) has this e-mail address, in any letter case. E-mail
    addresses identify accounts: login (editor/auth_backends.py) and FW Profile diagrams (editor/ext_cats.py)."""
    accounts = User.objects.filter(email__iexact=email)
    if exclude_pk is not None:
        accounts = accounts.exclude(pk=exclude_pk)
    return accounts.exists()


def generate_password(length=PASSWORD_LENGTH):
    """Random password of consonant-vowel pairs (easy to type from the e-mail), drawn with 'secrets'.
    12 characters: 90**6, about 39 bits."""
    return ''.join(secrets.choice(CONSONANTS) + secrets.choice(VOWELS) for _ in range(length // 2))


def new_password_message(request, user, new_account):
    """Give 'user' (who must have an e-mail address) a new generated password, save it and return the e-mail
    that tells it to the user. The caller sends it with deliver(). The old password stops working and the
    user's other sessions end (their session hash depends on the password)."""
    if not user.email:
        raise ValueError('user %r has no e-mail address' % user.get_username())
    password = generate_password()
    user.set_password(password)
    user.save(update_fields=['password'])
    context = {
        'name': user.get_full_name() or user.get_username(),
        'new_account': new_account,
        'email': user.email,
        'username': user.get_username(),
        'password': password,
        'login_url': request.build_absolute_uri(reverse('index')),
        'change_password_url': request.build_absolute_uri(reverse('change_password')),
    }
    subject = ' '.join(render_to_string('registration/new_password_subject.txt', context).split())
    body = render_to_string('registration/new_password_email.txt', context)
    return EmailMessage(subject, body, to=[user.email], reply_to=settings.EMAIL_REPLY_TO or None)


def deliver(message):
    """Send 'message'. On failure log it (without the content: it contains a password) and return False."""
    try:
        message.send()
    except Exception:       # SMTP and socket errors: the caller reports them
        logger.exception('The password e-mail to %s could not be sent', ', '.join(message.to))
        return False
    return True
