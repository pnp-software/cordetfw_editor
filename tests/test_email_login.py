"""
Login with the e-mail address of the account as well as with the username (editor/auth_backends.py), in the
editor and in /pnpAdmin/.
"""

import pytest
from axes.models import AccessAttempt
from django.contrib.auth.models import User
from django.test import Client, RequestFactory

from editor.auth_backends import axes_username
from tests.factories import PASSWORD, make_user

pytestmark = pytest.mark.django_db

LOGIN_URL = '/editor/login/'
FAILED = "Your username or e-mail and password didn't match. Please try again."


def login(client, username, password=PASSWORD):
    return client.post(LOGIN_URL, {'username': username, 'password': password})


def logged_in_as(client):
    return client.session.get('_auth_user_id')


@pytest.mark.parametrize('typed', ['alice@example.com', 'Alice@Example.COM', '  alice@example.com  ', 'alice'])
def test_login_with_email_or_username(client, typed):
    alice = make_user('alice')
    response = login(client, typed)
    assert response.status_code == 302
    assert response['Location'] == '/editor'
    assert logged_in_as(client) == str(alice.pk)


def test_login_form_label():
    response = Client().get(LOGIN_URL)
    assert response.context['form'].fields['username'].label == 'Username or e-mail'


@pytest.mark.parametrize('typed, password', [
    ('alice@example.com', 'wrong-password'),
    ('nobody@example.com', PASSWORD),
    ('alice@example.org', PASSWORD),
])
def test_failed_email_login(client, typed, password):
    make_user('alice')
    response = login(client, typed, password)
    assert response.status_code == 200
    assert FAILED in response.content.decode()
    assert logged_in_as(client) is None


def test_inactive_account_cannot_log_in_with_email(client):
    alice = make_user('alice')
    alice.is_active = False
    alice.save()
    assert login(client, 'alice@example.com').status_code == 200
    assert logged_in_as(client) is None


def test_address_of_several_accounts_is_refused(client):
    make_user('alice')
    User.objects.create_user('alice2', email='ALICE@example.com', password='other-password-456')
    assert login(client, 'alice@example.com').status_code == 200
    assert login(client, 'alice@example.com', 'other-password-456').status_code == 200
    assert logged_in_as(client) is None
    assert login(client, 'alice2', 'other-password-456').status_code == 302     # the username still works


def test_username_containing_at_sign_still_works(client):
    legacy = User.objects.create_user('bob@legacy', email='bob@example.com', password=PASSWORD)
    assert login(client, 'bob@legacy').status_code == 302
    assert logged_in_as(client) == str(legacy.pk)


def test_long_email_address(client):
    email = 'a' * 60 + '@' + 'b' * 180 + '.com'
    user = User.objects.create_user('longaddress', email=email, password=PASSWORD)
    assert login(client, email).status_code == 302
    assert logged_in_as(client) == str(user.pk)


def test_failed_email_login_does_not_also_try_the_username(client):
    # Once an account has the address, only EmailBackend checks the password (one password hash, like an
    # unknown address): an account whose username is that address is not tried with the same value.
    make_user('alice')
    User.objects.create_user('alice@example.com', email='other@example.com', password='other-password-456')
    assert login(client, 'alice@example.com', 'other-password-456').status_code == 200
    assert logged_in_as(client) is None


def test_failed_email_login_is_counted_by_axes(client):
    make_user('alice')
    login(client, 'Alice@Example.com', 'wrong-password')
    attempt = AccessAttempt.objects.get()
    assert attempt.username == 'alice@example.com'
    assert attempt.failures_since_start == 1


def test_lockout_by_username_counts_letter_case_variants_together(client, settings):
    settings.AXES_LOCKOUT_PARAMETERS = ['username']
    make_user('alice')
    statuses = [login(Client(REMOTE_ADDR='192.0.2.%d' % n), typed, 'bad').status_code
                for n, typed in enumerate(['alice@example.com', 'ALICE@example.com', ' Alice@Example.com'], 1)]
    assert statuses == [200, 200, 429]
    assert login(Client(REMOTE_ADDR='192.0.2.9'), 'alice@example.com').status_code == 429


def test_admin_login_with_email():
    make_user('root', is_staff=True, is_superuser=True)
    client = Client()
    response = client.post('/pnpAdmin/login/?next=/pnpAdmin/',
                           {'username': 'root@example.com', 'password': PASSWORD, 'next': '/pnpAdmin/'})
    assert response.status_code == 302
    assert client.get('/pnpAdmin/').status_code == 200


def test_axes_username_normalises_the_typed_value():
    request = RequestFactory().post(LOGIN_URL, {'username': ' Ada@Example.COM '})
    assert axes_username(request, None) == 'ada@example.com'
    assert axes_username(request, {'username': ' Bob '}) == 'bob'
    assert axes_username(RequestFactory().post(LOGIN_URL, {}), None) is None
