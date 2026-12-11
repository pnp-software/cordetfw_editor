"""
Deletion of several spec_items at once from their list (bulk_del_spec_items): every selected item is deleted as
del_spec_item deletes it, in one transaction; if one of them cannot be deleted, nothing is.
"""
import pytest
from django.contrib.messages import get_messages

from editor.models import SpecItem
from tests.factories import make_user, make_project, make_project_user, make_spec_item, make_val_set, \
    default_val_set, make_release

pytestmark = pytest.mark.django_db


class World:
    pass


@pytest.fixture
def w(client):
    w = World()
    w.owner = make_user('owner')
    w.project = make_project(w.owner, 'Demo', cats='DataItem,DataItemType')
    w.default = default_val_set(w.project)
    w.flight = make_val_set(w.project, 'Flight')
    w.int32 = make_spec_item(w.project, 'DataItemType', 'Types', 'Int32', status='CNF', n1=4)
    w.new = make_spec_item(w.project, 'DataItem', 'Ctrl', 'NewItem', status='NEW', p_link=w.int32, value='1',
                           p_kind='PAR')
    w.mod = make_spec_item(w.project, 'DataItem', 'Ctrl', 'ModItem', status='MOD', p_link=w.int32, value='2',
                           p_kind='PAR', change_log='Changed the value')
    w.cnf = make_spec_item(w.project, 'DataItem', 'Ctrl', 'CnfItem', status='CNF', p_link=w.int32, value='3',
                           p_kind='PAR', change_log='First version')
    client.force_login(w.owner)
    return w


def bulk_url(project, cat='DataItem', app=0, sel_val='Sel_All'):
    return '/editor/%s/%d/%d/%s/bulk_del_spec_items' % (cat, project.id, app, sel_val)


def list_url(w, cat='DataItem', val_set=None, rel=0, query=''):
    return '/editor/%s/%d/0/%d/Sel_All/%d/list_spec_items%s' % (cat, w.project.id, (val_set or w.default).id, rel,
                                                                 query)


def bulk_delete(client, w, items, cat='DataItem', **data):
    return client.post(bulk_url(w.project, cat), dict({'item_ids': [str(item.id) for item in items]}, **data))


def msgs(response):
    return [(m.level_tag, m.message) for m in get_messages(response.wsgi_request)]


def stored(item):
    return SpecItem.objects.filter(id=item.id).first()


# ================================================================== deletion
def test_new_item_is_removed_and_mod_and_cnf_items_get_status_del_with_the_change_log(client, w):
    response = bulk_delete(client, w, [w.new, w.mod, w.cnf], change_log='No longer needed')
    assert response.status_code == 302
    assert response['Location'] == list_url(w)
    assert stored(w.new) is None
    assert [(stored(i).status, stored(i).change_log, stored(i).owner) for i in (w.mod, w.cnf)] == \
           [('DEL', 'No longer needed', w.owner)] * 2
    assert msgs(response) == [('alert-success', '3 items deleted')]


def test_empty_change_log_keeps_the_change_log_of_each_item(client, w):
    response = bulk_delete(client, w, [w.mod, w.cnf], change_log='')
    assert response.status_code == 302
    assert [(stored(i).status, stored(i).change_log) for i in (w.mod, w.cnf)] == \
           [('DEL', 'Changed the value'), ('DEL', 'First version')]
    assert msgs(response) == [('alert-success', '2 items deleted')]


def test_one_item(client, w):
    response = bulk_delete(client, w, [w.cnf])
    assert stored(w.cnf).status == 'DEL'
    assert msgs(response) == [('alert-success', '1 item deleted')]


def test_reference_in_change_log_is_stored_as_internal_reference(client, w):
    bulk_delete(client, w, [w.cnf], change_log='Replaced by #DataItemType:Types:Int32')
    assert stored(w.cnf).change_log == 'Replaced by #iref:%d' % w.int32.id


