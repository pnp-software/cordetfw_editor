"""
GitHub #32: the list of a category with children (configs.json `expand`) links to the full list of each child
category. Enumerated Value, for example, is not in the index menus; its list was reachable only by expanding an
Enumerated Type and clicking one of its values. The link keeps the ValSet and the release of the current list.
"""
import re

import pytest

from tests.factories import default_val_set, make_application, make_project, make_spec_item, make_user, make_val_set

pytestmark = pytest.mark.django_db


def list_url(cat, project, application_id, val_set, rel=0):
    return '/editor/%s/%d/%d/%d/Sel_All/%d/list_spec_items' % (cat, project.id, application_id, val_set.id, rel)


@pytest.fixture
def owner(client):
    user = make_user('owner')
    client.force_login(user)
    return user


def child_link(cat, project, application_id, val_set, label, rel=0):
    return ('<a class="nav-link bi-diagram-3" href="%s?disp=disp_def">\n            %s\n        </a>'
            % (list_url(cat, project, application_id, val_set, rel), label))


def test_enum_type_list_links_to_all_enumerated_values(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    dvs = default_val_set(project)
    html = client.get(list_url('EnumType', project, 0, dvs)).content.decode()
    assert child_link('EnumValue', project, 0, dvs, 'All Enumerated Values') in html
    assert child_link('DataItem', project, 0, dvs, 'All Data Items') in html
    response = client.get(list_url('EnumValue', project, 0, dvs) + '?disp=disp_def')
    assert response.status_code == 200


def test_link_keeps_the_val_set_and_the_release(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    vs1 = make_val_set(project, 'VS1')
    make_spec_item(project, 'EnumType', 'Enums', 'Mode', status='CNF')
    assert client.post('/editor/%d/make_project_release' % project.id, {'description': 'R1'}).status_code == 302
    project.refresh_from_db()
    rel = project.release.id
    html = client.get(list_url('EnumType', project, 0, vs1, rel)).content.decode()
    assert child_link('EnumValue', project, 0, vs1, 'All Enumerated Values', rel) in html


def test_application_child_category_keeps_the_application(client, owner):
    project = make_project(owner, 'Proj', cats='OpContext,DisrEvt,RiskScenario')
    app = make_application(project, 'Ground', cats='OpContext,DisrEvt,RiskScenario')
    dvs = default_val_set(project)
    html = client.get(list_url('OpContext', project, app.id, dvs)).content.decode()
    assert child_link('RiskScenario', project, app.id, dvs, 'All Danger Situations') in html


def test_no_link_without_children_or_when_the_child_is_not_in_the_project(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    dvs = default_val_set(project)
    html = client.get(list_url('DataItem', project, 0, dvs)).content.decode()
    assert 'class="nav-link bi-diagram-3"' not in html
    small = make_project(owner, 'Small', cats='EnumType')
    html = client.get(list_url('EnumType', small, 0, default_val_set(small))).content.decode()
    assert 'class="nav-link bi-diagram-3"' not in html


def test_no_link_on_the_history_page(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    item = make_spec_item(project, 'EnumType', 'Enums', 'Mode', status='CNF')
    html = client.get('/editor/EnumType/%d/0/%d/Sel_All/list_spec_item_history' % (project.id, item.id)).content.decode()
    assert 'class="nav-link bi-diagram-3"' not in html


# GitHub #32: the list reached through "All <child>s" showed the internal URL value "Sel_All" as its domain; the
# domain filter now shows "All" (the URL keeps Sel_All)
def test_domain_filter_shows_all_instead_of_the_url_value(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    dvs = default_val_set(project)
    mode = make_spec_item(project, 'EnumType', 'Enums', 'Mode')
    make_spec_item(project, 'EnumValue', 'Mode', 'On', s_link=mode)
    html = client.get(list_url('EnumValue', project, 0, dvs)).content.decode()
    assert 'Domain: All' in html
    assert 'Sel_All' not in re.sub(r'(href|action)="[^"]*"', '', html)        # only in URLs, never as text
    assert re.search(r'href="%s\?disp=disp_def">\s*All\s*</a>' % re.escape(list_url('EnumValue', project, 0, dvs)), html)
    html = client.get(list_url('EnumValue', project, 0, dvs).replace('/Sel_All/', '/Mode/')).content.decode()
    assert 'Domain: Mode' in html
