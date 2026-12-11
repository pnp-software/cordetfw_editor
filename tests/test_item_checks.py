"""
Systematic checks of the attribute values of spec_items (editor/item_checks.py).

Principle: existing data which breaks a rule stays editable, deletable, splittable, exportable and
importable; the user gets a warning asking to correct it. A blocking error is only for a value which the user
enters or changes now.

Matrix: path (form add/edit/copy/split/delete, CSV import, Find & Replace, FW Profile add/refresh) x rule
(identifier, choice, link target, category rule, integer range) x (new value -> error, stored value -> warning
and the save succeeds).
"""
import csv
import io
from datetime import datetime, timezone
from unittest import mock

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile

from editor.configs import configs
from editor.models import SpecItem
from tests.factories import make_user, make_project, make_spec_item, make_val_set, make_application, \
    default_val_set

pytestmark = pytest.mark.django_db

IDENT_ERR = 'Error: Only alphanumeric characters, underscores and dashes allowed; dots must be internal'
ENUM_ERR = 'Data item value must be a reference to an enumerated value of the item type'
XHR = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


class World:
    pass


@pytest.fixture
def w(client):
    w = World()
    w.owner = make_user('owner', is_staff=True)
    w.project = make_project(w.owner, 'Demo', cats='DataItem,DataItemType,EnumType,EnumValue,Service,Packet,'
                                                   'PacketPar,DerPacket,VerLink,Model')
    w.default = default_val_set(w.project)
    w.flight = make_val_set(w.project, 'Flight')
    w.int32 = make_spec_item(w.project, 'DataItemType', 'Types', 'Int32', status='CNF', n1=4)
    w.legacy = make_spec_item(w.project, 'DataItemType', 'Types', 'Legacy:Name', status='CNF', n1=1,
                              title='Legacy type')
    w.mode = make_spec_item(w.project, 'EnumType', 'Types', 'Mode', status='CNF', n1=1)
    w.on = make_spec_item(w.project, 'EnumValue', 'Types', 'On', status='CNF', s_link=w.mode, value='1')
    w.max_speed = make_spec_item(w.project, 'DataItem', 'Ctrl', 'MaxSpeed', status='CNF', p_link=w.int32,
                                 value='5', p_kind='PAR')
    # an EnumType data item whose value is not a reference to an EnumValue of its type (stored violation)
    w.cur_mode = make_spec_item(w.project, 'DataItem', 'Ctrl', 'CurMode', status='CNF', p_link=w.mode,
                                value='5', p_kind='VAR')
    client.force_login(w.owner)
    return w


def url(w, view, item, app=0):
    return '/editor/%s/%d/%d/%d/Sel_All/0/%s' % (item.cat, w.project.id, app, item.id, view)


def list_url(w, cat, app=0):
    return '/editor/%s/%d/%d/%d/Sel_All/0/list_spec_items' % (cat, w.project.id, app, w.default.id)


def import_url(w, cat):
    return '/editor/%s/%d/0/%d/Sel_All/import_spec_items' % (cat, w.project.id, w.default.id)


def msgs(response):
    return [(m.level_tag, m.message) for m in get_messages(response.wsgi_request)]


def form_data(response, **over):
    """ The data which the browser posts for the form of a GET response (its initial values), with changes """
    data = {}
    for name, bound_field in response.context['form'].fields.items():
        value = response.context['form'][name].value()
        if value is not None:
            data[name] = '{}' if name == 's_data' else value
    data.update(over)
    return data


def edit(client, w, item, view='edit_spec_item', **over):
    return client.post(url(w, view, item), form_data(client.get(url(w, view, item)), **over))


def labels(cat):
    return [attr['label'] for attr in configs['cats'][cat]['attrs'].values()]


def csv_upload(cat, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=labels(cat), delimiter='|', lineterminator='\r\n')
    writer.writeheader()
    for row in rows:
        writer.writerow(dict({label: '' for label in labels(cat)}, ValSet='Default', **row))
    return {'upload_file': SimpleUploadedFile('items.csv', out.getvalue().encode('utf-8'))}


def stored(item):
    return SpecItem.objects.get(id=item.id)


# ======================================================================== identifier (form)
def test_edit_title_of_item_with_invalid_name_is_saved_with_warning(client, w):
    response = edit(client, w, w.legacy, title='New title')
    assert response.status_code == 302
    item = stored(w.legacy)
    assert (item.name, item.title, item.status) == ('Legacy:Name', 'New title', 'MOD')
    assert msgs(response) == [('alert-warning', "Name 'Legacy:Name' contains characters that are not allowed: only "
                                                "alphanumeric characters, underscores and dashes, dots only inside; "
                                                "please rename the item")]


