"""
Issue #65: the category menus are sorted alphabetically by the category name.

- index page: the "manage item" dropdowns of a project and of its applications
- list page: the category dropdowns of the breadcrumb
"""

import re

import pytest

from tests.factories import default_val_set, make_application, make_project, make_user

pytestmark = pytest.mark.django_db


def dropdown_names(html, menu_id):
    """Return the entries of the dropdown menu labelled by menu_id, in page order."""
    match = re.search(r'<ul class="dropdown-menu" aria-labelledby="%s">(.*?)</ul>' % re.escape(menu_id),
                      html, re.S)
    assert match, 'dropdown %s not found' % menu_id
    return [name.strip() for name in re.findall(r'<a class="dropdown-item"[^>]*>\s*(.*?)\s*</a>',
                                                match.group(1), re.S)]


@pytest.fixture
def owner(client):
    user = make_user('owner')
    client.force_login(user)
    return user


def test_index_project_menu_sorted_by_name(client, owner):
    project = make_project(owner, 'Proj', cats='DataItemType,EnumType,EnumValue,DataItem')
    html = client.get('/editor/').content.decode()
    # EnumValue is not accessible from the index page
    # GitHub #71: the menu id is built from the project id, no longer from its name
    assert dropdown_names(html, 'dropdownMenuProject%d' % project.id) == ['Data Item', 'Data Item Type',
                                                                          'Enumerated Type']


def test_index_application_menu_sorted_by_name(client, owner):
    project = make_project(owner, 'Proj', cats='AdaptPoint,Requirement,InfoItem')
    application = make_application(project, 'App', cats='Requirement,InfoItem,AdaptPoint')
    html = client.get('/editor/').content.decode()
    # GitHub #71: the menu id is built from the application id, no longer from its name
    assert dropdown_names(html, 'dropdownMenuApplication%d' % application.id) == ['Adaptation Point', 'Info Item',
                                                                                  'Requirement']


def test_list_breadcrumb_menu_sorted_by_name(client, owner):
    project = make_project(owner, 'Proj', cats='EnumType,DataItemType,DataItem,EnumValue')
    url = '/editor/EnumValue/%d/0/%d/Sel_All/0/list_spec_items' % (project.id, default_val_set(project).id)
    resp = client.get(url)
    assert resp.status_code == 200
    assert [item['list_as'] for item in resp.context['breadcrumb']['active']] == \
        ['Data Item', 'Data Item Type', 'Enumerated Type']
    assert dropdown_names(resp.content.decode(), 'catDropdown') == ['Data Item', 'Data Item Type', 'Enumerated Type']


def test_list_breadcrumb_application_menus_sorted_by_name(client, owner):
    project = make_project(owner, 'Proj', cats='EnumType,DataItemType,DataItem,Requirement,InfoItem,AdaptPoint')
    app = make_application(project, 'App', cats='Requirement,InfoItem,AdaptPoint')
    url = '/editor/InfoItem/%d/%d/%d/Sel_All/0/list_spec_items' % (project.id, app.id, default_val_set(project).id)
    resp = client.get(url)
    assert resp.status_code == 200
    breadcrumb = resp.context['breadcrumb']
    # categories of the active application (the listed one excluded)
    assert [item['list_as'] for item in breadcrumb['active']] == ['Adaptation Point', 'Requirement']
    # project categories, each group sorted on its own
    assert [item['list_as'] for item in breadcrumb['rest']] == \
        ['Proj / Data Item', 'Proj / Data Item Type', 'Proj / Enumerated Type']
