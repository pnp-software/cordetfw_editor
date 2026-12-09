"""
GitHub #21: category-specific checks of PUS packets, as validators of the project configuration.

1. A derived packet cannot have a parameter with role 'Discriminant' (PacketPar)
2. A derived packet must have a parent with a discriminant (DerPacket)
3. A parent packet with derived packets attached to it must have a discriminant (Packet)
4. In a parent packet with a discriminant, the type (DataItem Type) of the parameter acting as Discriminant must be the
   discriminant of the packet (PacketPar; reverse direction on Packet and on DataItem)

A save which creates a violation is refused; a violation which the stored item already has is a warning shown after
the save, so existing data stays editable. Delete and split are never blocked. A CSV import reports violations as
warnings and imports the row; Find & Replace which creates a violation is refused.
"""
import csv
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from editor.cat_validators import VALIDATORS, check_validator_specs
from editor.config_cleanup import copy_config
from editor.config_validation import validate_config
from editor.models import SpecItem, ValSet
from editor.project_config import load_template, new_project_config
from editor.views import get_config_editor_meta
from tests.project_config.base import TEMPLATE, World, add_payload, make_item, refresh

pytestmark = pytest.mark.django_db

R1 = "A derived packet cannot have a parameter with role 'Discriminant'"
R2 = 'A derived packet must have a parent with a discriminant'
R3 = 'A parent packet with derived packets attached to it must have a discriminant'
R4 = ('In a parent packet with a discriminant, the type of the parameter acting as Discriminant must be the same as '
      'the discriminant attribute of the packet itself')
XHR = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


def saved_with(item, message):
    """The warning after saving an item which already violated a rule."""
    return '%s:%s was saved, but it still violates a rule: %s' % (item.domain, item.name, message)


def messages_of(response):
    return [(m.tags, str(m)) for m in response.wsgi_request._messages]


def non_field_errors(response):
    assert response.status_code == 200
    return response.context['form'].non_field_errors()


class Pus:
    """A service with a packet whose discriminant is an enumerated type, its derived packet and parameters."""

    def __init__(self, client):
        self.w = w = World(client)
        p = w.project
        self.service = make_item(p, 'Service', 'Srv', 'Hk', status='CNF', value='3')
        self.kind_type = make_item(p, 'EnumType', 'Enums', 'PktKind', status='CNF', n1=8)
        self.other_type = make_item(p, 'EnumType', 'Enums', 'Other', status='CNF', n1=8)
        self.kind_a = make_item(p, 'EnumValue', 'Enums', 'KindA', status='CNF', s_link=self.kind_type, value='1')
        self.other_a = make_item(p, 'EnumValue', 'Enums', 'OtherA', status='CNF', s_link=self.other_type, value='1')
        self.uint = make_item(p, 'DataItemType', 'Types', 'UInt8', status='CNF', n1=8)
        self.kind_item = make_item(p, 'DataItem', 'Ctrl', 'PktKind', status='CNF', p_link=self.kind_type,
                                   p_kind='PCK', value='#iref:%d' % self.kind_a.id)
        self.other_item = make_item(p, 'DataItem', 'Ctrl', 'Other', status='CNF', p_link=self.other_type,
                                    p_kind='PCK', value='#iref:%d' % self.other_a.id)
        self.count_item = make_item(p, 'DataItem', 'Ctrl', 'Count', status='CNF', p_link=self.uint, p_kind='PCK',
                                    value='0')
        self.report = self.packet('Report', discriminant=self.kind_type)
        self.plain = self.packet('Plain')
        self.report_a = self.der_packet('Report_A', self.report)
        self.report_kind = self.par('Report_Kind', 'DISC', self.report, self.kind_item)

    def packet(self, name, discriminant=None, status='CNF'):
        return make_item(self.w.project, 'Packet', 'Srv', name, status=status, title='Title of ' + name,
                         p_link=self.service, s_link=discriminant, p_kind='TM', value='1', t1='pars', t2='ground')

    def der_packet(self, name, parent, status='CNF'):
        return make_item(self.w.project, 'DerPacket', 'Srv', name, status=status, title='Title of ' + name,
                         s_link=parent, p_link=self.kind_a, t1='pars')

    def par(self, name, role, packet, data_item, domain='Srv', status='CNF'):
        return make_item(self.w.project, 'PacketPar', domain, name, status=status, title='Title of ' + name,
                         p_kind=role, p_link=packet, s_link=data_item, n1=1, n2=1, n3=0)

    def add(self, cat, **fields):
        payload = add_payload(cat, {}, domain='New', name='Item', **fields)
        return self.w.client.post(self.w.add_url(cat), payload)

    def post_form(self, view, item, **changes):
        url = self.w.item_url(view, item)
        return self.w.client.post(url, self.w.form_payload(url, **changes))

    def edit(self, item, **changes):
        return self.post_form('edit_spec_item', item, **changes)

    def copy(self, item, **changes):
        return self.post_form('copy_spec_item', item, name='Copied', **changes)

    def delete(self, item):
        return self.post_form('del_spec_item', item, change_log='Removed')

    def split(self, item):
        alt = ValSet.objects.create(project=self.w.project, name='Alt', desc='Alternative')
        return self.post_form('split_spec_item', item, val_set=alt.id), alt

    def replace(self, cat, field, find, replace, sel_val='Sel_All', **headers):
        return self.w.client.post(self.w.list_url(cat, sel_val=sel_val),
                                  {'field': field, 'find': find, 'replace': replace}, **headers)

    def import_csv(self, cat, rows):
        labels = [attr['label'] for attr in TEMPLATE['cats'][cat]['attrs'].values()]
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=labels, delimiter=TEMPLATE['general']['csv_sep'],
                                lineterminator='\r\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({label: row.get(label, '') for label in labels})
        url = self.w.url('import_spec_items', cat, self.w.project.id, 0, self.w.default_val_set.id, 'Sel_All')
        return self.w.client.post(url, {'upload_file': SimpleUploadedFile('items.csv', out.getvalue().encode())})


