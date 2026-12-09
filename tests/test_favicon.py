"""
Issue #67: favicon for the Cordet FW Editor.

Every page links the SVG favicon and the ICO fallback, /favicon.ico redirects to the static ICO file,
and the static files are a valid SVG and an ICO holding 16, 32 and 48 px PNG images.
"""

import struct
import xml.etree.ElementTree as ElementTree

import pytest
from django.contrib.staticfiles import finders

from tests.factories import make_user

pytestmark = pytest.mark.django_db

SVG_LINK = '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
ICO_LINK = '<link rel="icon" href="/static/favicon.ico" sizes="16x16 32x32 48x48">'


@pytest.mark.parametrize('url', ['/', '/editor/', '/editor/help/', '/editor/login/'])
def test_anonymous_pages_link_the_favicon(client, url):
    html = client.get(url).content.decode()
    assert SVG_LINK in html
    assert ICO_LINK in html


def test_logged_in_index_links_the_favicon(client):
    client.force_login(make_user('owner'))
    html = client.get('/editor/').content.decode()
    assert SVG_LINK in html
    assert ICO_LINK in html


def test_favicon_ico_redirects_to_the_static_file(client):
    response = client.get('/favicon.ico')
    assert response.status_code == 301
    assert response['Location'] == '/static/favicon.ico'


def test_favicon_svg_is_an_svg_document():
    path = finders.find('favicon.svg')
    assert path is not None
    root = ElementTree.parse(path).getroot()
    assert root.tag == '{http://www.w3.org/2000/svg}svg'
    assert root.get('viewBox') == '0 0 32 32'


def test_favicon_ico_holds_16_32_and_48_px_png_images():
    path = finders.find('favicon.ico')
    assert path is not None
    data = open(path, 'rb').read()
    reserved, kind, count = struct.unpack_from('<HHH', data, 0)
    assert (reserved, kind, count) == (0, 1, 3)
    sizes = []
    for index in range(count):
        width, height, _, _, _, _, length, offset = struct.unpack_from('<BBBBHHII', data, 6 + 16 * index)
        png = data[offset:offset + length]
        assert png[:8] == b'\x89PNG\r\n\x1a\n'
        assert struct.unpack('>II', png[16:24]) == (width, height)
        sizes.append(width)
    assert sizes == [16, 32, 48]
