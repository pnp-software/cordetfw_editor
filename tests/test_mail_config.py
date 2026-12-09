"""
E-mail configuration (required config key EMAIL: the SMTP server) and REGISTRATION_OPEN.
"""

import pytest
from django.core.exceptions import ImproperlyConfigured

from cordetfw_editor import settings as production_settings
from cordetfw_editor.config_helpers import parse_email_settings, parse_registration_open

IONOS = {'HOST': 'smtp.ionos.de', 'PORT': 587, 'USE_TLS': True,
         'HOST_USER': 'noreply@example.com', 'HOST_PASSWORD': 'secret',
         'DEFAULT_FROM_EMAIL': 'Cordet FW Editor <noreply@example.com>'}


# ---------------------------------------------------------------------------
# EMAIL
# ---------------------------------------------------------------------------

def test_email_is_required():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        parse_email_settings({})
    assert str(excinfo.value).startswith('EMAIL in the config file: the key is required (the editor e-mails '
                                         'generated passwords)')


def test_email_full_config():
    config = {'EMAIL': dict(IONOS, TIMEOUT=5, SERVER_EMAIL='errors@example.com',
                            REPLY_TO=' support@example.com ', ADMINS=[['PnP Admin', 'admin@example.com']])}
    assert parse_email_settings(config) == {
        'EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
        'EMAIL_HOST': 'smtp.ionos.de',
        'EMAIL_PORT': 587,
        'EMAIL_HOST_USER': 'noreply@example.com',
        'EMAIL_HOST_PASSWORD': 'secret',
        'EMAIL_USE_TLS': True,
        'EMAIL_USE_SSL': False,
        'EMAIL_TIMEOUT': 5,
        'DEFAULT_FROM_EMAIL': 'Cordet FW Editor <noreply@example.com>',
        'SERVER_EMAIL': 'errors@example.com',
        'EMAIL_REPLY_TO': ['support@example.com'],
        'ADMINS': [('PnP Admin', 'admin@example.com')],
    }


def test_email_defaults():
    result = parse_email_settings({'EMAIL': {'HOST': 'smtp.example.com', 'DEFAULT_FROM_EMAIL': 'a@example.com'}})
    assert result['EMAIL_PORT'] == 587
    assert result['EMAIL_USE_TLS'] is False and result['EMAIL_USE_SSL'] is False
    assert result['EMAIL_HOST_USER'] == '' and result['EMAIL_HOST_PASSWORD'] == ''
    assert result['EMAIL_TIMEOUT'] == 10
    assert result['SERVER_EMAIL'] == 'a@example.com'
    assert result['EMAIL_REPLY_TO'] == []
    assert result['ADMINS'] == []


def test_email_ssl_port_465():
    result = parse_email_settings({'EMAIL': dict(IONOS, PORT=465, USE_TLS=False, USE_SSL=True)})
    assert (result['EMAIL_PORT'], result['EMAIL_USE_TLS'], result['EMAIL_USE_SSL']) == (465, False, True)


@pytest.mark.parametrize('email, fragment', [
    ('smtp.example.com', 'must be an object'),
    ({**IONOS, 'PASSWORD': 'x'}, 'unknown key(s) PASSWORD'),
    ({k: v for k, v in IONOS.items() if k != 'HOST'}, 'HOST is required'),
    ({**IONOS, 'HOST': '  '}, 'HOST is required'),
    ({k: v for k, v in IONOS.items() if k != 'DEFAULT_FROM_EMAIL'}, 'DEFAULT_FROM_EMAIL is required'),
    ({**IONOS, 'HOST_PASSWORD': 1234}, 'HOST_PASSWORD must be a string'),
    ({**IONOS, 'PORT': '587'}, 'PORT must be a port number'),
    ({**IONOS, 'PORT': True}, 'PORT must be a port number'),
    ({**IONOS, 'PORT': 0}, 'PORT must be a port number'),
    ({**IONOS, 'PORT': 70000}, 'PORT must be a port number'),
    ({**IONOS, 'USE_TLS': 'yes'}, 'USE_TLS must be true or false'),
    ({**IONOS, 'USE_SSL': True}, 'USE_TLS and USE_SSL cannot both be true'),
    ({**IONOS, 'TIMEOUT': 0}, 'TIMEOUT must be a positive number'),
    ({**IONOS, 'ADMINS': ['admin@example.com']}, 'ADMINS must be a list of [name, e-mail address] pairs'),
    ({**IONOS, 'ADMINS': [['Admin', '']]}, 'ADMINS must be a list of [name, e-mail address] pairs'),
])
def test_email_invalid_values_are_rejected(email, fragment):
    with pytest.raises(ImproperlyConfigured) as excinfo:
        parse_email_settings({'EMAIL': email})
    assert str(excinfo.value).startswith('EMAIL in the config file: ')
    assert fragment in str(excinfo.value)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_production_settings_take_the_smtp_server_from_the_config():
    # settings_test replaces only the backend by locmem afterwards
    assert production_settings.EMAIL_BACKEND == 'django.core.mail.backends.smtp.EmailBackend'
    assert (production_settings.EMAIL_HOST, production_settings.EMAIL_PORT) == ('smtp.example.invalid', 587)
    assert production_settings.DEFAULT_FROM_EMAIL == 'Cordet FW Editor <noreply@example.com>'
    assert production_settings.EMAIL_REPLY_TO == []
    assert production_settings.REGISTRATION_OPEN is False


# ---------------------------------------------------------------------------
# REGISTRATION_OPEN
# ---------------------------------------------------------------------------

def test_registration_open_default_false():
    assert parse_registration_open({}) is False


def test_registration_open_true():
    assert parse_registration_open({'REGISTRATION_OPEN': True}) is True


@pytest.mark.parametrize('value', ['yes', 1, None])
def test_registration_open_must_be_boolean(value):
    with pytest.raises(ImproperlyConfigured, match='REGISTRATION_OPEN in the config file must be true or false'):
        parse_registration_open({'REGISTRATION_OPEN': value})