@pytest.fixture
def pus(client):
    return Pus(client)


def par_payload(pus, role, packet, data_item):
    return dict(p_kind=role, p_link=packet.id, s_link=data_item.id)


def created(cat, name='Item'):
    return SpecItem.objects.filter(cat=cat, name=name).exists()


# ------------------------------------------------------------------ rule 1: no parameter with role DISC in a derived packet

def test_rule1_add_disc_parameter_to_derived_packet_is_refused(pus):
    response = pus.add('PacketPar', **par_payload(pus, 'DISC', pus.report_a, pus.kind_item))
    assert non_field_errors(response) == [R1]
    assert not created('PacketPar')


@pytest.mark.parametrize('role', ['HK', 'PCK'])
def test_rule1_other_roles_in_a_derived_packet_are_accepted(pus, role):
    response = pus.add('PacketPar', **par_payload(pus, role, pus.report_a, pus.kind_item))
    assert response.status_code == 302
    assert created('PacketPar')


def test_rule1_edit_role_to_disc_in_derived_packet_is_refused(pus):
    par = pus.par('ReportA_Count', 'HK', pus.report_a, pus.count_item)
    response = pus.edit(par, p_kind='DISC')
    assert non_field_errors(response) == [R1]
    assert refresh(par).p_kind == 'HK'


def test_rule1_edit_moving_a_disc_parameter_to_a_derived_packet_is_refused(pus):
    response = pus.edit(pus.report_kind, p_link=pus.report_a.id)
    assert non_field_errors(response) == [R1]
    assert refresh(pus.report_kind).p_link_id == pus.report.id


def test_rule1_copy_of_disc_parameter_into_derived_packet_is_refused(pus):
    response = pus.copy(pus.report_kind, p_link=pus.report_a.id)
    assert non_field_errors(response) == [R1]
    assert not created('PacketPar', 'Copied')


