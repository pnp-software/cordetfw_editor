"""
Self-registration (editor/registration.py): name + e-mail address, the generated password arrives by e-mail,
as in FW Profile Editor. Also the hourly limits of registration and of the password reset e-mail.
"""

import logging
import re

import pytest
from django.contrib.auth.models import User
from django.test import Client

from editor.registration import make_username, split_name
from tests.factories import PASSWORD, make_project, make_user
from tests.smtp import use_unreachable_smtp_server

pytestmark = pytest.mark.django_db

REGISTER_URL = '/editor/register/'
RESET_URL = '/editor/password_reset/'
PASSWORD_LINE = re.compile(r'^password: ([a-z]+)$', re.MULTILINE)


@pytest.fixture
def registration_open(settings):
    settings.REGISTRATION_OPEN = True


def register(client, name='Ada Lovelace', email='ada@example.com', **extra):
    return client.post(REGISTER_URL, {'name': name, 'email': email}, **extra)


def form_errors(response):
    form = response.context['form']
    return {field: list(errors) for field, errors in form.errors.items()}


# ---------------------------------------------------------------------------
# Closed (default) and open
# ---------------------------------------------------------------------------

def test_closed_by_default(client):
    assert client.get(REGISTER_URL).status_code == 404
    assert register(client).status_code == 404
    assert not User.objects.exists()
    content = client.get('/editor/').content.decode()
    assert 'href="mailto:pnp-software@pnp-software.com"' in content
    assert REGISTER_URL not in content


def test_open_index_links_to_registration(client, registration_open):
    content = client.get('/editor/').content.decode()
    assert 'href="%s"' % REGISTER_URL in content
    assert 'request access' not in content


def test_form_fields(client, registration_open):
    response = client.get(REGISTER_URL)
    assert response.status_code == 200
    content = response.content.decode()
    assert '<h2 class="my-3">Register</h2>' in content
    assert 'Your password will be sent to your e-mail address.' in content
    assert list(response.context['form'].fields) == ['name', 'email']
    assert [f.label for f in response.context['form']] == ['Your Name', 'E-mail']


def test_logged_in_user_is_sent_to_the_index(client, registration_open):
    client.force_login(make_user('alice'))
    response = client.get(REGISTER_URL)
    assert response.status_code == 302 and response['Location'] == '/editor/'


def test_other_methods_are_not_allowed(client, registration_open):
    assert client.put(REGISTER_URL).status_code == 405


# ---------------------------------------------------------------------------
# Successful registration
# ---------------------------------------------------------------------------

def test_registration_creates_account_and_sends_password(client, registration_open, mailoutbox):
    response = register(client, name='  Ada King Lovelace ', email='Ada.Lovelace@Example.COM')
    assert response.status_code == 302
    assert response['Location'] == '/editor/'

    user = User.objects.get()
    assert (user.username, user.email, user.first_name, user.last_name) == \
        ('ada.lovelace', 'Ada.Lovelace@example.com', 'Ada King', 'Lovelace')
    assert user.is_active and not user.is_staff and not user.is_superuser
    assert user.last_login is None

    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.subject == 'Your password for Cordet FW Editor'
    assert message.to == ['Ada.Lovelace@example.com']
    password = PASSWORD_LINE.search(message.body).group(1)
    assert message.body == (
        'Dear Ada King Lovelace,\n'
        '\n'
        'your account for Cordet FW Editor has been set up.\n'
        'Please log in at http://testserver/editor/ using the following:\n'
        '\n'
        'e-mail: Ada.Lovelace@example.com\n'
        'username: ada.lovelace\n'
        'password: %s\n'
        '\n'
        'You can change your password after logging in: http://testserver/editor/change_password\n'
        '\n'
        'Feel free to reply to this email if you have any question.\n'
        '\n'
        'Cordet FW Editor team\n' % password)

    page = client.get('/editor/')
    assert [str(m) for m in page.context['messages']] == ['Registration successful. Check your email for password']

    response = client.post('/editor/login/', {'username': 'ada.lovelace@example.com', 'password': password})
    assert response.status_code == 302
    assert client.session['_auth_user_id'] == str(user.pk)


def test_new_account_sees_no_projects(client, registration_open, mailoutbox):
    make_project(make_user('owner'), name='Secret')
    register(client)
    password = PASSWORD_LINE.search(mailoutbox[0].body).group(1)
    client.post('/editor/login/', {'username': 'ada@example.com', 'password': password})
    response = client.get('/editor/')
    assert response.context['list_of_projects'] == []
    assert 'Secret' not in response.content.decode()


# ---------------------------------------------------------------------------
# Rejected registrations (messages as in FW Profile Editor)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('name, email, errors', [
    ('', 'ada@example.com', {'__all__': ['Both fields are mandatory and cannot be empty']}),
    ('Ada', '', {'__all__': ['Both fields are mandatory and cannot be empty']}),
    ('   ', '  ', {'__all__': ['Both fields are mandatory and cannot be empty']}),
    ('Ada', 'not-an-address', {'email': ['Invalid e-mail address']}),
    ('Ada', 'a@example.com, b@example.com', {'email': ['Invalid e-mail address']}),
    ('Ada', 'ALICE@example.com', {'email': ['Username (email) already exists']}),
    ('A' * 151, 'ada@example.com', {'name': ['Ensure this value has at most 150 characters (it has 151).']}),
])
def test_rejected_registrations(client, registration_open, mailoutbox, name, email, errors):
    make_user('alice')
    response = register(client, name=name, email=email)
    assert response.status_code == 200
    assert form_errors(response) == errors
    assert list(User.objects.values_list('username', flat=True)) == ['alice']
    assert mailoutbox == []


