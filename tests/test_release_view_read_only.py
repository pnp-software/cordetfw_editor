"""Issue #38: the view of an old release (sel_rel_id != 0) is read-only.

The list of a release shows no link which changes spec_items (add, edit, copy, split, delete,
refresh), and the views behind those links refuse a request whose URL selects a release, for
GET and POST alike: they change nothing, report 'This operation is not available on a release
view' and redirect to the list of that release. Requests on the current view (sel_rel_id == 0)
are unaffected.
"""
from datetime import datetime, timezone
from unittest import mock

import pytest
from django.contrib.messages import get_messages

from tests.factories import (default_val_set, make_application, make_project, make_project_user,
                             make_release, make_spec_item, make_user, make_val_set)
from tests.test_access import db_snapshot

pytestmark = pytest.mark.django_db

REFUSED = 'This operation is not available on a release view'
MUTATING_VIEWS = ('add_spec_item', 'edit_spec_item', 'copy_spec_item', 'split_spec_item',
                  'del_spec_item', 'refresh_spec_item')
# Links a release view does not show: the mutating views and the import (an import always goes into the
# current version; its URL has no release, so it is hidden only)
HIDDEN_ON_RELEASE_VIEW = MUTATING_VIEWS + ('import_spec_items',)
REL_TIME = datetime(2024, 2, 1, 12, 0, tzinfo=timezone.utc)   # after FIXED_TIME: the items belong to the release
SVG_OLD = '<svg xmlns="http://www.w3.org/2000/svg"><desc>old</desc></svg>'
SVG_NEW = '<svg xmlns="http://www.w3.org/2000/svg"><desc>new</desc></svg>'
# A FW Profile diagram row (see editor/ext_cats.py) whose image differs from SVG_OLD
DIAGRAM = (77, 1, 'NewName', 3, 'Procedure', datetime(2024, 5, 5, tzinfo=timezone.utc),
           '{"globals": {"fwprop": {"smTags": "NewDom"}}}', SVG_NEW, 11, 22)


class World:
    """A project whose items all belong to its release 1.0, an alternative ValSet and an
    application with an external Model."""

    def __init__(self):
        self.owner = make_user('owner')
        p = self.project = make_project(self.owner, 'Proj', cats='DataItem,EnumType,EnumValue,DataItemType')
        self.dvs = default_val_set(p)
        self.vs1 = make_val_set(p, 'VS1')
        self.dtype = make_spec_item(p, cat='DataItemType', domain='Types', name='Int32', status='CNF')
        self.item = make_spec_item(p, domain='Dom', name='It', status='CNF', p_link=self.dtype, p_kind='CNS',
                                   value='1')
        self.new_item = make_spec_item(p, domain='Dom', name='Fresh', status='NEW', p_link=self.dtype,
                                       p_kind='CNS', value='1')
        self.etype = make_spec_item(p, cat='EnumType', domain='E', name='T', status='CNF', n1=8)
        self.evalue = make_spec_item(p, cat='EnumValue', domain='E', name='v1', s_link=self.etype, value='1',
                                     status='CNF')
        self.app = make_application(p, 'App', cats='Model')
        self.model = make_spec_item(p, cat='Model', domain='OldDom', name='OldName', application=self.app,
                                    n3=77, value=SVG_OLD, p_kind='SM', status='CNF')
        self.rel = make_release(self.owner, project_version=1, previous=p.release, updated_at=REL_TIME,
                                desc='R1')
        p.release = self.rel
        p.save()


@pytest.fixture
def w(client):
    world = World()
    client.force_login(world.owner)
    return world


def msgs(response):
    return [(m.level_tag, m.message) for m in get_messages(response.wsgi_request)]


def list_url(w, cat='DataItem', app=0, sel_val='Sel_All', rel=0):
    return '/editor/%s/%d/%d/%d/%s/%d/list_spec_items' % (cat, w.project.id, app, w.dvs.id, sel_val, rel)