def test_rule1_existing_violation_allows_editing_with_a_warning(pus):
    par = pus.par('ReportA_Disc', 'DISC', pus.report_a, pus.kind_item)
    response = pus.edit(par, title='New title')
    assert response.status_code == 302
    assert refresh(par).title == 'New title'
    assert messages_of(response) == [('alert-warning', saved_with(par, R1))]


def test_rule1_existing_violation_is_removed_by_changing_the_role(pus):
    par = pus.par('ReportA_Disc', 'DISC', pus.report_a, pus.kind_item)
    response = pus.edit(par, p_kind='PCK')
    assert response.status_code == 302
    assert messages_of(response) == []


def test_rule1_existing_violation_can_be_deleted(pus):
    par = pus.par('ReportA_Disc', 'DISC', pus.report_a, pus.kind_item)
    response = pus.delete(par)
    assert response.status_code == 302
    assert refresh(par).status == 'DEL'


def test_rule1_copy_of_an_existing_violation_is_refused(pus):
    par = pus.par('ReportA_Disc', 'DISC', pus.report_a, pus.kind_item)
    response = pus.copy(par)
    assert non_field_errors(response) == [R1]


def test_rule1_find_and_replace_of_the_role_is_refused(pus):
    par = pus.par('InDer', 'HK', pus.report_a, pus.count_item, domain='Fr')
    response = pus.replace('PacketPar', 'p_kind', 'HK', 'DISC', sel_val='Fr', **XHR)
    assert response.status_code == 400
    assert response.json() == {'errors': {'__all__': [{'message': 'Error: Fr:InDer: ' + R1, 'code': ''}]}}
    assert refresh(par).p_kind == 'HK'


def test_rule1_find_and_replace_without_ajax_shows_the_error(pus):
    par = pus.par('InDer', 'HK', pus.report_a, pus.count_item, domain='Fr')
    response = pus.replace('PacketPar', 'p_kind', 'HK', 'DISC', sel_val='Fr')
    assert response.status_code == 200
    assert response.context['find_replace_form'].non_field_errors() == ['Error: Fr:InDer: ' + R1]
    assert refresh(par).p_kind == 'HK'


def test_rule1_find_and_replace_of_other_fields_of_an_existing_violation_is_accepted(pus):
    par = pus.par('ReportA_Disc', 'DISC', pus.report_a, pus.kind_item, domain='Fr')
    response = pus.replace('PacketPar', 'title', 'Title', 'Heading', sel_val='Fr', **XHR)
    assert response.json() == {'updated_count': 1}
    assert refresh(par).title == 'Heading of ReportA_Disc'


def test_rule1_csv_import_imports_the_row_with_a_warning(pus):
    response = pus.import_csv('PacketPar', [{
        'Domain': 'Imp', 'Name': 'Disc', 'Title': 'T', 'Role': 'DISC', 'Packet': 'Srv:Report_A',
        'Data Item': 'Ctrl:PktKind', 'Position': '1', 'Group Size': '1', 'Rep counter': '0', 'ValSet': 'Default'}])
    assert messages_of(response) == [('alert-warning', '1 imported, 0 rejected. Warnings: line 2: ' + R1)]
    assert SpecItem.objects.get(domain='Imp', name='Disc').p_link_id == pus.report_a.id


# ------------------------------------------------------------------ rules 2 and 3: the parent of a derived packet has a discriminant

def der_payload(parent, value):
    return dict(s_link=parent.id, p_link=value.id)


def test_rule2_add_derived_packet_to_parent_without_discriminant_is_refused(pus):
    response = pus.add('DerPacket', **der_payload(pus.plain, pus.kind_a))
    assert non_field_errors(response) == [R2]
    assert not created('DerPacket')


def test_rule2_add_derived_packet_to_parent_with_discriminant_is_accepted(pus):
    response = pus.add('DerPacket', **der_payload(pus.report, pus.kind_a))
    assert response.status_code == 302
    assert messages_of(response) == []
    assert created('DerPacket')


def test_rule2_edit_moving_to_a_parent_without_discriminant_is_refused(pus):
    response = pus.edit(pus.report_a, s_link=pus.plain.id)
    assert non_field_errors(response) == [R2]
    assert refresh(pus.report_a).s_link_id == pus.report.id