def test_edit_title_of_item_with_invalid_domain_is_saved_with_warning(client, w):
    item = make_spec_item(w.project, 'DataItemType', 'Old Types', 'Uint8', status='NEW', n1=1)
    response = edit(client, w, item, title='Changed')
    assert response.status_code == 302
    assert stored(item).title == 'Changed'
    assert msgs(response) == [('alert-warning', "Domain 'Old Types' contains characters that are not allowed: only "
                                                "alphanumeric characters, underscores and dashes, dots only inside; "
                                                "please rename the item")]


def test_edit_rename_to_another_invalid_name_is_an_error(client, w):
    response = edit(client, w, w.legacy, name='Legacy:Other', title='New title')
    assert response.status_code == 200
    assert response.context['form'].errors['name'] == [IDENT_ERR]
    item = stored(w.legacy)
    assert (item.name, item.title, item.status) == ('Legacy:Name', 'Legacy type', 'CNF')


def test_edit_rename_to_a_valid_name_fixes_the_item(client, w):
    response = edit(client, w, w.legacy, name='Legacy_Name')
    assert response.status_code == 302
    assert stored(w.legacy).name == 'Legacy_Name'
    assert msgs(response) == []


def test_edit_changed_domain_is_checked_unchanged_invalid_name_only_warns(client, w):
    response = edit(client, w, w.legacy, domain='New Types')
    assert response.status_code == 200
    assert response.context['form'].errors == {'domain': [IDENT_ERR]}
    response = edit(client, w, w.legacy, domain='NewTypes')
    assert response.status_code == 302
    assert (stored(w.legacy).domain, stored(w.legacy).name) == ('NewTypes', 'Legacy:Name')
    assert [level for level, _ in msgs(response)] == ['alert-warning']


def test_delete_item_with_invalid_name(client, w):
    response = client.post(url(w, 'del_spec_item', w.legacy), {'change_log': 'removed'})
    assert response.status_code == 302
    item = stored(w.legacy)
    assert (item.status, item.change_log) == ('DEL', 'removed')


def test_split_item_with_invalid_name_is_saved_with_warning(client, w):
    response = edit(client, w, w.legacy, view='split_spec_item', val_set=w.flight.id, n1=2)
    assert response.status_code == 302
    split = SpecItem.objects.get(val_set=w.flight)
    assert (split.domain, split.name, split.n1, split.p_link) == ('Types', 'Legacy:Name', 2, w.legacy.p_link)
    assert msgs(response) == [('alert-warning', "Name 'Legacy:Name' contains characters that are not allowed: only "
                                                "alphanumeric characters, underscores and dashes, dots only inside; "
                                                "please rename the item")]


def test_copy_of_item_with_invalid_name_needs_a_valid_name(client, w):
    response = edit(client, w, w.legacy, view='copy_spec_item', name='Legacy:Copy')
    assert response.status_code == 200
    assert response.context['form'].errors['name'] == [IDENT_ERR]
    response = edit(client, w, w.legacy, view='copy_spec_item', name='Legacy_Copy')
    assert response.status_code == 302
    assert SpecItem.objects.get(name='Legacy_Copy').status == 'NEW'
    assert msgs(response) == []


# ============================================================= category rule (DataItem enum value)
def test_delete_data_item_with_invalid_enum_value(client, w):
    response = client.post(url(w, 'del_spec_item', w.cur_mode), {'change_log': 'gone'})
    assert response.status_code == 302
    assert stored(w.cur_mode).status == 'DEL'


def test_edit_title_of_data_item_with_invalid_enum_value_is_saved_with_warning(client, w):
    response = edit(client, w, w.cur_mode, title='Current mode')
    assert response.status_code == 302
    item = stored(w.cur_mode)
    assert (item.title, item.value, item.status) == ('Current mode', '5', 'MOD')
    assert msgs(response) == [('alert-warning', ENUM_ERR + '; please correct the value')]


def test_edit_value_of_data_item_to_another_invalid_value_is_an_error(client, w):
    response = edit(client, w, w.cur_mode, value='6')
    assert response.status_code == 200
    assert response.context['form'].non_field_errors() == [ENUM_ERR]
    assert (stored(w.cur_mode).value, stored(w.cur_mode).status) == ('5', 'CNF')


