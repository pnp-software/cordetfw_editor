"""A real SMTP server that is down, for the tests of e-mails that cannot be sent (no mock: Django's SMTP backend
really connects and fails)."""

import socket


def use_unreachable_smtp_server(settings):
    """Point the real SMTP backend at a local port where nothing listens: every send fails with a refused
    connection. 'settings' is the pytest-django fixture, so the change ends with the test."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    settings.EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    settings.EMAIL_HOST = '127.0.0.1'
    settings.EMAIL_PORT = port
    settings.EMAIL_USE_TLS = False
    settings.EMAIL_USE_SSL = False
    settings.EMAIL_TIMEOUT = 5