def add_url(w, cat='DataItem', app=0, sel_val='Sel_All', rel=0):
    return '/editor/%s/%d/%d/%s/%d/add_spec_item' % (cat, w.project.id, app, sel_val, rel)


def item_url(w, view, item, cat='DataItem', app=0, sel_val='Sel_All', rel=0):
    return '/editor/%s/%d/%d/%d/%s/%d/%s' % (cat, w.project.id, app, item.id, sel_val, rel, view)


def data_item_post(**over):
    """Valid POST data of the DataItem SpecItemForm."""
    data = {'domain': 'Dom', 'name': 'New', 'title': 'A title', 'desc': 'A desc', 'value': '5',
            'rationale': '', 'remarks': '', 'implementation': '', 'p_kind': 'CNS', 't1': '', 't2': '',
            'change_log': 'log text', 'n1': '0', 'n2': '0', 'n3': '0', 's_kind': 'INV', 's_data': '{}'}
    data.update(over)
    return data


def fw_profile_db(rows):
    """The external FW Profile database (the only thing mocked, harness rule 7)."""
    cursor = mock.Mock()
    cursor.fetchall.return_value = rows
    conn = mock.Mock()
    conn.cursor.return_value = cursor
    return mock.patch('editor.ext_cats.mdb.connect', return_value=conn)


# One request per mutating view: (URL builder, valid POST data builder, category and application of its list).
# The POST data is valid: the same request on the current view changes the database (see the last test).
def _add(w, rel, sel_val):
    return add_url(w, sel_val=sel_val, rel=rel)


def _item(view, attr, cat='DataItem', app=False):
    def build(w, rel, sel_val):
        return item_url(w, view, getattr(w, attr), cat=cat, app=w.app.id if app else 0, sel_val=sel_val, rel=rel)
    return build


CASES = {
    'add': (_add, lambda w: data_item_post(p_link=w.dtype.id), 'DataItem', False),
    'edit': (_item('edit_spec_item', 'item'),
             lambda w: data_item_post(name='It', p_link=w.dtype.id, title='Changed', value='2'), 'DataItem', False),
    'copy': (_item('copy_spec_item', 'item'),
             lambda w: data_item_post(name='Copy', p_link=w.dtype.id, value='1'), 'DataItem', False),
    'split': (_item('split_spec_item', 'item'),
              lambda w: data_item_post(name='It', p_link=w.dtype.id, value='7', val_set=w.vs1.id), 'DataItem', False),
    'del_cnf': (_item('del_spec_item', 'item'), lambda w: {'change_log': 'removed'}, 'DataItem', False),
    'del_new': (_item('del_spec_item', 'new_item'), lambda w: {}, 'DataItem', False),
    'refresh': (_item('refresh_spec_item', 'model', cat='Model', app=True), lambda w: {}, 'Model', True),
}
GET_CASES = ['add', 'edit', 'copy', 'split', 'del_cnf']     # refresh_spec_item is POST-only (405 on GET)


# ----------------------------------------------------------------------------
# list page
# ----------------------------------------------------------------------------

@pytest.mark.parametrize('disp', ['disp_def', 'disp_short', 'disp_trac'])
def test_release_view_shows_no_link_that_changes_items(client, w, disp):
    resp = client.get(list_url(w, rel=w.rel.id), {'disp': disp})
    assert resp.status_code == 200
    assert [(i.domain, i.name) for i in resp.context['page_items']] == [('Dom', 'It')]
    content = resp.content.decode()
    for view in HIDDEN_ON_RELEASE_VIEW:
        assert '/' + view not in content, view
    assert 'Add Data Item' not in content