def test_edit_type_of_data_item_with_invalid_value_is_an_error(client, w):
    other = make_spec_item(w.project, 'EnumType', 'Types', 'Other', status='CNF', n1=1)
    response = edit(client, w, w.cur_mode, p_link=other.id)
    assert response.status_code == 200
    assert response.context['form'].non_field_errors() == [ENUM_ERR]


def test_edit_value_of_data_item_to_a_valid_reference_fixes_it(client, w):
    response = edit(client, w, w.cur_mode, value='#EnumValue:Types:On')
    assert response.status_code == 302
    assert stored(w.cur_mode).value == '#iref:%d' % w.on.id
    assert msgs(response) == []


def test_split_data_item_with_unchanged_invalid_enum_value_is_saved_with_warning(client, w):
    response = edit(client, w, w.cur_mode, view='split_spec_item', val_set=w.flight.id)
    assert response.status_code == 302
    assert SpecItem.objects.get(val_set=w.flight).value == '5'
    assert msgs(response) == [('alert-warning', ENUM_ERR + '; please correct the value')]


def test_split_data_item_with_a_new_invalid_enum_value_is_an_error(client, w):
    response = edit(client, w, w.cur_mode, view='split_spec_item', val_set=w.flight.id, value='7')
    assert response.status_code == 200
    assert response.context['form'].non_field_errors() == [ENUM_ERR]
    assert not SpecItem.objects.filter(val_set=w.flight).exists()


def test_edit_title_of_legacy_split_instance_with_invalid_enum_value_is_saved_with_warning(client, w):
    # a legacy split instance has its original in p_link; the form gives it the Type of the original
    inst = make_spec_item(w.project, 'DataItem', 'Ctrl', 'CurMode', status='CNF', p_link=w.cur_mode, value='7',
                          p_kind='VAR', val_set=w.flight)
    response = edit(client, w, inst, title='Current mode')
    assert response.status_code == 302
    item = stored(inst)
    assert (item.title, item.value, item.p_link) == ('Current mode', '7', w.mode)
    assert msgs(response) == [('alert-warning', ENUM_ERR + '; please correct the value')]


def test_add_data_item_with_invalid_enum_value_is_an_error(client, w):
    response = client.post('/editor/DataItem/%d/0/Sel_All/0/add_spec_item' % w.project.id, {
        'domain': 'Ctrl', 'name': 'NewMode', 'title': 't', 'value': '5', 'p_link': w.mode.id, 'p_kind': 'VAR'})
    assert response.status_code == 200
    assert response.context['form'].non_field_errors() == [ENUM_ERR]


# ================================================================ eval_ref rule (form)
EVAL_REF_ERR = ('The field "value" of kind eval_ref contains internal reference (\'EnumType\', \'Types\', \'Mode\') '
                'to a spec_item whose field "value" is not of kind eval_ref')


@pytest.fixture
def bad_eval_ref(w):
    return make_spec_item(w.project, 'DataItem', 'Ctrl', 'Calc', status='CNF', p_link=w.int32,
                          value='#iref:%d+1' % w.mode.id, p_kind='VAR')


def test_delete_data_item_with_invalid_eval_ref(client, w, bad_eval_ref):
    response = client.post(url(w, 'del_spec_item', bad_eval_ref), {'change_log': ''})
    assert response.status_code == 302
    assert stored(bad_eval_ref).status == 'DEL'


def test_edit_title_of_data_item_with_invalid_eval_ref_is_saved_with_warning(client, w, bad_eval_ref):
    response = edit(client, w, bad_eval_ref, title='Calculated')
    assert response.status_code == 302
    assert (stored(bad_eval_ref).title, stored(bad_eval_ref).value) == ('Calculated', '#iref:%d+1' % w.mode.id)
    assert msgs(response) == [('alert-warning', EVAL_REF_ERR + '; please correct the value')]


def test_edit_eval_ref_to_another_invalid_reference_is_an_error(client, w, bad_eval_ref):
    response = edit(client, w, bad_eval_ref, value='#EnumType:Types:Mode+2')
    assert response.status_code == 200
    assert response.context['form'].non_field_errors() == [EVAL_REF_ERR]


# ====================================================== stored values which are not choices
def test_delete_item_with_empty_required_field(client, w):
    item = make_spec_item(w.project, 'DataItem', 'Ctrl', 'NoValue', status='CNF', p_link=w.int32, value='',
                          p_kind='PAR')
    response = client.post(url(w, 'del_spec_item', item), {'change_log': ''})
    assert response.status_code == 302
    assert stored(item).status == 'DEL'


