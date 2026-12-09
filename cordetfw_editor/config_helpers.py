"""Parsing and validation of keys of /etc/dj_cordetfw_config.json (kept import-light
so that it can be unit-tested without importing the settings module)."""

import hashlib

from django.core.exceptions import ImproperlyConfigured

AXES_LOCKOUT_PARAMETER_NAMES = ('ip_address', 'username', 'user_agent')


def parse_axes_lockout_parameters(config):
    """Return the validated AXES_LOCKOUT_PARAMETERS value from the config dict, or None when the
    optional key is absent (the caller then leaves the setting alone: axes default, IP only).

    Shape: non-empty list whose items are either a parameter name (lock when ANY such item
    reaches the failure limit) or a non-empty list of names (lock on that COMBINATION)."""
    if 'AXES_LOCKOUT_PARAMETERS' not in config:
        return None
    value = config['AXES_LOCKOUT_PARAMETERS']
    allowed = ', '.join(AXES_LOCKOUT_PARAMETER_NAMES)
    problem = ('AXES_LOCKOUT_PARAMETERS in the config file must be a non-empty list of strings or of '
               'non-empty lists of strings, each one of: %s (e.g. ["ip_address", "username"]); got %r'
               % (allowed, value))
    if not isinstance(value, list) or not value:
        raise ImproperlyConfigured(problem)
    for item in value:
        names = item if isinstance(item, list) else [item]
        if not names or any(not isinstance(n, str) or n not in AXES_LOCKOUT_PARAMETER_NAMES for n in names):
            raise ImproperlyConfigured(problem)
    return value


SESSION_COOKIE_AGE_MIN = 300                   # 5 minutes
SESSION_COOKIE_AGE_MAX = 365 * 24 * 3600       # one year


def parse_session_cookie_age(config):
    """Return the validated SESSION_COOKIE_AGE (seconds) from the config dict, or None when the optional
    key is absent (the caller then leaves Django's default of two weeks)."""
    if 'SESSION_COOKIE_AGE' not in config:
        return None
    value = config['SESSION_COOKIE_AGE']
    if isinstance(value, bool) or not isinstance(value, int) or \
            not SESSION_COOKIE_AGE_MIN <= value <= SESSION_COOKIE_AGE_MAX:
        raise ImproperlyConfigured('SESSION_COOKIE_AGE in the config file must be a whole number of seconds '
                                   'between %d and %d (e.g. 28800 for 8 hours); got %r'
                                   % (SESSION_COOKIE_AGE_MIN, SESSION_COOKIE_AGE_MAX, value))
    return value


# Keys that must never be used with DEBUG off: the placeholder of the tracked dj_cordetfw_config.json
# (tryout / development only) and the key that was tracked there before (tracked-dev-secret-key).
INSECURE_KEY_PREFIX = 'insecure-dev-only-'
_RETIRED_KEY_SHA256 = '20aa62c61ddc42dd4cbe6bba621862707b8dacd4d66354627f2b9c202a7b3986'


def check_secret_key(secret_key, debug):
    """Refuse to start with a development placeholder (or the retired tracked) SECURE_KEY unless
    DEBUG is on. Returns the key."""
    insecure = (not isinstance(secret_key, str) or secret_key.startswith(INSECURE_KEY_PREFIX)
                or hashlib.sha256(secret_key.encode()).hexdigest() == _RETIRED_KEY_SHA256)
    if insecure and not debug:
        raise ImproperlyConfigured(
            'SECURE_KEY in the config file is a development placeholder or a published key; '
            'set a private random SECURE_KEY (and keep DEBUG false) for any non-development use')
    return secret_key


EMAIL_KEYS = ('HOST', 'PORT', 'USE_TLS', 'USE_SSL', 'HOST_USER', 'HOST_PASSWORD', 'TIMEOUT',
              'DEFAULT_FROM_EMAIL', 'SERVER_EMAIL', 'REPLY_TO', 'ADMINS')