def test_rule2_copy_to_a_parent_without_discriminant_is_refused(pus):
    response = pus.copy(pus.report_a, s_link=pus.plain.id)
    assert non_field_errors(response) == [R2]
    assert not created('DerPacket', 'Copied')


@pytest.fixture
def legacy(pus):
    """Stored data which breaks rules 2 and 3: a packet without discriminant with a derived packet."""
    packet = pus.packet('Legacy')
    return packet, pus.der_packet('Legacy_A', packet)


def test_rule2_existing_violation_allows_editing_with_a_warning(pus, legacy):
    packet, derived = legacy
    response = pus.edit(derived, title='New title')
    assert response.status_code == 302
    assert refresh(derived).title == 'New title'
    assert messages_of(response) == [('alert-warning', saved_with(derived, R2))]


def test_rule2_existing_violation_cannot_be_moved_to_another_parent_without_discriminant(pus, legacy):
    packet, derived = legacy
    response = pus.edit(derived, s_link=pus.plain.id)
    assert non_field_errors(response) == [R2]
    assert refresh(derived).s_link_id == packet.id


def test_rule2_existing_violation_can_be_deleted_and_split(pus, legacy):
    packet, derived = legacy
    response, alt = pus.split(derived)
    assert response.status_code == 302
    assert SpecItem.objects.filter(cat='DerPacket', val_set=alt, name='Legacy_A').exists()
    response = pus.delete(derived)
    assert response.status_code == 302
    assert refresh(derived).status == 'DEL'


def test_rule2_csv_import_imports_the_row_with_a_warning(pus):
    response = pus.import_csv('DerPacket', [{
        'Domain': 'Imp', 'Name': 'Der', 'Title': 'T', 'Parent Packet': 'Srv:Plain', 'Discriminant': 'Enums:KindA',
        'Parameters': 'pars', 'ValSet': 'Default'}])
    assert messages_of(response) == [('alert-warning', '1 imported, 0 rejected. Warnings: line 2: ' + R2)]
    assert SpecItem.objects.get(domain='Imp', name='Der').s_link_id == pus.plain.id


def test_rule3_removing_the_discriminant_of_a_parent_packet_is_refused(pus):
    pus.der_packet('Report_B', pus.report)
    response = pus.edit(pus.report, s_link='')
    assert non_field_errors(response) == [R3 + ': Srv:Report_A, Srv:Report_B']
    assert refresh(pus.report).s_link_id == pus.kind_type.id


def test_rule3_names_at_most_ten_derived_packets(pus):
    for i in range(11):
        pus.der_packet('Report_%02d' % i, pus.report)
    response = pus.edit(pus.report, s_link='')
    names = ', '.join(['Srv:Report_%02d' % i for i in range(10)])
    assert non_field_errors(response) == [R3 + ': ' + names + ', and 2 more']


def test_rule3_a_hidden_discriminant_keeps_its_stored_value(pus):
    # The form does not show the attribute and the view keeps the stored value: the rules check that value
    config = copy_config(pus.w.project.config)
    config['cats']['Packet']['attrs']['s_link']['hidden'] = True
    pus.w.project.config = config
    pus.w.project.save(update_fields=['config'])
    url = pus.w.item_url('edit_spec_item', pus.report)
    payload = pus.w.form_payload(url, title='New title')
    payload.pop('s_link', None)
    response = pus.w.client.post(url, payload)
    assert response.status_code == 302
    assert messages_of(response) == []
    assert (refresh(pus.report).title, refresh(pus.report).s_link_id) == ('New title', pus.kind_type.id)


def test_rule3_deleted_and_obsolete_derived_packets_do_not_count(pus):
    packet = pus.packet('Old', discriminant=pus.kind_type)
    pus.der_packet('Old_A', packet, status='DEL')
    pus.der_packet('Old_B', packet, status='OBS')
    response = pus.edit(packet, s_link='')
    assert response.status_code == 302
    assert refresh(packet).s_link_id is None