def test_delete_item_with_kind_which_is_not_a_choice(client, w):
    item = make_spec_item(w.project, 'DataItem', 'Ctrl', 'OddKind', status='CNF', p_link=w.int32, value='1',
                          p_kind='XYZ')
    response = client.post(url(w, 'del_spec_item', item), {'change_log': ''})
    assert response.status_code == 302
    assert stored(item).status == 'DEL'


EMPTY_VALUE_WARNING = 'Required field Value is empty; please fill it in'
ODD_KIND_WARNING = "Kind 'XYZ' is not one of the choices: CNS, PAR, VAR, CTX, PCK; please select one of them"


@pytest.fixture
def no_value(w):
    """ A Data Item whose required Value is empty """
    return make_spec_item(w.project, 'DataItem', 'Ctrl', 'NoValue', status='CNF', p_link=w.int32, value='',
                          p_kind='PAR')


def test_edit_title_of_item_with_empty_required_field_is_saved_with_warning(client, w, no_value):
    response = edit(client, w, no_value, title='No value yet')
    assert response.status_code == 302
    item = stored(no_value)
    assert (item.title, item.value) == ('No value yet', '')
    assert msgs(response) == [('alert-warning', EMPTY_VALUE_WARNING)]


def test_edit_item_with_empty_required_kind_is_saved_with_warning(client, w):
    item = make_spec_item(w.project, 'DataItem', 'Ctrl', 'NoKind', status='CNF', p_link=w.int32, value='1',
                          p_kind='')
    response = edit(client, w, item, title='No kind yet')
    assert response.status_code == 302
    assert (stored(item).title, stored(item).p_kind) == ('No kind yet', '')
    assert msgs(response) == [('alert-warning', 'Required field Kind is empty; please fill it in')]


def test_fill_in_empty_required_field(client, w, no_value):
    response = edit(client, w, no_value, value='3')
    assert response.status_code == 302
    assert stored(no_value).value == '3'
    assert msgs(response) == []


def test_clearing_a_required_field_is_an_error(client, w):
    response = edit(client, w, w.max_speed, value='')
    assert response.status_code == 200
    assert 'value' in response.context['form'].errors
    assert stored(w.max_speed).value == '5'


def test_copy_of_item_with_empty_required_field_needs_the_field(client, w, no_value):
    response = edit(client, w, no_value, view='copy_spec_item', name='NoValueCopy')
    assert response.status_code == 200
    assert 'value' in response.context['form'].errors
    assert not SpecItem.objects.filter(name='NoValueCopy').exists()


def test_split_item_with_empty_required_field_is_saved_with_warning(client, w, no_value):
    response = edit(client, w, no_value, view='split_spec_item', val_set=w.flight.id)
    assert response.status_code == 302
    assert SpecItem.objects.get(name='NoValue', val_set=w.flight).value == ''
    assert msgs(response) == [('alert-warning', EMPTY_VALUE_WARNING)]


@pytest.fixture
def odd_kind(w):
    """ A Data Item whose Kind is not one of the choices; its select shows the blank option, which the browser
        posts """
    return make_spec_item(w.project, 'DataItem', 'Ctrl', 'OddKind', status='CNF', p_link=w.int32, value='1',
                          p_kind='XYZ')


@pytest.mark.parametrize('posted_kind', ['', 'XYZ'])
def test_edit_title_of_item_with_kind_which_is_not_a_choice_is_saved_with_warning(client, w, odd_kind, posted_kind):
    response = edit(client, w, odd_kind, title='Odd kind', p_kind=posted_kind)
    assert response.status_code == 302
    assert (stored(odd_kind).title, stored(odd_kind).p_kind) == ('Odd kind', 'XYZ')
    assert msgs(response) == [('alert-warning', ODD_KIND_WARNING)]


def test_correct_kind_which_is_not_a_choice(client, w, odd_kind):
    response = edit(client, w, odd_kind, p_kind='VAR')
    assert response.status_code == 302
    assert stored(odd_kind).p_kind == 'VAR'
    assert msgs(response) == []


def test_split_item_with_kind_which_is_not_a_choice_is_saved_with_warning(client, w, odd_kind):
    response = edit(client, w, odd_kind, view='split_spec_item', val_set=w.flight.id, p_kind='')
    assert response.status_code == 302
    assert SpecItem.objects.get(name='OddKind', val_set=w.flight).p_kind == 'XYZ'
    assert msgs(response) == [('alert-warning', ODD_KIND_WARNING)]


def test_kind_which_is_not_a_choice_in_a_new_item_is_an_error(client, w, odd_kind):
    response = edit(client, w, odd_kind, view='copy_spec_item', name='OddKindCopy', p_kind='')
    assert response.status_code == 200
    assert 'p_kind' in response.context['form'].errors