def parse_email_settings(config):
    """Return the Django e-mail settings (a dict of setting name -> value) for the required config key EMAIL:
    the SMTP server that sends the generated passwords and the password reset links."""

    def bad(problem):
        raise ImproperlyConfigured('EMAIL in the config file: ' + problem)

    if 'EMAIL' not in config:
        bad('the key is required (the editor e-mails generated passwords), e.g. {"HOST": "smtp.ionos.de", '
            '"PORT": 587, "USE_TLS": true, "HOST_USER": "...", "HOST_PASSWORD": "...", "DEFAULT_FROM_EMAIL": "..."}')
    value = config['EMAIL']

    if not isinstance(value, dict):
        bad('must be an object, e.g. {"HOST": "smtp.ionos.de", "PORT": 587, "USE_TLS": true, '
            '"HOST_USER": "...", "HOST_PASSWORD": "...", "DEFAULT_FROM_EMAIL": "..."}; got %r' % (value,))
    unknown = sorted(set(value) - set(EMAIL_KEYS))
    if unknown:
        bad('unknown key(s) %s; allowed: %s' % (', '.join(unknown), ', '.join(EMAIL_KEYS)))
    for key in ('HOST', 'DEFAULT_FROM_EMAIL'):
        if not isinstance(value.get(key), str) or not value[key].strip():
            bad('%s is required and must be a non-empty string' % key)
    for key in ('HOST_USER', 'HOST_PASSWORD', 'SERVER_EMAIL', 'REPLY_TO'):
        if key in value and not isinstance(value[key], str):
            bad('%s must be a string' % key)
    port = value.get('PORT', 587)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        bad('PORT must be a port number (587 with USE_TLS, 465 with USE_SSL); got %r' % (port,))
    for key in ('USE_TLS', 'USE_SSL'):
        if key in value and not isinstance(value[key], bool):
            bad('%s must be true or false; got %r' % (key, value[key]))
    use_tls, use_ssl = value.get('USE_TLS', False), value.get('USE_SSL', False)
    if use_tls and use_ssl:
        bad('USE_TLS and USE_SSL cannot both be true (port 587: USE_TLS, port 465: USE_SSL)')
    timeout = value.get('TIMEOUT', 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        bad('TIMEOUT must be a positive number of seconds; got %r' % (timeout,))
    admins = value.get('ADMINS', [])
    if not isinstance(admins, list) or any(
            not isinstance(a, list) or len(a) != 2 or not all(isinstance(s, str) and s for s in a)
            for a in admins):
        bad('ADMINS must be a list of [name, e-mail address] pairs, e.g. [["PnP Admin", "admin@example.com"]]; '
            'got %r' % (admins,))
    reply_to = value.get('REPLY_TO', '').strip()
    return {
        'EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
        'EMAIL_HOST': value['HOST'].strip(),
        'EMAIL_PORT': port,
        'EMAIL_HOST_USER': value.get('HOST_USER', ''),
        'EMAIL_HOST_PASSWORD': value.get('HOST_PASSWORD', ''),
        'EMAIL_USE_TLS': use_tls,
        'EMAIL_USE_SSL': use_ssl,
        'EMAIL_TIMEOUT': timeout,
        'DEFAULT_FROM_EMAIL': value['DEFAULT_FROM_EMAIL'].strip(),
        'SERVER_EMAIL': value.get('SERVER_EMAIL', '').strip() or value['DEFAULT_FROM_EMAIL'].strip(),
        'EMAIL_REPLY_TO': [reply_to] if reply_to else [],
        'ADMINS': [tuple(a) for a in admins],
    }


def parse_registration_open(config):
    """Return the optional config key REGISTRATION_OPEN (true: anyone can create an account at
    /editor/register/ and gets a generated password by e-mail). Absent = false."""
    value = config.get('REGISTRATION_OPEN', False)
    if not isinstance(value, bool):
        raise ImproperlyConfigured('REGISTRATION_OPEN in the config file must be true or false; got %r' % (value,))
    return value
