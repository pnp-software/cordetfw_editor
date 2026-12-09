"""
GitHub #100: a split instance keeps the links (p_link, s_link) of its original.

A split instance S2 of an item S1 in the Default ValSet has the category, domain and name of S1 and
another ValSet; this identity, not p_link, relates S2 to S1. Split used to store S1 in the p_link of S2,
which overwrote a real attribute in the categories which have one (e.g. the Type of a Data Item).
Now the links of S2 are those of S1: shown but not editable in the split and edit forms, and a change of
the links of S1 is propagated to S2 like a change of its domain:name. Legacy instances whose p_link
points to S1 keep working; saving one writes the links of S1.
"""
import csv
import io
from datetime import datetime, timezone
from html.parser import HTMLParser

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile

from editor.configs import configs
from editor.models import SpecItem
from tests.factories import (default_val_set, make_application, make_project, make_release, make_spec_item,
                             make_user, make_val_set)
from tests.test_import_export import DI_LABELS, csv_bytes, di_row

pytestmark = pytest.mark.django_db

LEGACY_TYPE_MSG = ('The Type of this instance pointed to its original item; '
                   'it has been replaced by the Type of the original')


class PostedFields(HTMLParser):
    """The values a browser submits with the spec_item form of a page: only the rendered, enabled
    inputs, textareas and selects (a select without a selected option submits its first option)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self.fields = [], None
        self.select = self.textarea = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'form':
            self.fields = {}
            self.forms.append(self.fields)
        if (self.fields is None) or ('name' in a and 'disabled' in a):
            if tag == 'select':
                self.select = {'name': None}      # options of a disabled select are skipped
            return
        if tag == 'input' and a.get('type') in ('text', 'hidden', 'number'):
            self.fields[a['name']] = a.get('value') or ''
        elif tag == 'textarea':
            self.textarea = a['name']
            self.fields[self.textarea] = ''
        elif tag == 'select':
            self.select = {'name': a['name'], 'first': None, 'selected': None}
        elif tag == 'option' and self.select and self.select['name']:
            if self.select['first'] is None:
                self.select['first'] = a['value']
            if 'selected' in a:
                self.select['selected'] = a['value']

    def handle_endtag(self, tag):
        if tag == 'form':
            self.fields = None
        elif tag == 'textarea':
            self.textarea = None
        elif tag == 'select' and self.select:
            if self.select['name']:
                chosen = self.select['selected']
                self.fields[self.select['name']] = self.select['first'] if chosen is None else chosen
            self.select = None

    def handle_data(self, data):
        if self.textarea:
            self.fields[self.textarea] += data


def posted_fields(response):
    assert response.status_code == 200
    parser = PostedFields()
    parser.feed(response.content.decode())
    [fields] = [f for f in parser.forms if 'title' in f or 'change_log' in f]
    return fields


def select_html(response, name):
    html = response.content.decode()
    start = html.index('<select id="id_%s"' % name)
    return html[start:html.index('</select>', start)]


def msgs(response):
    return [(m.level_tag, m.message) for m in get_messages(response.wsgi_request)]


def fresh(item):
    return SpecItem.objects.get(id=item.id)


def url(view, item, app=0):
    return '/editor/%s/%d/%d/%d/Sel_All/0/%s' % (item.cat, item.project_id, app, item.id, view)


def lurl(cat, project, val_set, app=0):
    return '/editor/%s/%d/%d/%d/Sel_All/0/list_spec_items' % (cat, project.id, app, val_set.id)


@pytest.fixture
def owner(client):
    user = make_user('owner', is_staff=True)
    client.force_login(user)
    return user


@pytest.fixture
def project(owner):
    return make_project(owner, 'Proj', cats=','.join(configs['cats']))


@pytest.fixture
def dvs(project):
    return default_val_set(project)


@pytest.fixture
def vs1(project):
    return make_val_set(project, 'VS1')


@pytest.fixture
def int32(project):
    return make_spec_item(project, cat='DataItemType', domain='Types', name='Int32')


@pytest.fixture
def uint8(project):
    return make_spec_item(project, cat='DataItemType', domain='Types', name='Uint8')


@pytest.fixture
def orig(project, int32):
    return make_spec_item(project, cat='DataItem', domain='Ctrl', name='MaxSpeed', p_link=int32, p_kind='PAR',
                          value='10', status='CNF')


def split(client, item, val_set, app=0, **changes):
    """Split item into val_set as the browser does: GET the form, POST its values with another ValSet."""
    data = posted_fields(client.get(url('split_spec_item', item, app)))
    data.update(val_set=str(val_set.id), **changes)
    resp = client.post(url('split_spec_item', item, app), data)
    assert resp.status_code == 302, resp.context['form'].errors
    return SpecItem.objects.get(project_id=item.project_id, cat=item.cat, val_set=val_set,
                                domain=item.domain, name=item.name)


def edit(client, item, app=0, **changes):
    """Edit item as the browser does: GET the form, POST its values with the changes."""
    data = posted_fields(client.get(url('edit_spec_item', item, app)))
    data.update(changes)
    return client.post(url('edit_spec_item', item, app), data)


# ---- split ----------------------------------------------------------------------------------

def test_split_form_shows_the_type_of_the_original(client, owner, orig, int32, uint8, vs1):
    resp = client.get(url('split_spec_item', orig))
    form = resp.context['form']
    assert type(form.fields['p_link'].widget).__name__ == 'Select'
    assert form.fields['p_link'].disabled
    select = select_html(resp, 'p_link')
    assert 'disabled' in select[:select.index('>')]
    assert '<option value="%d" selected>' % int32.id in select
    assert select.count('selected') == 1


def test_split_stores_the_type_of_the_original(client, owner, orig, int32, vs1):
    inst = split(client, orig, vs1, value='20')
    assert inst.p_link == int32                     # was: the original DataItem
    assert (inst.domain, inst.name, inst.value, inst.p_kind, inst.status) == ('Ctrl', 'MaxSpeed', '20', 'PAR', 'NEW')
    assert fresh(orig).p_link == int32


def test_split_keeps_a_type_which_is_no_longer_a_choice(client, owner, project, int32, vs1):
    # a deleted type stays the Type of the items which have it
    old_type = make_spec_item(project, cat='DataItemType', domain='Types', name='Int16', status='DEL')
    item = make_spec_item(project, cat='DataItem', domain='Ctrl', name='MinSpeed', p_link=old_type, p_kind='PAR',
                          value='1', status='CNF')
    assert split(client, item, vs1).p_link == old_type


def test_posted_links_are_ignored_by_split(client, owner, orig, int32, uint8, vs1):
    inst = split(client, orig, vs1, p_link=str(uint8.id), domain='Other', name='Other')
    assert inst.p_link == int32


def link_targets(project, app):
    """For every category whose split overwrote p_link: (application level, p_link target, s_link target)."""
    def item(cat, name, **kw):
        return make_spec_item(project, cat=cat, domain='Tgt', name=name, **kw)
    enum_type = item('EnumType', 'Mode')
    service = item('Service', 'Hk')
    packet = item('Packet', 'HkRep', p_link=service)
    return {
        'DataItem': (False, item('DataItemType', 'Uint16'), None),
        'Packet': (False, service, enum_type),
        'DerPacket': (False, item('EnumValue', 'On', s_link=enum_type), packet),
        'PacketPar': (False, packet, item('DataItem', 'Speed')),
        'InCommand': (True, packet, None),
        'OutComponent': (True, packet, None),
        'VerLink': (False, item('VerItem', 'Test1', application=app), item('Requirement', 'Req1', application=app)),
        'AdaptPoint': (True, item('Requirement', 'Req2', application=app), None),
        'RiskScenario': (True, item('OpContext', 'Ctx', application=app), item('DisrEvt', 'Evt', application=app)),
    }


@pytest.mark.parametrize('cat', ['DataItem', 'Packet', 'DerPacket', 'PacketPar', 'InCommand', 'OutComponent',
                                 'VerLink', 'AdaptPoint', 'RiskScenario'])
def test_split_keeps_the_links_of_the_original(client, owner, project, vs1, cat):
    app = make_application(project, 'App', cats=project.cats)
    is_app_item, p_target, s_target = link_targets(project, app)[cat]
    cfg = configs['cats'][cat]
    fields = {attr: 'x' for attr in ('desc', 'value', 'rationale', 'remarks', 'implementation',
                                     't1', 't2', 't3', 't4', 't5') if attr in cfg['attrs']}
    fields.update({kind: list(cfg[kind + '_choices'])[0] for kind in ('p_kind', 's_kind') if kind in cfg['attrs']})
    original = make_spec_item(project, cat=cat, domain='Dom', name='Orig', p_link=p_target, s_link=s_target,
                              application=app if is_app_item else None, status='CNF', **fields)
    inst = split(client, original, vs1, app=app.id if is_app_item else 0)
    assert (inst.p_link, inst.s_link) == (p_target, s_target)


# ---- the split instance: edit, rename and delete ----------------------------------------------

def test_split_instance_can_be_edited_and_keeps_its_type(client, owner, orig, int32, vs1):
    inst = split(client, orig, vs1, value='20')
    resp = client.get(url('edit_spec_item', inst))
    form = resp.context['form']
    assert form.fields['domain'].disabled and form.fields['name'].disabled
    assert form.fields['p_link'].disabled
    assert '<option value="%d" selected>' % int32.id in select_html(resp, 'p_link')
    assert msgs(resp) == []
    resp = edit(client, inst, value='30', change_log='faster')
    assert resp.status_code == 302, resp.context['form'].errors
    inst = fresh(inst)
    assert (inst.domain, inst.name, inst.value, inst.p_link, inst.val_set) == ('Ctrl', 'MaxSpeed', '30', int32, vs1)
    # the instance relation is kept: a rename of the original reaches the instance
    assert edit(client, orig, name='MinSpeed').status_code == 302
    assert fresh(inst).name == 'MinSpeed'


def test_domain_name_and_links_of_an_instance_cannot_be_changed(client, owner, orig, int32, uint8, vs1):
    inst = split(client, orig, vs1)
    resp = edit(client, inst, domain='Hacked', name='Hacked', p_link=str(uint8.id), value='30')
    assert resp.status_code == 302, resp.context['form'].errors
    inst = fresh(inst)
    assert (inst.domain, inst.name, inst.p_link, inst.value) == ('Ctrl', 'MaxSpeed', int32, '30')


def test_type_change_of_the_original_reaches_the_instance(client, owner, orig, int32, uint8, vs1):
    inst = split(client, orig, vs1, value='20')
    resp = edit(client, orig, p_link=str(uint8.id))
    assert resp.status_code == 302, resp.context['form'].errors
    stored = fresh(inst)
    assert (stored.p_link, stored.value, stored.status) == (uint8, '20', 'NEW')
    assert stored.updated_at == inst.updated_at      # as the propagated domain:name: updated_at is kept


def test_s_link_change_of_the_original_reaches_the_instance(client, owner, project, vs1):
    colour = make_spec_item(project, cat='EnumType', domain='Enums', name='Colour')
    shade = make_spec_item(project, cat='EnumType', domain='Enums', name='Shade')
    red = make_spec_item(project, cat='EnumValue', domain='Enums', name='Red', s_link=colour, value='1')
    inst = split(client, red, vs1, value='2')
    assert inst.s_link == colour
    resp = edit(client, red, s_link=str(shade.id))
    assert resp.status_code == 302, resp.context['form'].errors
    assert (fresh(inst).s_link, fresh(inst).value) == (shade, '2')


def test_rename_of_the_original_reaches_the_instance(client, owner, orig, int32, vs1):
    inst = split(client, orig, vs1)
    updated_at = inst.updated_at
    resp = edit(client, orig, domain='Drive', name='TopSpeed')
    assert resp.status_code == 302, resp.context['form'].errors
    inst = fresh(inst)
    assert (inst.domain, inst.name, inst.p_link, inst.updated_at) == ('Drive', 'TopSpeed', int32, updated_at)


def test_delete_of_the_original_reaches_the_instance(client, owner, orig, vs1):
    inst = split(client, orig, vs1)
    resp = client.post(url('del_spec_item', orig), {'change_log': 'gone'})
    assert resp.status_code == 302
    assert (fresh(orig).status, fresh(inst).status) == ('DEL', 'DEL')


def test_delete_of_a_new_original_removes_the_instance(client, owner, project, int32, vs1):
    new = make_spec_item(project, cat='DataItem', domain='Ctrl', name='Gain', p_link=int32, p_kind='PAR', value='1')
    inst = split(client, new, vs1)
    assert client.post(url('del_spec_item', new)).status_code == 302
    assert not SpecItem.objects.filter(id__in=[new.id, inst.id]).exists()


def test_rename_and_delete_of_a_type_leave_the_data_items_of_other_val_sets(client, owner, project, orig, int32,
                                                                          vs1):
    # the instance points to the type through p_link (its Type), but it is no instance of the type
    inst = make_spec_item(project, cat='DataItem', domain='Ctrl', name='MaxSpeed', val_set=vs1, p_link=int32,
                          p_kind='PAR', value='20')
    resp = edit(client, int32, name='Int64')
    assert resp.status_code == 302, resp.context['form'].errors
    assert fresh(int32).name == 'Int64'
    assert (fresh(inst).domain, fresh(inst).name) == ('Ctrl', 'MaxSpeed')
    client.post(url('del_spec_item', int32))       # refused: the original Data Item references the type
    assert fresh(int32).status == 'NEW'
    stored = fresh(inst)
    assert (stored.domain, stored.name, stored.p_link, stored.status) == ('Ctrl', 'MaxSpeed', int32, 'NEW')


# ---- legacy instances: p_link points to the original ------------------------------------------

@pytest.fixture
def legacy(project, orig, vs1):
    return make_spec_item(project, cat='DataItem', domain='Ctrl', name='MaxSpeed', val_set=vs1, p_link=orig,
                          p_kind='PAR', value='20', status='CNF')


def test_legacy_instance_edit_shows_the_type_of_the_original(client, owner, orig, int32, legacy):
    resp = client.get(url('edit_spec_item', legacy))
    assert msgs(resp) == [('alert-warning', LEGACY_TYPE_MSG)]
    assert LEGACY_TYPE_MSG.encode() in resp.content
    assert '<option value="%d" selected>' % int32.id in select_html(resp, 'p_link')
    assert fresh(legacy).p_link == orig              # only shown: nothing is saved by GET
    resp = edit(client, legacy, value='')            # an invalid form is shown again with the warning
    assert resp.status_code == 200 and 'value' in resp.context['form'].errors
    assert msgs(resp) == [('alert-warning', LEGACY_TYPE_MSG)]
    assert fresh(legacy).p_link == orig


def test_saving_a_legacy_instance_writes_the_type_of_the_original(client, owner, orig, int32, legacy):
    resp = edit(client, legacy, value='30')
    assert resp.status_code == 302, resp.context['form'].errors
    assert msgs(resp) == []
    stored = fresh(legacy)
    assert (stored.p_link, stored.value, stored.status) == (int32, '30', 'MOD')
    assert stored.previous.p_link == orig            # the OBS copy keeps the history


def test_legacy_instance_follows_rename_and_delete_of_the_original(client, owner, orig, int32, legacy):
    assert edit(client, orig, name='TopSpeed').status_code == 302
    assert (fresh(legacy).name, fresh(legacy).p_link) == ('TopSpeed', orig)     # not migrated
    assert client.post(url('del_spec_item', orig), {'change_log': 'gone'}).status_code == 302
    assert fresh(legacy).status == 'DEL'


def test_legacy_instance_can_be_deleted(client, owner, orig, legacy):
    assert client.post(url('del_spec_item', legacy), {'change_log': 'drop'}).status_code == 302
    assert (fresh(legacy).status, fresh(orig).status) == ('DEL', 'CNF')


def test_instance_with_another_type_gets_the_type_of_the_original(client, owner, project, orig, int32, uint8, vs1):
    # e.g. a Type chosen for an instance to repair it before GitHub #100
    inst = make_spec_item(project, cat='DataItem', domain='Ctrl', name='MaxSpeed', val_set=vs1, p_link=uint8,
                          p_kind='PAR', value='20')
    resp = client.get(url('edit_spec_item', inst))
    assert msgs(resp) == [('alert-warning', 'The Type of this instance differed from that of its original item; '
                                            'it has been replaced by the Type of the original')]
    assert edit(client, inst).status_code == 302
    assert fresh(inst).p_link == int32


def test_instance_without_original_keeps_its_links(client, owner, project, uint8, vs1):
    orphan = make_spec_item(project, cat='DataItem', domain='Old', name='Speed', val_set=vs1, p_link=uint8,
                            p_kind='PAR', value='1')
    resp = client.get(url('edit_spec_item', orphan))
    assert msgs(resp) == []
    assert resp.context['form'].fields['name'].disabled
    resp = edit(client, orphan, value='2')
    assert resp.status_code == 302, resp.context['form'].errors
    stored = fresh(orphan)
    assert (stored.domain, stored.name, stored.p_link, stored.value) == ('Old', 'Speed', uint8, '2')


def test_legacy_instance_without_link_attribute_can_be_edited(client, owner, project, int32, vs1):
    # a Data Item Type has no p_link attribute: the hidden p_link of a legacy instance made saving fail
    legacy_type = make_spec_item(project, cat='DataItemType', domain='Types', name='Int32', val_set=vs1,
                                 p_link=int32, value='int32_t', n1=32)
    resp = client.get(url('edit_spec_item', legacy_type))
    assert msgs(resp) == []
    resp = edit(client, legacy_type, title='Flight Int32')
    assert resp.status_code == 302, resp.context['form'].errors
    stored = fresh(legacy_type)
    assert (stored.title, stored.p_link) == ('Flight Int32', None)


# ---- instances created by CSV import into another ValSet --------------------------------------

def import_instance(client, project, vs1):
    """Import Ctrl:MaxSpeed into VS1 by CSV: p_link of the instance is its Type, never the original"""
    row = di_row(Domain='Ctrl', Name='MaxSpeed', Value='20', Type='Types:Int32', Kind='PAR', ValSet='VS1')
    resp = client.post('/editor/DataItem/%d/0/%d/Sel_All/import_spec_items' % (project.id, vs1.id),
                       {'upload_file': SimpleUploadedFile('items.csv', csv_bytes(DI_LABELS, [row]))})
    assert msgs(resp) == [('alert-success', '1 imported, 0 rejected')]
    return SpecItem.objects.get(project=project, cat='DataItem', val_set=vs1)


def test_imported_instance_follows_rename_of_the_original(client, owner, project, orig, int32, vs1):
    inst = import_instance(client, project, vs1)
    assert inst.p_link == int32
    assert edit(client, orig, name='TopSpeed').status_code == 302
    assert fresh(inst).name == 'TopSpeed'


def test_imported_instance_follows_delete_of_the_original(client, owner, project, orig, vs1):
    inst = import_instance(client, project, vs1)
    assert client.post(url('del_spec_item', orig), {'change_log': 'gone'}).status_code == 302
    assert fresh(inst).status == 'DEL'


# ---- traceability links ----------------------------------------------------------------------

def test_trac_link_list_has_no_split_icon(client, owner, project, dvs):
    # a traceability link has no ValSet-dependent values
    app = make_application(project, 'App', cats=project.cats)
    parent = make_spec_item(project, cat='ParReq', domain='Req', name='P1', application=app)
    derived = make_spec_item(project, cat='DerReq', domain='Req', name='D1', application=app)
    trac = make_spec_item(project, cat='TracLink', domain='Trac', name='T1', p_link=derived, s_link=parent)
    trac_split = '/editor/TracLink/%d/%d/%d/Sel_All/0/split_spec_item' % (project.id, app.id, trac.id)
    html = client.get(lurl('TracLink', project, dvs)).content.decode()
    assert 'title="Edit Traceability Link"' in html and 'title="Copy Traceability Link"' in html
    assert 'split_spec_item' not in html
    # the children of an expanded Parent Requirement are its traceability links
    html = client.get(lurl('ParReq', project, dvs, app.id),
                      {'expand_id': parent.id, 'expand_link': 's_link'}).content.decode()
    assert 'title="Edit Requirement Child"' in html and 'title="Copy Requirement Child"' in html
    assert 'title="Split Parent Requirement"' in html
    assert 'title="Split Requirement Child"' not in html and trac_split not in html


# ---- trace columns and LaTeX export count only the trace links of the item's ValSet --------------

@pytest.fixture
def ver(project, vs1):
    """Requirement Req:R1 verified by VerItem Ver:Test1 through VerLink VL:L1, which is split into VS1"""
    app = make_application(project, 'App', cats=project.cats)
    ver_item = make_spec_item(project, cat='VerItem', domain='Ver', name='Test1', application=app, status='CNF')
    req = make_spec_item(project, cat='Requirement', domain='Req', name='R1', application=app, value='v',
                         p_kind='CNS', status='CNF')
    link = make_spec_item(project, cat='VerLink', domain='VL', name='L1', p_link=ver_item, s_link=req, status='CNF')
    return dict(app=app, ver_item=ver_item, req=req, link=link)


def trac_page(client, cat, project, dvs, app):
    return client.get(lurl(cat, project, dvs, app.id), {'disp': 'disp_trac'}).content.decode()


def latex_rows(client, cat, project, dvs, app):
    resp = client.get('/editor/%s/%d/%d/%d/Sel_All/0/export_spec_items' % (cat, project.id, app.id, dvs.id),
                      {'export': 'latex_format'})
    return list(csv.DictReader(io.StringIO(resp.content.decode()), delimiter=configs['general']['csv_sep']))


def test_split_ver_link_is_listed_once(client, owner, project, dvs, vs1, ver):
    split(client, ver['link'], vs1)
    assert trac_page(client, 'Requirement', project, dvs, ver['app']).count('>Ver:Test1</a>') == 1
    assert trac_page(client, 'VerItem', project, dvs, ver['app']).count('>Req:R1</a>') == 1
    [row] = latex_rows(client, 'Requirement', project, dvs, ver['app'])
    assert row['VerLink'] == 'Ver:Test1 (Title of Test1)'
    [row] = latex_rows(client, 'VerItem', project, dvs, ver['app'])
    assert row['VerLink'] == 'Req:R1 (Title of R1)'


def test_legacy_split_ver_link_is_not_listed(client, owner, project, dvs, vs1, ver):
    # its p_link is the original VerLink, which used to be listed as a verification item of the requirement
    make_spec_item(project, cat='VerLink', domain='VL', name='L1', val_set=vs1, p_link=ver['link'],
                   s_link=ver['req'], status='CNF')
    page = trac_page(client, 'Requirement', project, dvs, ver['app'])
    assert page.count('>Ver:Test1</a>') == 1 and '>VL:L1</a>' not in page
    [row] = latex_rows(client, 'Requirement', project, dvs, ver['app'])
    assert row['VerLink'] == 'Ver:Test1 (Title of Test1)'


def test_split_ver_link_is_listed_once_in_a_release_view(client, owner, project, dvs, vs1, ver):
    make_spec_item(project, cat='VerLink', domain='VL', name='L1', val_set=vs1, p_link=ver['ver_item'],
                   s_link=ver['req'], status='CNF')
    rel = make_release(owner, project_version=1, previous=project.release,
                       updated_at=datetime(2024, 2, 1, tzinfo=timezone.utc))
    project.release = rel
    project.save()
    page = client.get('/editor/Requirement/%d/%d/%d/Sel_All/%d/list_spec_items' % (
        project.id, ver['app'].id, dvs.id, rel.id), {'disp': 'disp_trac'}).content.decode()
    assert page.count('>Ver:Test1</a>') == 1


def test_split_risk_scenario_is_listed_once(client, owner, project, dvs, vs1):
    app = make_application(project, 'App', cats=project.cats)
    context = make_spec_item(project, cat='OpContext', domain='Ctx', name='Launch', application=app)
    event = make_spec_item(project, cat='DisrEvt', domain='Evt', name='Shock', application=app)
    scenario = make_spec_item(project, cat='RiskScenario', domain='Risk', name='R1', application=app,
                              p_link=context, s_link=event, p_kind='1', s_kind='1')
    split(client, scenario, vs1, app=app.id)
    assert trac_page(client, 'OpContext', project, dvs, app).count('>Evt:Shock</a>') == 1
    assert trac_page(client, 'DisrEvt', project, dvs, app).count('>Ctx:Launch</a>') == 1