# ================================================ stored value of a field which the category does not have
@pytest.fixture
def type_with_kind(w):
    """ A Data Item Type, a category without Kind, with a stored Kind (the form has it as a hidden field) """
    return make_spec_item(w.project, 'DataItemType', 'Types', 'WithKind', status='CNF', n1=2, p_kind='PR')


def test_edit_item_with_value_in_field_outside_its_category(client, w, type_with_kind):
    response = edit(client, w, type_with_kind, title='With kind')
    assert response.status_code == 302
    assert (stored(type_with_kind).title, stored(type_with_kind).p_kind) == ('With kind', 'PR')
    assert msgs(response) == []


def test_changed_value_in_field_outside_its_category_is_checked(client, w, type_with_kind):
    response = edit(client, w, type_with_kind, title='With kind', p_kind='ZZZ')
    assert response.status_code == 200
    assert 'p_kind' in response.context['form'].errors
    assert stored(type_with_kind).p_kind == 'PR'


def test_split_item_with_value_in_field_outside_its_category(client, w, type_with_kind):
    response = edit(client, w, type_with_kind, view='split_spec_item', val_set=w.flight.id)
    assert response.status_code == 302
    assert SpecItem.objects.filter(name='WithKind', val_set=w.flight).exists()


def test_delete_item_with_value_in_field_outside_its_category(client, w, type_with_kind):
    response = edit(client, w, type_with_kind, view='del_spec_item')
    assert response.status_code == 302
    assert stored(type_with_kind).status == 'DEL'


# ============================================================ link target (form)
@pytest.fixture
def packet(w):
    """ A Packet whose Discriminant (s_link) is a DataItem: only an EnumType is a valid target """
    service = make_spec_item(w.project, 'Service', 'Svc', 'Hk', status='CNF', value='3')
    return make_spec_item(w.project, 'Packet', 'Pk', 'TmHk', status='CNF', p_link=service, s_link=w.max_speed,
                          value='25', p_kind='TM', t1='p', t2='d')


LINK_WARNING = "Discriminant 'Ctrl:MaxSpeed' (DataItem) is not a valid link target; please select another one"


def test_edit_title_of_item_with_invalid_link_target_keeps_the_link_with_warning(client, w, packet):
    response = edit(client, w, packet, title='Housekeeping')
    assert response.status_code == 302
    item = stored(packet)
    assert (item.title, item.s_link) == ('Housekeeping', w.max_speed)
    assert msgs(response) == [('alert-warning', LINK_WARNING)]


def test_edit_offers_the_valid_targets_and_the_stored_one(client, w, packet):
    response = client.get(url(w, 'edit_spec_item', packet))
    assert list(response.context['form'].fields['s_link'].queryset) == [w.max_speed, w.mode]
    response = edit(client, w, packet, s_link=w.mode.id)
    assert response.status_code == 302
    assert stored(packet).s_link == w.mode
    assert msgs(response) == []


def test_split_item_with_invalid_link_target(client, w, packet):
    response = edit(client, w, packet, view='split_spec_item', val_set=w.flight.id)
    assert response.status_code == 302
    assert SpecItem.objects.get(val_set=w.flight).s_link == w.max_speed
    assert msgs(response) == [('alert-warning', LINK_WARNING)]


def test_delete_item_with_invalid_link_target(client, w, packet):
    response = client.post(url(w, 'del_spec_item', packet), {'change_log': ''})
    assert response.status_code == 302
    assert stored(packet).status == 'DEL'


# ===================================================================== integer range
@pytest.mark.parametrize('value', [10**20, -10**20, 2**31, -2**31 - 1])
def test_edit_integer_out_of_range_is_a_form_error(client, w, value):
    response = edit(client, w, w.int32, n1=value)
    assert response.status_code == 200
    assert 'n1' in response.context['form'].errors      # Django's own message (harness rule 3)
    assert stored(w.int32).n1 == 4


@pytest.mark.parametrize('value', [2**31 - 1, -2**31])
def test_edit_integer_at_the_range_limit_is_saved(client, w, value):
    response = edit(client, w, w.int32, n1=value)
    assert response.status_code == 302
    assert stored(w.int32).n1 == value


def test_add_integer_out_of_range_is_a_form_error(client, w):
    response = client.post('/editor/DataItemType/%d/0/Sel_All/0/add_spec_item' % w.project.id, {
        'domain': 'Types', 'name': 'Huge', 'n1': str(10**20)})
    assert response.status_code == 200
    assert 'n1' in response.context['form'].errors
    assert not SpecItem.objects.filter(name='Huge').exists()