def test_split_instances_are_deleted_with_their_original(client, w):
    new_flight = make_spec_item(w.project, 'DataItem', 'Ctrl', 'NewItem', status='NEW', p_link=w.int32, value='5',
                                p_kind='PAR', val_set=w.flight)
    cnf_flight = make_spec_item(w.project, 'DataItem', 'Ctrl', 'CnfItem', status='CNF', p_link=w.int32, value='6',
                                p_kind='PAR', val_set=w.flight)
    bulk_delete(client, w, [w.new, w.cnf], change_log='Gone')
    assert (stored(w.new), stored(new_flight)) == (None, None)
    assert (stored(w.cnf).status, stored(cnf_flight).status) == ('DEL', 'DEL')


def test_new_items_which_refer_to_each_other_are_deleted_together(client, w):
    new_type = make_spec_item(w.project, 'DataItemType', 'Types', 'NewType', status='NEW', n1=2)
    user = make_spec_item(w.project, 'DataItemType', 'Types', 'Alias', status='NEW', n1=2, p_link=new_type)
    response = bulk_delete(client, w, [new_type, user], cat='DataItemType')
    assert (stored(new_type), stored(user)) == (None, None)
    assert msgs(response) == [('alert-success', '2 items deleted')]


def test_duplicate_ids_count_once(client, w):
    response = bulk_delete(client, w, [w.cnf, w.cnf])
    assert stored(w.cnf).status == 'DEL'
    assert msgs(response) == [('alert-success', '1 item deleted')]


@pytest.mark.parametrize('disp, order_by, page, query', [
    ('disp_short', 'name', '2', '?disp=disp_short&order_by=name&page=2'),
    ('nonsense', 'name;drop', 'x', ''),
])
def test_redirect_to_the_same_view_of_the_list(client, w, disp, order_by, page, query):
    response = bulk_delete(client, w, [w.cnf], disp=disp, order_by=order_by, page=page)
    assert response['Location'] == list_url(w, query=query)


# ================================================================== nothing is deleted
def test_item_which_other_items_refer_to_blocks_the_whole_deletion(client, w):
    new_type = make_spec_item(w.project, 'DataItemType', 'Types', 'NewType', status='NEW', n1=2)
    make_spec_item(w.project, 'DataItem', 'Ctrl', 'User', status='CNF', p_link=new_type, value='1', p_kind='PAR')
    other = make_spec_item(w.project, 'DataItemType', 'Types', 'Other', status='CNF', n1=2)
    response = bulk_delete(client, w, [other, new_type], cat='DataItemType', change_log='Gone')
    assert response.status_code == 302
    assert response['Location'] == list_url(w, cat='DataItemType')
    assert (stored(other).status, stored(new_type).status) == ('CNF', 'NEW')
    assert msgs(response) == [('alert-danger', 'Nothing was deleted: other spec_items refer to Types:NewType')]


def test_split_instance_which_other_items_refer_to_blocks_the_whole_deletion(client, w):
    new_type = make_spec_item(w.project, 'DataItemType', 'Types', 'NewType', status='NEW', n1=2)
    instance = make_spec_item(w.project, 'DataItemType', 'Types', 'NewType', status='NEW', n1=3, val_set=w.flight)
    make_spec_item(w.project, 'DataItem', 'Ctrl', 'User', status='CNF', p_link=instance, value='1', p_kind='PAR')
    response = bulk_delete(client, w, [new_type], cat='DataItemType')
    assert (stored(new_type).status, stored(instance).status) == ('NEW', 'NEW')
    assert msgs(response) == [('alert-danger', 'Nothing was deleted: other spec_items refer to Types:NewType '
                                               '(ValSet Flight)')]


@pytest.mark.parametrize('status', ['DEL', 'OBS'])
def test_item_which_is_no_longer_current_blocks_the_whole_deletion(client, w, status):
    gone = make_spec_item(w.project, 'DataItem', 'Ctrl', 'Gone', status=status, p_link=w.int32, value='1',
                          p_kind='PAR')
    response = bulk_delete(client, w, [w.cnf, gone])
    assert stored(w.cnf).status == 'CNF'
    assert msgs(response) == [('alert-danger', 'Nothing was deleted: only spec_items in state CNF, MOD or NEW can '
                                               'be deleted (Ctrl:Gone)')]


def test_no_selection(client, w):
    response = client.post(bulk_url(w.project), {'change_log': 'x'})
    assert response['Location'] == list_url(w)
    assert msgs(response) == [('alert-danger', 'No spec_items selected; nothing was deleted')]


