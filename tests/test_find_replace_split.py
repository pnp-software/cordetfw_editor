"""
Issue #94 (second part): Find & Replace on domain or name keeps the split rules of help.html.
A split instance in a non-Default ValSet has the category and domain:name of its original in the Default
ValSet (GitHub #100: this identity relates it to the original, which it no longer stores in p_link). Its
domain and name cannot be changed, and a change of the original is propagated to it (as edit_spec_item does
with update_spec_item_aliases).
"""
import pytest

from editor.models import SpecItem
from tests.factories import (FIXED_TIME, default_val_set, make_project, make_spec_item, make_user,
                             make_val_set)

pytestmark = pytest.mark.django_db

XHR = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
CAT = 'DataItemType'
REFUSED_MSG = 'Error: Domain and name can only be replaced in the Default ValSet'


def lurl(project, val_set, cat=CAT):
    return '/editor/%s/%d/0/%d/Sel_All/0/list_spec_items' % (cat, project.id, val_set.id)


def fresh(item):
    return SpecItem.objects.get(id=item.id)


def dom_name(item):
    item = fresh(item)
    return item.domain, item.name


@pytest.fixture
def owner(client):
    user = make_user('owner', is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def project(owner):
    return make_project(owner, 'Proj')


@pytest.fixture
def dvs(project):
    return default_val_set(project)


@pytest.fixture
def vs1(project):
    return make_val_set(project, 'VS1')


@pytest.fixture
def orig(project):
    return make_spec_item(project, cat=CAT, domain='Dom', name='Int32')


@pytest.fixture
def inst(project, vs1, orig):
    # created as split_spec_item does: same cat/domain/name, other ValSet, the links of the original
    # (GitHub #100: was p_link=orig; a Data Item Type has no links)
    return make_spec_item(project, cat=CAT, domain='Dom', name='Int32', val_set=vs1)


def assert_unchanged(*items):
    for item in items:
        stored = fresh(item)
        assert (stored.domain, stored.name) == (item.domain, item.name)
        assert stored.updated_at == FIXED_TIME


# ---- propagation from the Default ValSet ---------------------------------------------------

def test_name_replace_in_default_propagates_to_split_instance(client, owner, project, dvs, vs1, orig, inst):
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': 'Int32', 'replace': 'Int16'}, **XHR)
    assert resp.status_code == 200
    assert resp.json() == {'updated_count': 1}
    assert dom_name(orig) == ('Dom', 'Int16')
    assert dom_name(inst) == ('Dom', 'Int16')
    stored = fresh(inst)
    # GitHub #100: the instance has the links of the original (was: p_link_id == orig.id)
    assert (stored.val_set_id, stored.p_link_id, stored.status) == (vs1.id, None, 'NEW')
    assert stored.updated_at == FIXED_TIME          # as edit_spec_item: only domain and name change


def test_domain_replace_in_default_propagates_to_split_instance(client, owner, project, dvs, vs1, orig, inst):
    resp = client.post(lurl(project, dvs), {'field': 'domain', 'find': 'Dom', 'replace': 'Dom2'})
    assert resp.status_code == 200
    assert resp.context['find_replace_form'].is_valid()
    assert dom_name(orig) == ('Dom2', 'Int32')
    assert dom_name(inst) == ('Dom2', 'Int32')


def test_replace_propagates_to_split_instances_in_every_val_set(client, owner, project, dvs, vs1, orig, inst):
    vs2 = make_val_set(project, 'VS2')
    # GitHub #100: inst2 is a legacy instance with p_link to the original (was: also other_inst p_link=other)
    inst2 = make_spec_item(project, cat=CAT, domain='Dom', name='Int32', val_set=vs2, p_link=orig)
    other = make_spec_item(project, cat=CAT, domain='Dom', name='UInt32')
    other_inst = make_spec_item(project, cat=CAT, domain='Dom', name='UInt32', val_set=vs1)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': 'Int32', 'replace': 'Int16'}, **XHR)
    assert resp.json() == {'updated_count': 2}
    assert [dom_name(i) for i in (orig, inst, inst2)] == [('Dom', 'Int16')] * 3
    assert [dom_name(i) for i in (other, other_inst)] == [('Dom', 'UInt16')] * 2


def test_items_referencing_the_original_in_default_are_not_renamed(client, owner, project, dvs, vs1, orig, inst):
    # p_link children in the Default ValSet are not split instances (update_dom_name_in_val_set skips them)
    data_item = make_spec_item(project, cat='DataItem', domain='A', name='a', p_link=orig)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': 'Int32', 'replace': 'Int16'}, **XHR)
    assert resp.json() == {'updated_count': 1}
    assert dom_name(data_item) == ('A', 'a')
    assert dom_name(inst) == ('Dom', 'Int16')


# ---- domain and name cannot be replaced in a non-Default ValSet ----------------------------

@pytest.mark.parametrize('field,find,replace', [('name', 'Int32', 'Int16'), ('domain', 'Dom', 'Dom2')])
def test_domain_name_replace_refused_on_other_val_set_xhr(client, owner, project, vs1, orig, inst,
                                                          field, find, replace):
    resp = client.post(lurl(project, vs1), {'field': field, 'find': find, 'replace': replace}, **XHR)
    assert resp.status_code == 400
    assert resp.json() == {'errors': {'__all__': [{'message': REFUSED_MSG, 'code': ''}]}}
    assert_unchanged(orig, inst)


@pytest.mark.parametrize('field,find,replace', [('name', 'Int32', 'Int16'), ('domain', 'Dom', 'Dom2')])
def test_domain_name_replace_refused_on_other_val_set_plain_post(client, owner, project, vs1, orig, inst,
                                                                 field, find, replace):
    resp = client.post(lurl(project, vs1), {'field': field, 'find': find, 'replace': replace})
    assert resp.status_code == 200
    assert resp.context['find_replace_form'].non_field_errors() == [REFUSED_MSG]
    assert REFUSED_MSG.encode() in resp.content
    assert_unchanged(orig, inst)


def test_other_fields_still_replaceable_on_other_val_set(client, owner, project, vs1, orig, inst):
    resp = client.post(lurl(project, vs1), {'field': 'title', 'find': 'Title', 'replace': 'Name'}, **XHR)
    assert resp.json() == {'updated_count': 1}
    assert fresh(inst).title == 'Name of Int32'
    assert fresh(orig).title == 'Title of Int32'


# ---- uniqueness in the ValSets which receive the propagated change -------------------------

def test_name_collision_in_other_val_set_refused(client, owner, project, dvs, vs1, orig, inst):
    vs1_only = make_spec_item(project, cat=CAT, domain='Dom', name='Int64', val_set=vs1)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': 'Int32', 'replace': 'Int64'}, **XHR)
    assert resp.status_code == 400
    assert resp.json() == {'errors': {'__all__': [
        {'message': "Error: Name 'Int64' already exists in domain 'Dom' in ValSet 'VS1'", 'code': ''}]}}
    assert_unchanged(orig, inst, vs1_only)


def test_domain_collision_in_other_val_set_refused_plain_post(client, owner, project, dvs, vs1, orig, inst):
    vs1_only = make_spec_item(project, cat='DataItem', domain='Dom2', name='Int32', val_set=vs1)
    resp = client.post(lurl(project, dvs), {'field': 'domain', 'find': 'Dom', 'replace': 'Dom2'})
    assert resp.status_code == 200
    assert resp.context['find_replace_form'].non_field_errors() == [
        "Error: Name 'Int32' already exists in domain 'Dom2' in ValSet 'VS1'"]
    assert_unchanged(orig, inst, vs1_only)


def test_collision_refuses_the_whole_operation(client, owner, project, dvs, vs1, orig, inst):
    # Dom:Int32x -> Dom:Int64x alone would be fine, Dom:Int32 -> Dom:Int64 collides in VS1: nothing is saved
    other = make_spec_item(project, cat=CAT, domain='Dom', name='Int32x')
    vs1_only = make_spec_item(project, cat=CAT, domain='Dom', name='Int64', val_set=vs1)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': '32', 'replace': '64'}, **XHR)
    assert resp.status_code == 400
    assert resp.json() == {'errors': {'__all__': [
        {'message': "Error: Name 'Int64' already exists in domain 'Dom' in ValSet 'VS1'", 'code': ''}]}}
    assert_unchanged(orig, inst, other, vs1_only)


@pytest.mark.parametrize('status', ['OBS', 'DEL'])
def test_obs_or_del_item_in_other_val_set_does_not_block(client, owner, project, dvs, vs1, orig, inst, status):
    stale = make_spec_item(project, cat=CAT, domain='Dom', name='Int64', val_set=vs1, status=status)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': 'Int32', 'replace': 'Int64'}, **XHR)
    assert resp.status_code == 200
    assert resp.json() == {'updated_count': 1}
    assert dom_name(orig) == ('Dom', 'Int64')
    assert dom_name(inst) == ('Dom', 'Int64')
    assert_unchanged(stale)


def test_collision_check_applies_all_propagated_renames(client, owner, project, dvs, vs1, orig, inst):
    # Int1 -> Int12 and Int12 -> Int122 in one operation: Int12 is freed in VS1 as in the Default ValSet
    int1 = make_spec_item(project, cat=CAT, domain='Dom', name='Int1')
    # GitHub #100: the instances are found through their domain:name (was: p_link=int1 and p_link=int12)
    int1_inst = make_spec_item(project, cat=CAT, domain='Dom', name='Int1', val_set=vs1)
    int12 = make_spec_item(project, cat=CAT, domain='Dom', name='Int12')
    int12_inst = make_spec_item(project, cat=CAT, domain='Dom', name='Int12', val_set=vs1)
    resp = client.post(lurl(project, dvs), {'field': 'name', 'find': '1', 'replace': '12'}, **XHR)
    assert resp.json() == {'updated_count': 2}
    assert [dom_name(i) for i in (int1, int1_inst)] == [('Dom', 'Int12')] * 2
    assert [dom_name(i) for i in (int12, int12_inst)] == [('Dom', 'Int122')] * 2
    assert [dom_name(i) for i in (orig, inst)] == [('Dom', 'Int32')] * 2