def test_rule3_setting_a_discriminant_on_a_packet_without_derived_packets_is_accepted(pus):
    response = pus.edit(pus.plain, s_link=pus.other_type.id)
    assert response.status_code == 302
    assert messages_of(response) == []


def test_rule3_copy_of_a_parent_packet_without_discriminant_is_accepted(pus):
    response = pus.copy(pus.report, s_link='')
    assert response.status_code == 302
    assert SpecItem.objects.get(cat='Packet', name='Copied').s_link_id is None


def test_rule3_existing_violation_allows_editing_with_a_warning(pus, legacy):
    packet, derived = legacy
    response = pus.edit(packet, title='New title')
    assert response.status_code == 302
    assert refresh(packet).title == 'New title'
    assert messages_of(response) == [('alert-warning', saved_with(packet, R3 + ': Srv:Legacy_A'))]


def test_rule3_existing_violation_is_removed_by_setting_a_discriminant(pus, legacy):
    packet, derived = legacy
    response = pus.edit(packet, s_link=pus.kind_type.id)
    assert response.status_code == 302
    assert messages_of(response) == []


def test_rule3_existing_violation_can_be_deleted(pus, legacy):
    packet, derived = legacy
    response = pus.delete(packet)
    assert response.status_code == 302
    assert refresh(packet).status == 'DEL'


def test_rule3_csv_import_imports_the_row_with_a_warning(pus):
    response = pus.import_csv('Packet', [{
        'Domain': 'Srv', 'Name': 'Report', 'Title': 'T', 'Sub-Type': '1', 'Type': 'Srv:Hk', 'Discriminant': '',
        'Kind': 'TM', 'Parameters': 'pars', 'Destination': 'ground', 'ValSet': 'Default'}])
    assert messages_of(response) == [
        ('alert-warning', '1 imported, 0 rejected. Warnings: line 2: ' + R3 + ': Srv:Report_A')]
    assert refresh(pus.report).s_link_id is None


# ------------------------------------------------------------------ rule 4: the type of the DISC parameter is the discriminant

def test_rule4_add_disc_parameter_of_another_type_is_refused(pus):
    response = pus.add('PacketPar', **par_payload(pus, 'DISC', pus.report, pus.other_item))
    assert non_field_errors(response) == [R4]
    assert not created('PacketPar')


def test_rule4_add_disc_parameter_of_the_discriminant_type_is_accepted(pus):
    response = pus.add('PacketPar', **par_payload(pus, 'DISC', pus.report, pus.kind_item))
    assert response.status_code == 302
    assert created('PacketPar')


@pytest.mark.parametrize('role', ['HK', 'PCK'])
def test_rule4_other_roles_may_have_any_type(pus, role):
    response = pus.add('PacketPar', **par_payload(pus, role, pus.report, pus.count_item))
    assert response.status_code == 302


def test_rule4_does_not_apply_to_a_packet_without_discriminant(pus):
    response = pus.add('PacketPar', **par_payload(pus, 'DISC', pus.plain, pus.count_item))
    assert response.status_code == 302
    assert messages_of(response) == []


def test_rule4_edit_data_item_of_disc_parameter_to_another_type_is_refused(pus):
    response = pus.edit(pus.report_kind, s_link=pus.count_item.id)
    assert non_field_errors(response) == [R4]
    assert refresh(pus.report_kind).s_link_id == pus.kind_item.id


def test_rule4_edit_role_to_disc_with_another_type_is_refused(pus):
    par = pus.par('Report_Count', 'HK', pus.report, pus.count_item)
    response = pus.edit(par, p_kind='DISC')
    assert non_field_errors(response) == [R4]


def test_rule4_copy_with_another_type_is_refused(pus):
    response = pus.copy(pus.report_kind, s_link=pus.other_item.id)
    assert non_field_errors(response) == [R4]
    assert not created('PacketPar', 'Copied')


def test_rule4_changing_the_discriminant_of_the_packet_is_refused(pus):
    response = pus.edit(pus.report, s_link=pus.other_type.id)
    assert non_field_errors(response) == [R4 + ': Srv:Report_Kind']
    assert refresh(pus.report).s_link_id == pus.kind_type.id