@pytest.mark.parametrize('expand_link', ['s_link', 'p_link'])
def test_expanded_release_view_shows_no_link_that_changes_items(client, w, expand_link):
    resp = client.get(list_url(w, cat='EnumType', rel=w.rel.id), {'expand_id': w.etype.id, 'expand_link': expand_link})
    assert resp.status_code == 200
    assert [(i.domain, i.name) for i in resp.context['page_items']] == [('E', 'T')]
    content = resp.content.decode()
    for view in HIDDEN_ON_RELEASE_VIEW:
        assert '/' + view not in content, view
    assert 'Add Enumerated Type' not in content


def test_current_view_still_shows_the_copy_add_and_import_links(client, w):
    resp = client.get(list_url(w))
    assert resp.status_code == 200
    content = resp.content.decode()
    # the Import link opens the upload pop-up (issue #4): check its href only
    assert 'href="/editor/DataItem/%d/0/%d/Sel_All/import_spec_items"' % (w.project.id, w.dvs.id) in content
    assert ('href="/editor/DataItem/%d/0/Sel_All/0/add_spec_item">\n            Add Data Item'
            % w.project.id) in content
    for item in (w.item, w.new_item):
        assert ('href="/editor/DataItem/%d/0/%d/Sel_All/0/copy_spec_item"\n'
                '                       title="Copy Data Item"' % (w.project.id, item.id)) in content


# ----------------------------------------------------------------------------
# the mutating views refuse a release URL
# ----------------------------------------------------------------------------

def assert_refused(resp, w, cat, app, sel_val):
    assert resp.status_code == 302
    assert resp['Location'] == list_url(w, cat=cat, app=w.app.id if app else 0, sel_val=sel_val, rel=w.rel.id)
    assert msgs(resp) == [('alert-danger', REFUSED)]


@pytest.mark.parametrize('sel_val', ['Sel_All', 'Dom'])
@pytest.mark.parametrize('case', GET_CASES)
def test_get_on_release_view_is_refused(client, w, case, sel_val):
    url, _, cat, app = CASES[case]
    before = db_snapshot()
    resp = client.get(url(w, w.rel.id, sel_val))
    assert_refused(resp, w, cat, app, sel_val)
    assert db_snapshot() == before


@pytest.mark.parametrize('sel_val', ['Sel_All', 'Dom'])
@pytest.mark.parametrize('case', sorted(CASES))
def test_valid_post_on_release_view_is_refused_and_changes_nothing(client, w, case, sel_val):
    url, data, cat, app = CASES[case]
    before = db_snapshot()
    with fw_profile_db([DIAGRAM]) as connect:
        resp = client.post(url(w, w.rel.id, sel_val), data(w))
    assert_refused(resp, w, cat, app, sel_val)
    assert db_snapshot() == before
    connect.assert_not_called()


def test_refresh_get_on_release_view_is_still_405(client, w):
    before = db_snapshot()
    with fw_profile_db([DIAGRAM]) as connect:
        resp = client.get(CASES['refresh'][0](w, w.rel.id, 'Sel_All'))
    assert resp.status_code == 405
    assert db_snapshot() == before
    connect.assert_not_called()


def test_write_access_is_checked_before_the_release(client, w):
    reader = make_user('reader')
    make_project_user(w.project, reader, 'RO')
    client.force_login(reader)
    before = db_snapshot()
    resp = client.post(add_url(w, rel=w.rel.id), data_item_post(p_link=w.dtype.id))
    assert resp.status_code == 302
    assert resp['Location'] == '/editor'
    assert msgs(resp) == [('alert-danger', 'This operation requires read/write access to project Proj')]
    assert db_snapshot() == before


@pytest.mark.parametrize('case', sorted(CASES))
def test_same_post_on_current_view_still_changes_the_database(client, w, case):
    url, data, cat, app = CASES[case]
    before = db_snapshot()
    with fw_profile_db([DIAGRAM]):
        resp = client.post(url(w, 0, 'Sel_All'), data(w))
    assert resp.status_code == 302
    assert resp['Location'].startswith(list_url(w, cat=cat, app=w.app.id if app else 0))
    assert msgs(resp) == []
    assert db_snapshot() != before
