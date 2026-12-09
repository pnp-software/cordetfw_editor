"""Hourly limits for requests that send an e-mail (registration, password reset), so that the forms cannot
be used to flood mailboxes. Counters live in the 'ratelimit' cache (settings.CACHES)."""

import hashlib

from django.core.cache import caches

WINDOW = 3600                       # seconds; a counter starts with the first counted request
LIMITS = {
    # action: (requests per hour per client IP, requests per hour per e-mail address or None)
    'register': (10, None),         # one account per address anyway
    'password_reset': (10, 3),
}


def _key(action, kind, value):
    return 'rl:%s:%s:%s' % (action, kind, hashlib.sha256(value.encode('utf-8')).hexdigest())


def allow(action, request, address=None):
    """Count one request of 'action' from this client (and for this e-mail address) and return True, or
    return False without counting when an hourly limit is already reached."""
    per_ip, per_address = LIMITS[action]
    counters = [(_key(action, 'ip', request.META.get('REMOTE_ADDR', '')), per_ip)]
    if per_address is not None and address:
        counters.append((_key(action, 'address', address.strip().lower()), per_address))
    cache = caches['ratelimit']
    if any(cache.get(key, 0) >= maximum for key, maximum in counters):
        return False
    for key, _ in counters:
        if not cache.add(key, 1, WINDOW):
            try:
                cache.incr(key)
            except ValueError:          # expired between add() and incr()
                cache.add(key, 1, WINDOW)
    return True
