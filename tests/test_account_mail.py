"""
Generated passwords sent by e-mail (editor/account_mail.py) and the user admin of /pnpAdmin/ (editor/admin.py):
adding an account without a password and the action "Send new password".
"""

import logging
import re

import pytest
from django.contrib.auth.models import User
from django.core.mail import EmailMessage
from django.test import Client

from editor import account_mail
from tests.factories import PASSWORD, make_user
from tests.smtp import use_unreachable_smtp_server

pytestmark = pytest.mark.django_db

ADD_URL = '/pnpAdmin/auth/user/add/'
CHANGELIST_URL = '/pnpAdmin/auth/user/'
PASSWORD_LINE = re.compile(r'^password: ([a-z]+)$', re.MULTILINE)


@pytest.fixture
def admin_client():
    make_user('root', is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(User.objects.get(username='root'))
    return client


def password_from(message):
    return PASSWORD_LINE.search(message.body).group(1)


def logs_in(username, password):
    client = Client()
    response = client.post('/editor/login/', {'username': username, 'password': password})
    return response.status_code == 302 and '_auth_user_id' in client.session


def page_messages(response):
    return [str(m) for m in response.context['messages']]


# ---------------------------------------------------------------------------
# Generated password and e-mail text
# ---------------------------------------------------------------------------

def test_generated_password_shape():
    passwords = [account_mail.generate_password() for _ in range(50)]
    assert all(re.fullmatch(r'([bcdfghjklmnprstvxz][aeiou]){6}', p) for p in passwords)
    assert len(set(passwords)) == 50


def test_new_account_email_exact(rf):
    user = User.objects.create_user('ada', email='ada@example.com', first_name='Ada', last_name='Lovelace')
    message = account_mail.new_password_message(rf.get('/'), user, new_account=True)
    assert message.subject == 'Your password for Cordet FW Editor'
    assert message.to == ['ada@example.com']
    assert message.from_email == 'Cordet FW Editor <noreply@example.com>'      # EMAIL of the test config
    assert message.reply_to == []
    password = password_from(message)
    assert PASSWORD_LINE.sub('password: <PASSWORD>', message.body) == (
        'Dear Ada Lovelace,\n'
        '\n'
        'your account for Cordet FW Editor has been set up.\n'
        'Please log in at http://testserver/editor/ using the following:\n'
        '\n'
        'e-mail: ada@example.com\n'
        'username: ada\n'
        'password: <PASSWORD>\n'
        '\n'
        'You can change your password after logging in: http://testserver/editor/change_password\n'
        '\n'
        'Feel free to reply to this email if you have any question.\n'
        '\n'
        'Cordet FW Editor team\n')
    user.refresh_from_db()
    assert user.check_password(password)


def test_new_password_email_for_existing_account(rf, settings):
    settings.EMAIL_REPLY_TO = ['support@example.com']
    user = make_user('bob')
    message = account_mail.new_password_message(rf.get('/'), user, new_account=False)
    assert message.body.startswith('Dear bob,\n\na new password for your Cordet FW Editor account has been '
                                   'generated.\n')
    assert message.reply_to == ['support@example.com']
    user.refresh_from_db()
    assert not user.check_password(PASSWORD)
    assert user.check_password(password_from(message))


def test_new_password_requires_an_email_address(rf):
    user = User.objects.create_user('noaddress', password=PASSWORD)
    with pytest.raises(ValueError):
        account_mail.new_password_message(rf.get('/'), user, new_account=False)
    user.refresh_from_db()
    assert user.check_password(PASSWORD)


def test_deliver_logs_failure_without_content(settings, caplog):
    use_unreachable_smtp_server(settings)
    message = EmailMessage('Subject', 'password: kobazemirotu', to=['ada@example.com'])
    with caplog.at_level(logging.ERROR, logger='editor.account_mail'):
        assert account_mail.deliver(message) is False
    assert [r.getMessage() for r in caplog.records] == ['The password e-mail to ada@example.com could not be sent']
    assert 'kobazemirotu' not in caplog.text


def test_email_taken_ignores_letter_case_and_excluded_account():
    user = make_user('ada')
    assert account_mail.email_taken('ADA@Example.com')
    assert not account_mail.email_taken('ADA@Example.com', exclude_pk=user.pk)
    assert not account_mail.email_taken('other@example.com')


# ---------------------------------------------------------------------------
# Adding an account in /pnpAdmin/
# ---------------------------------------------------------------------------

def test_add_form_has_no_password_fields(admin_client):
    content = admin_client.get(ADD_URL).content.decode()
    assert 'name="email"' in content and 'name="first_name"' in content
    assert 'password1' not in content and 'usable_password' not in content
    assert 'A password is generated and sent to the e-mail address of the new account.' in content


def test_add_account_sends_generated_password(admin_client, mailoutbox):
    response = admin_client.post(ADD_URL, {'username': 'ada', 'email': 'Ada@Example.COM',
                                           'first_name': 'Ada', 'last_name': 'Lovelace'}, follow=True)
    assert response.status_code == 200
    user = User.objects.get(username='ada')
    assert user.email == 'Ada@example.com'
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.to == ['Ada@example.com']
    assert message.body.startswith('Dear Ada Lovelace,\n\nyour account for Cordet FW Editor has been set up.\n')
    assert 'The password was sent to Ada@example.com.' in page_messages(response)
    password = password_from(message)
    assert logs_in('ada', password)
    assert logs_in('ada@example.com', password)


@pytest.mark.parametrize('data, field, error', [
    ({'username': 'ada', 'email': ''}, 'email', 'This field is required.'),
    ({'username': 'ada', 'email': 'ALICE@example.com'}, 'email',
     'An account with this e-mail address already exists.'),
    ({'username': 'Alice', 'email': 'ada@example.com'}, 'username', 'A user with that username already exists.'),
])
def test_add_account_rejects_missing_or_taken_values(admin_client, mailoutbox, data, field, error):
    make_user('alice')
    response = admin_client.post(ADD_URL, dict({'first_name': '', 'last_name': ''}, **data))
    assert response.status_code == 200
    assert response.context['adminform'].form.errors[field] == [error]
    assert not User.objects.filter(username=data['username']).exists()
    assert mailoutbox == []


def test_add_account_when_the_email_cannot_be_sent(admin_client, settings):
    use_unreachable_smtp_server(settings)
    response = admin_client.post(ADD_URL, {'username': 'ada', 'email': 'ada@example.com',
                                           'first_name': '', 'last_name': ''}, follow=True)
    assert User.objects.filter(username='ada').exists()
    assert ('The account was saved, but the e-mail with the password could not be sent to ada@example.com. '
            'Use the action "Send new password" to try again.') in page_messages(response)


def test_change_form_rejects_an_email_of_another_account(admin_client):
    make_user('alice')
    bob = make_user('bob')
    url = '/pnpAdmin/auth/user/%d/change/' % bob.pk
    data = {'username': 'bob', 'email': 'Alice@example.com', 'first_name': '', 'last_name': '',
            'is_active': 'on', 'date_joined_0': '2024-01-15', 'date_joined_1': '10:30:00'}
    response = admin_client.post(url, data)
    assert response.status_code == 200
    assert response.context['adminform'].form.errors['email'] == [
        'An account with this e-mail address already exists.']
    data['email'] = 'BOB@example.com'           # its own address in another letter case is fine
    assert admin_client.post(url, data).status_code == 302


def test_changelist_columns(admin_client):
    content = admin_client.get(CHANGELIST_URL).content.decode()
    for column in ('column-email', 'column-is_active', 'column-date_joined', 'column-last_login'):
        assert column in content


# ---------------------------------------------------------------------------
# Action "Send new password"
# ---------------------------------------------------------------------------

def send_new_password(client, *users):
    return client.post(CHANGELIST_URL, {'action': 'send_new_password',
                                        '_selected_action': [u.pk for u in users]}, follow=True)


def test_action_sends_new_passwords(admin_client, mailoutbox):
    alice, bob = make_user('alice'), make_user('bob')
    noaddress = User.objects.create_user('noaddress', password=PASSWORD)
    response = send_new_password(admin_client, alice, bob, noaddress)
    assert sorted(m.to[0] for m in mailoutbox) == ['alice@example.com', 'bob@example.com']
    assert page_messages(response) == ['A new password was sent to: alice, bob.',
                                       'No e-mail address, nothing sent: noaddress.']
    for message in mailoutbox:
        username = message.to[0].split('@')[0]
        assert message.body.startswith('Dear %s,\n\na new password for your Cordet FW Editor account' % username)
        assert not logs_in(username, PASSWORD)
        assert logs_in(username, password_from(message))
    assert logs_in('noaddress', PASSWORD)


def test_action_keeps_the_old_password_when_the_email_cannot_be_sent(admin_client, settings):
    alice = make_user('alice')
    use_unreachable_smtp_server(settings)
    response = send_new_password(admin_client, alice)
    assert page_messages(response) == ['The e-mail could not be sent, the password is unchanged: alice.']
    assert logs_in('alice', PASSWORD)


def test_action_on_own_account_keeps_the_admin_logged_in(admin_client, mailoutbox):
    send_new_password(admin_client, User.objects.get(username='root'))
    assert len(mailoutbox) == 1
    assert admin_client.get('/pnpAdmin/').status_code == 200


def test_staff_without_user_permissions_cannot_open_the_user_list():
    staff = make_user('staff', is_staff=True)
    client = Client()
    client.force_login(staff)
    assert client.get(CHANGELIST_URL).status_code == 403