def test_rule4_setting_a_discriminant_of_another_type_on_a_packet_with_disc_parameter_is_refused(pus):
    par = pus.par('Plain_Kind', 'DISC', pus.plain, pus.kind_item)
    response = pus.edit(pus.plain, s_link=pus.other_type.id)
    assert non_field_errors(response) == [R4 + ': Srv:Plain_Kind']
    response = pus.edit(pus.plain, s_link=pus.kind_type.id)
    assert response.status_code == 302
    assert refresh(par).p_link_id == pus.plain.id


def test_rule4_changing_the_type_of_the_data_item_of_a_disc_parameter_is_refused(pus):
    response = pus.edit(pus.kind_item, p_link=pus.uint.id, value='3')
    assert non_field_errors(response) == [R4 + ': Srv:Report_Kind']
    assert refresh(pus.kind_item).p_link_id == pus.kind_type.id


def test_rule4_changing_the_type_of_a_data_item_without_disc_parameters_is_accepted(pus):
    pus.par('Report_Count', 'HK', pus.report, pus.count_item)
    response = pus.edit(pus.count_item, p_link=pus.other_type.id, value='#iref:%d' % pus.other_a.id)
    assert response.status_code == 302
    assert refresh(pus.count_item).p_link_id == pus.other_type.id


@pytest.fixture
def mismatch(pus):
    """Stored data which breaks rule 4: a DISC parameter whose type is not the discriminant of its packet."""
    return pus.par('Report_Bad', 'DISC', pus.report, pus.other_item)


def test_rule4_existing_violation_allows_editing_the_parameter_with_a_warning(pus, mismatch):
    response = pus.edit(mismatch, title='New title')
    assert response.status_code == 302
    assert refresh(mismatch).title == 'New title'
    assert messages_of(response) == [('alert-warning', saved_with(mismatch, R4))]


def test_rule4_existing_violation_allows_editing_the_packet_with_a_warning(pus, mismatch):
    response = pus.edit(pus.report, title='New title')
    assert response.status_code == 302
    assert messages_of(response) == [('alert-warning', saved_with(pus.report, R4 + ': Srv:Report_Bad'))]


def test_rule4_existing_violation_allows_editing_the_data_item_with_a_warning(pus, mismatch):
    response = pus.edit(pus.other_item, title='New title')
    assert response.status_code == 302
    assert messages_of(response) == [('alert-warning', saved_with(pus.other_item, R4 + ': Srv:Report_Bad'))]


def test_rule4_changing_the_discriminant_of_a_packet_with_an_existing_violation(pus, mismatch):
    # Report_Kind (type PktKind) agrees with the discriminant, Report_Bad (type Other) does not. With discriminant
    # Other, Report_Kind disagrees (a new violation) and Report_Bad agrees.
    response = pus.edit(pus.report, s_link=pus.other_type.id)
    assert non_field_errors(response) == [R4 + ': Srv:Report_Kind']


def test_rule4_changing_the_discriminant_to_another_mismatch_is_refused(pus):
    # The stored parameter disagrees with the discriminant; a save which changes the discriminant to another type
    # it disagrees with creates a new violation (only a save which keeps the values involved is a warning)
    packet = pus.packet('Old', discriminant=pus.kind_type)
    pus.par('Old_Kind', 'DISC', packet, pus.count_item)
    third = make_item(pus.w.project, 'EnumType', 'Enums', 'Third', status='CNF', n1=8)
    response = pus.edit(packet, s_link=third.id)
    assert non_field_errors(response) == [R4 + ': Srv:Old_Kind']
    response = pus.edit(packet, title='Kept')
    assert messages_of(response) == [('alert-warning', saved_with(packet, R4 + ': Srv:Old_Kind'))]


def test_rule4_existing_violation_can_be_deleted(pus, mismatch):
    response = pus.delete(mismatch)
    assert response.status_code == 302
    assert refresh(mismatch).status == 'DEL'