@pytest.mark.parametrize('cell', [str(10**20), '-2147483649', '2147483648', '1' + '0' * 5000],
                         ids=['1e20', 'min-1', 'max+1', '5001-digits'])
def test_csv_integer_out_of_range_is_rejected_with_a_reason(client, w, cell):
    response = client.post(import_url(w, 'DataItemType'), csv_upload('DataItemType', [
        {'Domain': 'Types', 'Name': 'Huge', 'Size': cell}, {'Domain': 'Types', 'Name': 'Fine', 'Size': '2147483647'}]))
    assert msgs(response) == [('alert-danger', '1 imported, 1 rejected. Rejected: line 2: Size is out of range '
                                               '(-2147483648 to 2147483647)')]
    assert not SpecItem.objects.filter(name='Huge').exists()
    assert SpecItem.objects.get(name='Fine').n1 == 2147483647


# ======================================================================== CSV import
def test_csv_export_of_item_with_invalid_name_imports_again_with_warning(client, w):
    export = client.get('/editor/DataItemType/%d/0/%d/Sel_All/0/export_spec_items' % (w.project.id, w.default.id))
    assert 'Types|Legacy:Name|' in export.content.decode()
    response = client.post(import_url(w, 'DataItemType'),
                           {'upload_file': SimpleUploadedFile('export.csv', export.content)})
    # rows in domain:name order: line 2 Types:Int32, line 3 Types:Legacy:Name
    assert msgs(response) == [('alert-warning', "2 imported, 0 rejected. Warnings: line 3: Name 'Legacy:Name' "
                                                "contains characters that are not allowed: only alphanumeric "
                                                "characters, underscores and dashes, dots only inside; please "
                                                "rename the item")]
    assert stored(w.legacy).status == 'MOD'
    again = client.get('/editor/DataItemType/%d/0/%d/Sel_All/0/export_spec_items' % (w.project.id, w.default.id))
    assert again.content == export.content


def test_csv_new_row_with_invalid_identifier_is_imported_with_warning(client, w):
    response = client.post(import_url(w, 'DataItemType'), csv_upload('DataItemType', [
        {'Domain': '.Types', 'Name': 'a b', 'Size': '1'}]))
    assert msgs(response) == [('alert-warning',
                               "1 imported, 0 rejected. Warnings: line 2: Domain '.Types' contains characters that "
                               "are not allowed: only alphanumeric characters, underscores and dashes, dots only "
                               "inside; please rename the item; Name 'a b' contains characters that are not "
                               "allowed: only alphanumeric characters, underscores and dashes, dots only inside; "
                               "please rename the item")]
    assert SpecItem.objects.get(domain='.Types', name='a b').status == 'NEW'


def test_csv_kind_which_is_not_a_choice_is_imported_with_warning(client, w, packet):
    response = client.post(import_url(w, 'PacketPar'), csv_upload('PacketPar', [
        {'Domain': 'Pk', 'Name': 'par1', 'Title': 't', 'Role': 'XYZ', 'Packet': 'Pk:TmHk',
         'Data Item': 'Ctrl:MaxSpeed', 'Position': '1', 'Group Size': '0', 'Rep counter': '0'},
        {'Domain': 'Pk', 'Name': 'par2', 'Title': 't', 'Role': 'HK', 'Packet': 'Pk:TmHk',
         'Data Item': 'Ctrl:MaxSpeed', 'Position': '2', 'Group Size': '0', 'Rep counter': '0'}]))
    assert msgs(response) == [('alert-warning', "2 imported, 0 rejected. Warnings: line 2: Role 'XYZ' is not one "
                                                "of the choices: DISC, HK, PCK; please select one of them")]
    assert SpecItem.objects.get(name='par1').p_kind == 'XYZ'


def test_csv_link_target_of_wrong_category_is_imported_with_warning(client, w):
    make_spec_item(w.project, 'Service', 'Svc', 'Hk', status='CNF', value='3')
    row = {'Domain': 'Pk', 'Name': 'TmHk', 'Title': 't', 'Sub-Type': '25', 'Type': 'Svc:Hk', 'Kind': 'TM',
           'Parameters': 'p', 'Destination': 'd'}
    response = client.post(import_url(w, 'Packet'), csv_upload('Packet', [
        dict(row, Discriminant='Ctrl:MaxSpeed'), dict(row, Name='TmMode', Discriminant='Types:Mode')]))
    assert msgs(response) == [('alert-warning', '2 imported, 0 rejected. Warnings: line 2: ' + LINK_WARNING)]
    assert SpecItem.objects.get(name='TmHk').s_link == w.max_speed