def test_read_only_member_cannot_delete(client, w):
    reader = make_user('reader')
    make_project_user(w.project, reader, role='RO')
    client.force_login(reader)
    response = bulk_delete(client, w, [w.cnf])
    assert response.status_code == 302
    assert stored(w.cnf).status == 'CNF'
    assert msgs(response) == [('alert-danger', 'This operation requires read/write access to project Demo')]


def test_read_write_member_can_delete(client, w):
    writer = make_user('writer')
    make_project_user(w.project, writer, role='RW')
    client.force_login(writer)
    bulk_delete(client, w, [w.cnf])
    assert (stored(w.cnf).status, stored(w.cnf).owner) == ('DEL', writer)


def test_anonymous_user_is_sent_to_the_login(client, w):
    client.logout()
    response = bulk_delete(client, w, [w.cnf])
    assert response.status_code == 302
    assert '/login' in response['Location']
    assert stored(w.cnf).status == 'CNF'


def test_get_is_not_allowed(client, w):
    assert client.get(bulk_url(w.project)).status_code == 405


def test_item_of_another_project_is_not_found(client, w):
    other_project = make_project(w.owner, 'Other', cats='DataItem')
    foreign = make_spec_item(other_project, 'DataItem', 'Ctrl', 'Foreign', status='CNF', value='1', p_kind='PAR')
    response = bulk_delete(client, w, [w.cnf, foreign])
    assert response.status_code == 404
    assert (stored(w.cnf).status, stored(foreign).status) == ('CNF', 'CNF')


def test_item_of_another_category_is_not_found(client, w):
    response = bulk_delete(client, w, [w.cnf, w.int32])
    assert response.status_code == 404
    assert (stored(w.cnf).status, stored(w.int32).status) == ('CNF', 'CNF')


def test_split_instance_is_not_found(client, w):
    instance = make_spec_item(w.project, 'DataItem', 'Ctrl', 'CnfItem', status='CNF', p_link=w.int32, value='6',
                              p_kind='PAR', val_set=w.flight)
    response = bulk_delete(client, w, [instance])
    assert response.status_code == 404
    assert stored(instance).status == 'CNF'


@pytest.mark.parametrize('item_id', ['abc', '', '-1', '99999'])
def test_invalid_id_is_not_found(client, w, item_id):
    response = client.post(bulk_url(w.project), {'item_ids': [str(w.cnf.id), item_id]})
    assert response.status_code == 404
    assert stored(w.cnf).status == 'CNF'


def test_unknown_category_is_not_found(client, w):
    response = bulk_delete(client, w, [w.cnf], cat='NoSuchCat')
    assert response.status_code == 404
    assert stored(w.cnf).status == 'CNF'


# ================================================================== list page
def test_list_offers_the_selection_in_the_current_default_val_set(client, w):
    html = client.get(list_url(w)).content.decode()
    for item in (w.new, w.mod, w.cnf):
        assert 'name="item_ids" value="%d"' % item.id in html
    assert 'id="bulkSelectAll"' in html
    assert 'action="%s"' % bulk_url(w.project) in html
    assert 'data-bs-target="#bulkDeleteModal"' in html


def test_list_of_a_release_offers_no_selection(client, w):
    release = make_release(w.owner, project_version=1, desc='Release 1')
    w.project.release = release
    w.project.save()
    html = client.get(list_url(w, rel=release.id)).content.decode()
    assert 'name="item_ids"' not in html
    assert 'bulkDeleteModal' not in html


def test_list_of_another_val_set_offers_no_selection(client, w):
    make_spec_item(w.project, 'DataItem', 'Ctrl', 'CnfItem', status='CNF', p_link=w.int32, value='6', p_kind='PAR',
                   val_set=w.flight)
    html = client.get(list_url(w, val_set=w.flight)).content.decode()
    assert 'name="item_ids"' not in html
    assert 'bulkDeleteModal' not in html


def test_history_offers_no_selection(client, w):
    html = client.get('/editor/DataItem/%d/0/%d/Sel_All/list_spec_item_history' % (w.project.id, w.cnf.id)) \
                 .content.decode()
    assert 'name="item_ids"' not in html
    assert 'bulkDeleteModal' not in html