def test_rule4_find_and_replace_of_the_role_is_refused(pus):
    par = pus.par('Count', 'HK', pus.report, pus.count_item, domain='Fr')
    response = pus.replace('PacketPar', 'p_kind', 'HK', 'DISC', sel_val='Fr', **XHR)
    assert response.status_code == 400
    assert response.json() == {'errors': {'__all__': [{'message': 'Error: Fr:Count: ' + R4, 'code': ''}]}}
    assert refresh(par).p_kind == 'HK'


def test_rule4_find_and_replace_of_the_role_creating_no_violation_is_accepted(pus):
    par = pus.par('Kind', 'HK', pus.report, pus.kind_item, domain='Fr')
    response = pus.replace('PacketPar', 'p_kind', 'HK', 'DISC', sel_val='Fr', **XHR)
    assert response.json() == {'updated_count': 1}
    assert refresh(par).p_kind == 'DISC'


def test_rule4_csv_import_imports_the_row_with_a_warning(pus):
    response = pus.import_csv('PacketPar', [{
        'Domain': 'Imp', 'Name': 'Disc', 'Title': 'T', 'Role': 'DISC', 'Packet': 'Srv:Report',
        'Data Item': 'Ctrl:Count', 'Position': '1', 'Group Size': '1', 'Rep counter': '0', 'ValSet': 'Default'}])
    assert messages_of(response) == [('alert-warning', '1 imported, 0 rejected. Warnings: line 2: ' + R4)]
    assert created('PacketPar', 'Disc')


def test_rule4_csv_import_of_a_data_item_reports_its_disc_parameters(pus):
    labels = {'Domain': 'Ctrl', 'Name': 'PktKind', 'Title': 'T', 'Value': '3', 'Type': 'Types:UInt8',
              'Kind': 'PCK', 'ValSet': 'Default'}
    response = pus.import_csv('DataItem', [labels])
    assert messages_of(response) == [
        ('alert-warning', '1 imported, 0 rejected. Warnings: line 2: ' + R4 + ': Srv:Report_Kind')]
    assert refresh(pus.kind_item).p_link_id == pus.uint.id


# ------------------------------------------------------------------ the rules are settings of the project configuration

def test_a_project_configuration_without_the_validators_accepts_the_violations(pus):
    config = copy_config(pus.w.project.config)
    for cat in ('Packet', 'DerPacket', 'PacketPar'):
        config['cats'][cat]['validators'] = []
    pus.w.project.config = config
    pus.w.project.save(update_fields=['config'])
    assert pus.add('PacketPar', **par_payload(pus, 'DISC', pus.report_a, pus.kind_item)).status_code == 302
    assert pus.edit(pus.report, s_link='').status_code == 302


RULE_SPECS = {
    'PacketPar': [
        {'name': 'kind_excludes_link_cat', 'params': {
            'attr': 'p_kind', 'value': 'DISC', 'link': 'p_link', 'link_cat': 'DerPacket', 'message': R1}},
        {'name': 'kind_links_agree', 'params': {
            'attr': 'p_kind', 'value': 'DISC', 'link': 'p_link', 'link_cat': 'Packet', 'link_field': 's_link',
            'other_link': 's_link', 'other_field': 'p_link', 'message': R4}}],
    'DerPacket': [
        {'name': 'link_requires_target_link', 'params': {'link': 's_link', 'target_link': 's_link', 'message': R2}}],
    'Packet': [
        {'name': 'referrers_satisfy', 'params': {
            'referrer_cat': 'DerPacket', 'referrer_link': 's_link', 'validator': 'link_requires_target_link',
            'message': R3}},
        {'name': 'referrers_satisfy', 'params': {
            'referrer_cat': 'PacketPar', 'referrer_link': 'p_link', 'validator': 'kind_links_agree',
            'message': R4}}],
}


@pytest.mark.parametrize('cat', sorted(RULE_SPECS))
def test_the_template_configures_the_rules(cat):
    assert load_template()['cats'][cat]['validators'] == RULE_SPECS[cat]