def test_csv_data_item_type_of_wrong_category_is_imported_with_warning(client, w):
    row = {'Domain': 'Ctrl', 'Name': 'Speed', 'Title': 't', 'Value': '1', 'Type': 'Types:On', 'Kind': 'PAR'}
    response = client.post(import_url(w, 'DataItem'), csv_upload('DataItem', [row]))
    assert msgs(response) == [('alert-warning', "1 imported, 0 rejected. Warnings: line 2: Type 'Types:On' "
                                                "(EnumValue) is not a valid link target; please select another one")]


def test_csv_data_item_enum_violation_is_imported_with_warning(client, w):
    row = {'Domain': 'Ctrl', 'Name': 'NewMode', 'Title': 't', 'Type': 'Types:Mode', 'Kind': 'VAR'}
    response = client.post(import_url(w, 'DataItem'), csv_upload('DataItem', [
        dict(row, Value='5'), dict(row, Name='GoodMode', Value='#iref:%d' % w.on.id)]))
    assert msgs(response) == [('alert-warning',
                               '2 imported, 0 rejected. Warnings: line 2: ' + ENUM_ERR + '; please correct the value')]
    assert SpecItem.objects.get(name='NewMode').value == '5'


# ===================================================================== Find & Replace
@pytest.fixture
def pars(w, packet):
    return [make_spec_item(w.project, 'PacketPar', 'Pk', name, status='CNF', p_link=packet, s_link=w.max_speed,
                           p_kind=kind, n1=n) for n, (name, kind) in enumerate([('par1', 'HK'), ('par2', 'PCK')])]


def find_replace(client, w, cat, field, find, replace):
    return client.post(list_url(w, cat), {'field': field, 'find': find, 'replace': replace}, **XHR)


def test_find_replace_kind_to_a_value_which_is_not_a_choice_is_refused(client, w, pars):
    response = find_replace(client, w, 'PacketPar', 'p_kind', 'HK', 'XYZ')
    assert response.status_code == 400
    assert response.json() == {'errors': {'__all__': [{
        'message': "Error: Role 'XYZ' is not one of the choices: DISC, HK, PCK (item Pk:par1)", 'code': ''}]}}
    assert [stored(p).p_kind for p in pars] == ['HK', 'PCK']


def test_find_replace_kind_to_a_choice(client, w, pars):
    response = find_replace(client, w, 'PacketPar', 'p_kind', 'HK', 'DISC')
    assert response.json() == {'updated_count': 1}
    assert stored(pars[0]).p_kind == 'DISC'


def test_find_replace_corrects_a_stored_kind(client, w, pars):
    SpecItem.objects.filter(id=pars[0].id).update(p_kind='HKX')
    response = find_replace(client, w, 'PacketPar', 'p_kind', 'HKX', 'HK')
    assert response.json() == {'updated_count': 1}
    assert stored(pars[0]).p_kind == 'HK'


def test_find_replace_in_other_fields_of_items_with_stored_violations(client, w, pars):
    SpecItem.objects.filter(id=pars[0].id).update(p_kind='XYZ')
    response = find_replace(client, w, 'PacketPar', 'title', 'Title', 'Heading')
    assert response.json() == {'updated_count': 2}
    response = find_replace(client, w, 'DataItemType', 'title', 'Legacy', 'Old')
    assert response.json() == {'updated_count': 1}


def test_find_replace_of_an_invalid_name_into_another_invalid_name_is_refused(client, w):
    response = find_replace(client, w, 'DataItemType', 'name', 'Name', 'Nom')
    assert response.status_code == 400
    assert response.json()['errors']['__all__'][0]['message'] == IDENT_ERR + ' (item Types:Legacy:Name)'
    response = find_replace(client, w, 'DataItemType', 'name', ':', '_')
    assert response.json() == {'updated_count': 1}
    assert stored(w.legacy).name == 'Legacy_Name'


def test_find_replace_data_item_value_into_invalid_enum_value_is_refused(client, w):
    w.cur_mode.value = '#iref:%d' % w.on.id
    w.cur_mode.save()
    response = find_replace(client, w, 'DataItem', 'value', '#iref:%d' % w.on.id, '7')
    assert response.status_code == 400
    assert response.json()['errors']['__all__'][0]['message'] == ENUM_ERR + ' (item Ctrl:CurMode)'


