"""
GitHub #76 / s-data-string (option 1): a missing `s_data` is stored as the empty JSON object `{}`, not as the JSON
string `"{}"`. The edit form always sends the hidden `s_data` field; an edit request without it (or with `null`, which
the form shows after such a request failed validation) stored the string. Items that already store the string keep it
(no data migration); every read path accepts both forms.
"""
from html.parser import HTMLParser

import pytest

from editor.models import SpecItem
from tests.factories import make_project, make_spec_item, make_user


def edit_url(item):
    return '/editor/%s/%d/0/%d/Sel_All/0/edit_spec_item' % (item.cat, item.project_id, item.id)


class _FormFields(HTMLParser):
    """The values a browser sends for each POST form of a page (enabled controls only)."""

    def __init__(self):
        super().__init__()
        self.forms, self.data, self._form, self._select, self._textarea = [], {}, False, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'form' and (a.get('method') or '').lower() == 'post':
            self._form, self.data = True, {}
        if not self._form or 'disabled' in a:
            return
        if tag == 'input' and a.get('name') and a.get('type') not in ('submit', 'button', 'file'):
            if a.get('type') not in ('checkbox', 'radio') or 'checked' in a:
                self.data[a['name']] = a.get('value') or ''
        elif tag == 'select' and a.get('name'):
            self._select = a['name']
            self.data.setdefault(self._select, '')
        elif tag == 'option' and self._select and 'selected' in a:
            self.data[self._select] = a.get('value') or ''
        elif tag == 'textarea' and a.get('name'):
            self._textarea = a['name']
            self.data[self._textarea] = ''

    def handle_data(self, text):
        if self._textarea:
            self.data[self._textarea] += text

    def handle_endtag(self, tag):
        if tag == 'select':
            self._select = None
        elif tag == 'textarea':
            if self._textarea:
                self.data[self._textarea] = self.data[self._textarea].lstrip('\n')
            self._textarea = None
        elif tag == 'form' and self._form:
            self.forms.append(self.data)
            self._form = False


def edit_post(client, item, **changes):
    """What the browser sends for the edit form of the item, with `changes` applied."""
    response = client.get(edit_url(item))
    assert response.status_code == 200
    parser = _FormFields()
    parser.feed(response.content.decode())
    data = next(form for form in parser.forms if 'domain' in form or 'name' in form)
    data.update(changes)
    return data


@pytest.fixture
def owner_item(client, db):
    owner = make_user('owner')
    project = make_project(owner, cats='DataItemType,EnumType,EnumValue,DataItem')
    item = make_spec_item(project, 'DataItemType', 'Types', 'Int32', status='NEW', desc='Signed integer')
    client.force_login(owner)
    return item


def test_edit_with_null_s_data_stores_an_empty_object(client, owner_item):
    # the form shows "null" in the hidden s_data field after a request without it failed validation
    response = client.post(edit_url(owner_item), edit_post(client, owner_item, title='New title', s_data='null'))
    assert response.status_code == 302
    owner_item.refresh_from_db()
    assert owner_item.title == 'New title'
    assert owner_item.s_data == {}
    assert SpecItem.objects.filter(id=owner_item.id, s_data={}).exists()


def test_edit_without_s_data_stores_an_empty_object(client, owner_item):
    data = edit_post(client, owner_item, title='New title')
    data.pop('s_data', None)
    assert client.post(edit_url(owner_item), data).status_code == 302
    owner_item.refresh_from_db()
    assert owner_item.s_data == {}


def test_stored_string_braces_are_kept(client, owner_item):
    # option 1 of the s-data-string ticket: no data migration; an item that stores the string keeps it
    SpecItem.objects.filter(id=owner_item.id).update(s_data='{}')
    owner_item.refresh_from_db()
    assert owner_item.s_data == '{}'
    response = client.post(edit_url(owner_item), edit_post(client, owner_item, title='New title'))
    assert response.status_code == 302
    owner_item.refresh_from_db()
    assert owner_item.title == 'New title'
    assert owner_item.s_data == '{}'