def test_the_template_configures_the_reverse_rule_on_data_items():
    validators = load_template()['cats']['DataItem']['validators']
    assert [spec['name'] for spec in validators] == ['link_conditional_reference', 'referrers_satisfy']
    assert validators[1]['params'] == {'referrer_cat': 'PacketPar', 'referrer_link': 's_link',
                                       'validator': 'kind_links_agree', 'message': R4}


def spec_errors(cat, specs):
    return check_validator_specs(specs, 'cats.%s.validators' % cat, TEMPLATE, cat)


@pytest.mark.parametrize('cat', sorted(RULE_SPECS))
def test_configuration_validation_accepts_the_rule_specs(cat):
    assert spec_errors(cat, RULE_SPECS[cat]) == []
    config = new_project_config()
    config['cats'][cat]['validators'] = RULE_SPECS[cat]
    assert validate_config(config) == []


def changed_spec(cat, index, **params):
    spec = copy_config(RULE_SPECS[cat][index])
    spec['params'].update(params)
    return spec


@pytest.mark.parametrize('cat,index,params,path,message', [
    ('Packet', 0, {'validator': 'nope'}, 'validator',
     'must be one of kind_excludes_link_cat, kind_links_agree, link_requires_target_link'),
    ('Packet', 0, {'validator': 'referrers_satisfy'}, 'validator',
     'must be one of kind_excludes_link_cat, kind_links_agree, link_requires_target_link'),
    ('Packet', 0, {'validator': 'link_conditional_reference'}, 'validator',
     'must be one of kind_excludes_link_cat, kind_links_agree, link_requires_target_link'),
    ('Packet', 0, {'referrer_cat': 'Nope'}, 'referrer_cat', 'unknown category "Nope"'),
    ('Packet', 0, {'referrer_link': 'p_kind'}, 'referrer_link', 'must be one of p_link, s_link'),
    ('PacketPar', 0, {'attr': 'n9'}, 'attr', 'unknown attribute "n9" of category "PacketPar"'),
    ('PacketPar', 0, {'value': ''}, 'value', 'must be a non-empty string'),
    ('PacketPar', 0, {'link_cat': 'Nope'}, 'link_cat', 'unknown category "Nope"'),
    ('PacketPar', 1, {'other_field': 'title'}, 'other_field', 'must be one of p_link, s_link'),
    ('DerPacket', 0, {'target_link': 7}, 'target_link', 'must be a non-empty string'),
    ('DerPacket', 0, {'message': 'x' * 301}, 'message', 'must have at most 300 characters'),
])
def test_configuration_validation_rejects_malformed_rule_specs(cat, index, params, path, message):
    expected_path = 'cats.%s.validators[0].params.%s' % (cat, path)
    assert spec_errors(cat, [changed_spec(cat, index, **params)]) == [(expected_path, message)]
    config = new_project_config()
    config['cats'][cat]['validators'] = [changed_spec(cat, index, **params)]
    assert validate_config(config) == [{'path': expected_path, 'message': message}]


def test_configuration_validation_requires_every_parameter():
    spec = copy_config(RULE_SPECS['PacketPar'][1])
    del spec['params']['other_field']
    assert spec_errors('PacketPar', [spec]) == [('cats.PacketPar.validators[0].params.other_field', 'is required')]


def test_a_rule_whose_category_is_removed_is_removed_with_it():
    from editor.config_cleanup import remove_category
    config = remove_category(new_project_config(), 'DerPacket')
    assert config['cats']['Packet']['validators'] == RULE_SPECS['Packet'][1:]
    assert config['cats']['PacketPar']['validators'] == RULE_SPECS['PacketPar'][1:]
    assert validate_config(config) == []


def test_the_configuration_editor_offers_the_rules():
    meta = get_config_editor_meta()
    assert meta['validators']['referrers_satisfy'] == {
        'referrer_cat': 'cat', 'referrer_link': 'link', 'validator': 'validator', 'message': 'str'}
    assert meta['referrer_rules'] == ['kind_excludes_link_cat', 'kind_links_agree', 'link_requires_target_link']
    assert set(meta['validators']) == set(VALIDATORS)