def test_errors_are_shown_on_the_page(client, registration_open):
    content = register(client, name='', email='').content.decode()
    assert 'Both fields are mandatory and cannot be empty' in content


def test_no_account_when_the_email_cannot_be_sent(client, registration_open, settings, caplog):
    use_unreachable_smtp_server(settings)
    with caplog.at_level(logging.INFO):
        response = register(client)
    assert response.status_code == 200
    assert form_errors(response) == {
        '__all__': ['The e-mail with your password could not be sent. Please try again later.']}
    assert not User.objects.exists()
    assert [r.getMessage() for r in caplog.records if r.name.startswith('editor')] == [
        'The password e-mail to ada@example.com could not be sent']
    assert 'password:' not in caplog.text          # nothing of the message body (with the password) is logged


# ---------------------------------------------------------------------------
# Username and name
# ---------------------------------------------------------------------------

def test_username_collisions_ignore_letter_case(client, registration_open):
    User.objects.create_user('Ada', email='first@example.com')
    User.objects.create_user('ada-2', email='second@example.com')
    register(client, email='ada@example.com')
    assert User.objects.get(email='ada@example.com').username == 'ada-3'


@pytest.mark.parametrize('email, username', [
    ('John.Smith@example.com', 'john.smith'),
    ('j+tag_1-x@example.com', 'j+tag_1-x'),
    ("o'brien@example.com", 'obrien'),
    ("#!$%&@example.com", 'user'),
    ('x' * 200 + '@example.com', 'x' * 140),
])
def test_make_username(email, username):
    assert make_username(email) == username


@pytest.mark.parametrize('name, parts', [
    ('Ada Lovelace', ('Ada', 'Lovelace')),
    ('Ada King Lovelace', ('Ada King', 'Lovelace')),
    ('Ada   Lovelace', ('Ada', 'Lovelace')),
    ('Ada', ('Ada', '')),
])
def test_split_name(name, parts):
    assert split_name(name) == parts


# ---------------------------------------------------------------------------
# Hourly limits
# ---------------------------------------------------------------------------

def test_registrations_per_client_are_limited(registration_open, mailoutbox):
    client = Client(REMOTE_ADDR='192.0.2.1')
    for n in range(10):
        assert register(client, email='user%d@example.com' % n).status_code == 302
    response = register(client, email='user10@example.com')
    assert form_errors(response) == {
        '__all__': ['Too many registrations from your network. Please try again later.']}
    assert User.objects.count() == 10
    assert len(mailoutbox) == 10
    # another client is not affected
    assert register(Client(REMOTE_ADDR='192.0.2.2'), email='user10@example.com').status_code == 302


def test_rejected_registrations_do_not_count(registration_open):
    client = Client(REMOTE_ADDR='192.0.2.1')
    for _ in range(12):
        register(client, name='', email='')
    assert register(client).status_code == 302


def test_password_reset_requests_per_address_are_limited(mailoutbox):
    make_user('alice')
    client = Client(REMOTE_ADDR='192.0.2.1')
    for _ in range(3):
        assert client.post(RESET_URL, {'email': 'alice@example.com'}).status_code == 302
    response = client.post(RESET_URL, {'email': 'ALICE@example.com'})
    assert response.status_code == 200
    assert 'Too many password reset requests. Please try again later.' in response.content.decode()
    assert len(mailoutbox) == 3
    # the limit is per address: another address from the same client still works
    make_user('bob')
    assert client.post(RESET_URL, {'email': 'bob@example.com'}).status_code == 302
    assert len(mailoutbox) == 4


def test_password_reset_requests_per_client_are_limited(mailoutbox):
    client = Client(REMOTE_ADDR='192.0.2.1')
    for n in range(10):            # unknown addresses count too: the response must not tell them apart
        assert client.post(RESET_URL, {'email': 'nobody%d@example.com' % n}).status_code == 302
    make_user('alice')
    response = client.post(RESET_URL, {'email': 'alice@example.com'})
    assert response.status_code == 200
    assert 'Too many password reset requests. Please try again later.' in response.content.decode()
    assert mailoutbox == []


def test_password_reset_email_states_the_validity(mailoutbox, settings):
    settings.PASSWORD_RESET_TIMEOUT = 3600
    make_user('alice')
    Client().post(RESET_URL, {'email': 'alice@example.com'})
    assert 'To choose a new password, open the link below within 1 hour:' in mailoutbox[0].body


def test_old_password_still_works_after_a_reset_request(mailoutbox):
    make_user('alice')
    client = Client()
    client.post(RESET_URL, {'email': 'alice@example.com'})
    response = client.post('/editor/login/', {'username': 'alice', 'password': PASSWORD})
    assert response.status_code == 302
