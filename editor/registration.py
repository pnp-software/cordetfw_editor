"""Self-registration as in FW Profile Editor (name + e-mail address, a generated password arrives by e-mail),
login with username or e-mail address, and the password reset form with hourly limits."""

import logging
import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from . import ratelimit
from .account_mail import deliver, email_taken, new_password_message

logger = logging.getLogger(__name__)

# Messages as in FW Profile Editor (register.php)
MANDATORY = 'Both fields are mandatory and cannot be empty'
EMAIL_EXISTS = 'Username (email) already exists'
INVALID_EMAIL = 'Invalid e-mail address'
REGISTERED = 'Registration successful. Check your email for password'
TOO_MANY_REGISTRATIONS = 'Too many registrations from your network. Please try again later.'
MAIL_FAILED = 'The e-mail with your password could not be sent. Please try again later.'
TOO_MANY_RESETS = 'Too many password reset requests. Please try again later.'

EMAIL_MAX_LENGTH = 254


class LoginForm(AuthenticationForm):
    """The login form of the index page and of /editor/login/: username or e-mail address
    (editor.auth_backends.EmailBackend)."""

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        field = self.fields['username']
        field.label = 'Username or e-mail'
        field.max_length = EMAIL_MAX_LENGTH         # an address can be longer than a username (150)
        field.widget.attrs['maxlength'] = str(EMAIL_MAX_LENGTH)


class RegistrationForm(forms.Form):
    name = forms.CharField(label='Your Name', max_length=150, required=False)
    email = forms.EmailField(label='E-mail', max_length=EMAIL_MAX_LENGTH, required=False,
                             error_messages={'invalid': INVALID_EMAIL})

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data['email'])
        if email and email_taken(email):
            raise ValidationError(EMAIL_EXISTS)
        return email

    def clean(self):
        cleaned = super().clean()
        if not (self.has_error('name') or self.has_error('email')) and \
                not (cleaned.get('name') and cleaned.get('email')):
            raise ValidationError(MANDATORY)
        return cleaned


def make_username(email):
    """A new, unused username from the part of the address before '@' ('john.smith', 'john.smith-2', ...).
    Usernames are used by the project export and import, so they never change afterwards."""
    base = re.sub(r'[^a-z0-9._+-]', '', email.split('@', 1)[0].lower())[:140] or 'user'
    candidate, number = base, 1
    while User.objects.filter(username__iexact=candidate).exists():
        number += 1
        candidate = '%s-%d' % (base, number)
    return candidate


def split_name(name):
    """'Ada King Lovelace' -> ('Ada King', 'Lovelace'); a single word is the first name."""
    first, _, last = name.strip().rpartition(' ')
    return (first.strip(), last) if first.strip() else (last, '')


@require_http_methods(['GET', 'POST'])
def register(request):
    if not settings.REGISTRATION_OPEN:
        raise Http404('Registration is closed')
    if request.user.is_authenticated:
        return redirect('index')
    if request.method == 'POST':
        form = RegistrationForm(request.POST)
        if form.is_valid():
            if not ratelimit.allow('register', request):
                form.add_error(None, TOO_MANY_REGISTRATIONS)
            else:
                email = form.cleaned_data['email']
                first_name, last_name = split_name(form.cleaned_data['name'])
                with transaction.atomic():
                    user = User.objects.create_user(username=make_username(email), email=email,
                                                    first_name=first_name, last_name=last_name)
                    sent = deliver(new_password_message(request, user, new_account=True))
                    if not sent:
                        transaction.set_rollback(True)   # no account without its password: try again later
                if sent:
                    logger.info('Account %s registered', user.get_username())
                    messages.success(request, REGISTERED)
                    return redirect('index')
                form.add_error(None, MAIL_FAILED)
    else:
        form = RegistrationForm()
    return render(request, 'generic_form.html',
                  {'form': form, 'title': 'Register',
                   'sub_title': 'Your password will be sent to your e-mail address.'})


class PasswordResetView(auth_views.PasswordResetView):
    """Django's password reset (link by e-mail), with hourly limits per client and per address."""

    def form_valid(self, form):
        if not ratelimit.allow('password_reset', self.request, form.cleaned_data['email']):
            form.add_error(None, TOO_MANY_RESETS)
            return self.form_invalid(form)
        self.extra_email_context = {'valid_hours': settings.PASSWORD_RESET_TIMEOUT // 3600}
        return super().form_valid(form)