# ====================================================================== FW Profile
SVG = '<svg xmlns="http://www.w3.org/2000/svg"><desc>%s</desc></svg>'


def diagram_row(name, svg=SVG % 'new'):
    json_rep = '{"globals": {"fwprop": {"smTags": "Dom"}}}'
    return (77, 1, name, 3, 'Procedure', datetime(2024, 5, 5, tzinfo=timezone.utc), json_rep, svg, 11, 22)


def fake_fw_profile(*results):
    """ Fake MySQLdb.connect of the FW Profile database (harness rule 7): fetchall returns the results in turn """
    cursor = mock.Mock()
    cursor.fetchall.side_effect = list(results)
    conn = mock.Mock()
    conn.cursor.return_value = cursor
    return mock.patch('editor.ext_cats.mdb.connect', return_value=conn)


FW_WARNING = ("Name 'Bad:Model' contains characters that are not allowed: only alphanumeric characters, underscores "
              "and dashes, dots only inside; please rename it in FW Profile")


def test_add_model_with_invalid_name_is_accepted_with_warning(client, w):
    app = make_application(w.project, 'App', cats='Model')
    with fake_fw_profile([diagram_row('Bad:Model')], [diagram_row('Bad:Model')]):
        response = client.post('/editor/Model/%d/%d/Sel_All/0/add_spec_item' % (w.project.id, app.id), {
            'ext_item': '77', 'title': 'T', 'p_kind': 'SM', 'change_log': '', 'n1': '0', 'n2': '0', 'n3': '0',
            's_kind': 'INV', 's_data': '{}'})
    assert response.status_code == 302
    item = SpecItem.objects.get(cat='Model')
    assert (item.domain, item.name, item.n3) == ('Dom', 'Bad:Model', 77)
    assert msgs(response) == [('alert-warning', FW_WARNING)]


def test_refresh_model_with_invalid_name_is_accepted_with_warning(client, w):
    app = make_application(w.project, 'App', cats='Model')
    item = make_spec_item(w.project, 'Model', 'Dom', 'Good', application=app, n3=77, value=SVG % 'old',
                          p_kind='SM', status='NEW')
    with fake_fw_profile([diagram_row('Bad:Model')]):
        response = client.post(url(w, 'refresh_spec_item', item, app=app.id))
    assert response.status_code == 302
    assert stored(item).name == 'Bad:Model'
    assert msgs(response) == [('alert-warning', FW_WARNING)]


def test_edit_title_of_model_with_invalid_name_warns_about_fw_profile(client, w):
    app = make_application(w.project, 'App', cats='Model')
    item = make_spec_item(w.project, 'Model', 'Dom', 'Bad:Model', application=app, n3=77, value=SVG % 'old',
                          p_kind='SM', status='NEW')
    response = edit(client, w, item, title='Renamed title')
    assert response.status_code == 302
    assert stored(item).title == 'Renamed title'
    assert msgs(response) == [('alert-warning', FW_WARNING)]


# ======================================================================= check function
def test_check_item_values_new_changed_stored_and_external_values(w):
    from editor.item_checks import check_item_values
    values = {'domain': 'Types', 'name': 'Legacy:Name', 'p_kind': 'XYZ'}
    errors, warnings = check_item_values('DataItem', w.project, None, values)
    assert errors == [('name', IDENT_ERR), ('p_kind', "Error: Kind 'XYZ' is not one of the choices: CNS, PAR, "
                                                      "VAR, CTX, PCK")]
    assert warnings == []
    errors, warnings = check_item_values('DataItem', w.project, None, values, stored=dict(values, name='Old'))
    assert errors == [('name', IDENT_ERR)]
    assert warnings == ["Kind 'XYZ' is not one of the choices: CNS, PAR, VAR, CTX, PCK; please select one of them"]
    errors, warnings = check_item_values('DataItem', w.project, None, values, stored=dict(values, name='Old'),
                                         warn_stored=False)
    assert (errors, warnings) == ([('name', IDENT_ERR)], [])
    # FW Profile attributes (Model: domain and name) are never an error
    errors, warnings = check_item_values('Model', w.project, None, {'name': 'Bad:Model'})
    assert (errors, warnings) == ([], [FW_WARNING])


def test_check_item_values_only_checks_given_attributes(w):
    from editor.item_checks import check_item_values
    assert check_item_values('DataItem', w.project, None, {'title': 'a:b', 'value': '5'}) == ([], [])
    assert check_item_values('DataItem', w.project, None, {'value': '5', 'p_link': w.mode}) == ([(None, ENUM_ERR)], [])
