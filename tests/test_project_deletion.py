"""
GitHub #106: deletion of a whole project (staff only).

The function existed, but it was not described in the help page and it was not safe: an error in the middle (e.g. an
item of another project pointing to an item of the deleted project) left the project with all its links removed,
the release history was deleted recursively with a depth limit, an unknown project id gave a server error, and the
confirmation did not say which project would be deleted.
"""
import pytest
from django.contrib.messages import get_messages

from editor.configs import configs
from editor.models import Application, Project, ProjectUser, Release, SpecItem, ValSet
from tests.factories import (default_val_set, make_application, make_project, make_project_user, make_release,
                             make_spec_item, make_user)

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff(client):
    user = make_user('admin', is_staff=True)
    client.force_login(user)
    return user


def messages_of(response):
    return [m.message for m in get_messages(response.wsgi_request)]


def test_deletion_is_atomic_when_another_project_points_into_it(client, staff):
    doomed = make_project(staff, 'Doomed')
    enum_type = make_spec_item(doomed, 'EnumType', 'Enums', 'Mode')
    value = make_spec_item(doomed, 'EnumValue', 'Mode', 'On', s_link=enum_type)
    other = make_project(staff, 'Other')
    make_spec_item(other, 'DataItem', 'Ctrl', 'X', p_link=enum_type)       # link into the doomed project
    response = client.post('/editor/%d/del_project' % doomed.id)
    assert response.status_code == 302 and response['Location'] == '/editor'
    assert messages_of(response) == ['Project Doomed cannot be deleted: items of other projects refer to its items. '
                                     'Nothing was deleted.']
    assert Project.objects.filter(id=doomed.id).exists()
    value.refresh_from_db()
    assert value.s_link_id == enum_type.id
    assert SpecItem.objects.filter(project=doomed).count() == 2


def test_unknown_project_is_404(client, staff):
    assert client.post('/editor/999999/del_project').status_code == 404


def test_long_release_history_is_deleted_completely(client, staff):
    project = make_project(staff, 'Old')
    release = project.release
    for n in range(configs['general']['max_depth'] + 5):
        release = make_release(staff, project_version=n + 1, previous=release)
    project.release = release
    project.save()
    other = make_project(staff, 'Other')
    response = client.post('/editor/%d/del_project' % project.id)
    assert response.status_code == 302
    assert list(Release.objects.values_list('id', flat=True)) == [other.release_id]
    assert messages_of(response) == ['Project Old deleted']


def test_full_deletion_reports_success(client, staff):
    project = make_project(staff, 'Demo')
    app = make_application(project, 'Ground', cats='InfoItem')
    item = make_spec_item(project, 'InfoItem', 'Info', 'A', application=app)
    make_spec_item(project, 'InfoItem', 'Info', 'B', application=app, previous=item, status='OBS')
    make_project_user(project, make_user('member'), 'RW')
    response = client.post('/editor/%d/del_project' % project.id)
    assert response.status_code == 302
    assert messages_of(response) == ['Project Demo deleted']
    for model in (SpecItem, ValSet, Application, ProjectUser):
        assert not model.objects.filter(project_id=project.id).exists()
    assert not Project.objects.filter(id=project.id).exists()


def test_confirmation_names_the_project_and_counts_its_items(client, staff):
    project = make_project(staff, 'My Project')
    make_spec_item(project, 'DataItemType', 'Types', 'Int32')
    make_spec_item(project, 'DataItemType', 'Types', 'Old', status='DEL')
    old = make_spec_item(project, 'DataItemType', 'Types', 'Bool', status='OBS')
    make_spec_item(project, 'DataItemType', 'Types', 'Bool', previous=old)
    empty = make_project(staff, 'Empty')
    html = client.get('/editor/').content.decode()
    assert ('data-confirm-message="Delete project My Project with 2 specification items, its applications, ValSets, '
            'releases and members? This cannot be undone. Export the project first if you need a copy."') in html
    assert ('data-confirm-message="Delete project Empty with 0 specification items, its applications, ValSets, '
            'releases and members? This cannot be undone. Export the project first if you need a copy."') in html
    assert empty.id != project.id


def test_project_name_in_the_confirmation_is_escaped(client, staff):
    make_project(staff, 'A "quoted" <name>')
    html = client.get('/editor/').content.decode()
    assert 'Delete project A &quot;quoted&quot; &lt;name&gt; with 0 specification items' in html


def test_help_page_describes_project_deletion(client):
    html = client.get('/editor/help/').content.decode()
    assert '<li>Deleting projects</li>' in html
    assert ('Deleting a project removes its specification items with their history, its applications, ValSets and '
            'releases, and the list of its users.') in html
