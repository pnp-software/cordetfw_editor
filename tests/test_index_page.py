"""
GitHub #71: the project list of the index page.

The accordion panel and the "manage item" menus took their HTML ids from the project and application names. A name
with a space or a dot (e.g. "My Project") produced a selector that matched nothing, so the project could not be
expanded, and two projects or applications with the same name shared one id. The ids now use the database ids.
The page also ran several queries per project; their number no longer grows with the number of projects.
"""
import re
from collections import Counter

from django.db import connection
from django.test.utils import CaptureQueriesContext

from tests.factories import make_application, make_project, make_project_user, make_user


def page(client):
    response = client.get('/editor/')
    assert response.status_code == 200
    return response.content.decode()


def test_accordion_ids_use_the_project_id(client, db):
    staff = make_user('admin', is_staff=True)
    projects = [make_project(staff, name) for name in ('My Project', 'Demo.v2', 'Plain')]
    client.force_login(staff)
    html = page(client)
    for p in projects:
        assert 'id="accordionHeading%d"' % p.id in html
        assert 'data-bs-target="#collapse%d"' % p.id in html
        assert 'aria-controls="collapse%d"' % p.id in html
        assert 'id="collapse%d"' % p.id in html
        assert 'aria-labelledby="accordionHeading%d"' % p.id in html
    assert '#collapseMy Project' not in html
    assert 'accordin-item' not in html
    assert html.count('class="accordion-item"') == 3


def test_html_ids_are_unique_with_repeated_names(client, db):
    staff = make_user('admin', is_staff=True)
    for name in ('Twin', 'Twin'):
        project = make_project(staff, name)
        make_application(project, 'Ground', cats='Requirement')
    client.force_login(staff)
    ids = Counter(re.findall(r'\sid="([^"]+)"', page(client)))
    assert [i for i, n in ids.items() if n > 1] == []


def test_every_aria_reference_points_to_an_element(client, db):
    staff = make_user('admin', is_staff=True)
    project = make_project(staff, 'My Project')
    make_application(project, 'Ground', cats='Requirement')
    client.force_login(staff)
    html = page(client)
    ids = set(re.findall(r'\sid="([^"]+)"', html))
    for attr in ('aria-labelledby', 'aria-controls'):
        for target in re.findall(r'%s="([^"]+)"' % attr, html):
            assert target in ids, '%s="%s" has no element' % (attr, target)


def queries_for_index(client):
    with CaptureQueriesContext(connection) as ctx:
        page(client)
    return len(ctx.captured_queries)


def test_query_count_does_not_grow_with_projects(client, db):
    owner = make_user('owner')
    member = make_user('member')
    client.force_login(member)

    def add_project(name):
        project = make_project(owner, name)
        make_application(project, 'App1', cats='Requirement')
        make_application(project, 'App2', cats='Requirement')
        make_project_user(project, member, 'RW')

    add_project('P1')
    one = queries_for_index(client)
    for n in range(2, 6):
        add_project('P%d' % n)
    assert queries_for_index(client) == one


def test_member_and_owner_see_their_projects_with_access(client, db):
    owner = make_user('owner')
    member = make_user('member')
    stranger_owner = make_user('other')
    mine = make_project(owner, 'Mine')
    shared = make_project(stranger_owner, 'Shared')
    make_project_user(shared, member, 'RO')
    make_project(stranger_owner, 'Hidden')
    client.force_login(member)
    html = page(client)
    assert 'Shared' in html and 'Hidden' not in html and 'Mine' not in html
    assert 'href="/editor/%d/export_project"' % shared.id in html
    client.force_login(owner)
    html = page(client)
    assert 'Mine' in html and 'href="/editor/%d/export_project"' % mine.id in html
