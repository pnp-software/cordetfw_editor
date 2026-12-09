"""
Issue #81: the child rows of an expanded list item line up with the header row.

An expanded item lists its children (the "expand items") in rows of class table-secondary. A child
row must span as many columns as the header row (the display list plus the buttons column), so that
the edit/copy/delete buttons of the children sit in the buttons column. Display lists which start
with the Domain and Name columns (and have at least 4 columns) show the child's domain and name in
these columns; the other display lists (OpContext disp_short/disp_trac, DisrEvt disp_trac) show
domain:name and the short description in one cell spanning the display list.
"""
from html.parser import HTMLParser

import pytest

from editor.configs import configs
from tests.factories import default_val_set, make_application, make_project, make_spec_item, make_user

pytestmark = pytest.mark.django_db

CATS = 'OpContext,DisrEvt,RiskScenario,EnumType,EnumValue'


def colspan(value):
    """Columns spanned by a cell, as browsers count them: a missing, invalid or zero colspan is 1."""
    try:
        span = int(value)
    except (TypeError, ValueError):
        return 1
    return span if span > 0 else 1


class TableRows(HTMLParser):
    """Collect the table rows of a page as {'cls': <class>, 'cells': [{'tag', 'span', 'text', 'links'}]}."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self._cell = None
        self._link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'tr':
            self.rows.append({'cls': attrs.get('class') or '', 'cells': []})
        elif tag in ('th', 'td'):
            self._cell = {'tag': tag, 'span': colspan(attrs.get('colspan')), 'text': '', 'links': []}
            self.rows[-1]['cells'].append(self._cell)
        elif tag == 'a' and self._cell is not None:
            self._link = {'href': attrs.get('href'), 'title': attrs.get('title'), 'text': ''}
            self._cell['links'].append(self._link)

    def handle_endtag(self, tag):
        if tag in ('th', 'td'):
            self._cell = None
        elif tag == 'a':
            self._link = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell['text'] += data
        if self._link is not None:
            self._link['text'] += data


def table_rows(response):
    parser = TableRows()
    parser.feed(response.content.decode('utf-8'))
    for row in parser.rows:
        for cell in row['cells']:
            cell['text'] = ' '.join(cell['text'].split())
            for link in cell['links']:
                link['text'] = ' '.join(link['text'].split())
    return parser.rows


def columns(row):
    return sum(cell['span'] for cell in row['cells'])


def header_columns(rows):
    header = rows[0]
    assert all(cell['tag'] == 'th' for cell in header['cells'])
    return len(header['cells'])


def child_rows(rows):
    return [row for row in rows if row['cls'] == 'table-secondary']


@pytest.fixture
def ds(client):
    owner = make_user('owner', is_staff=True)
    client.force_login(owner)
    project = make_project(owner, 'Proj', cats=CATS)
    dvs = default_val_set(project)
    app = make_application(project, 'App', cats='OpContext,DisrEvt,RiskScenario')
    op = make_spec_item(project, cat='OpContext', domain='Ops', name='Launch', title='Launch phase',
                        desc='From lift-off', p_kind='Short', application=app)
    evt = make_spec_item(project, cat='DisrEvt', domain='Evt', name='Fire', title='Fire on board',
                         desc='Any fire', p_kind='Rare', application=app)
    r1 = make_spec_item(project, cat='RiskScenario', domain='Risk', name='R1', title='Explosion',
                        desc='Loss of vehicle', p_link=op, s_link=evt, application=app)
    r2 = make_spec_item(project, cat='RiskScenario', domain='Risk', name='R2', title='Smoke',
                        desc='Crew injury', p_link=op, s_link=evt, application=app)
    etype = make_spec_item(project, cat='EnumType', domain='Enums', name='Colour', title='Colour type',
                           desc='Colours')
    red = make_spec_item(project, cat='EnumValue', domain='Enums', name='Red', title='Red', desc='Warm',
                         s_link=etype)
    return dict(project=project, dvs=dvs, app=app, OpContext=op, DisrEvt=evt, EnumType=etype,
                children={'OpContext': [r1, r2], 'DisrEvt': [r1, r2], 'EnumType': [red]})


def list_app_id(ds, cat):
    """The application of the list: OpContext and DisrEvt are application-level categories."""
    return 0 if cat == 'EnumType' else ds['app'].id


def get_expanded(client, ds, cat, disp, expand_link):
    url = '/editor/%s/%d/%d/%d/Sel_All/0/list_spec_items' % (cat, ds['project'].id, list_app_id(ds, cat),
                                                             ds['dvs'].id)
    resp = client.get(url, {'expand_id': ds[cat].id, 'expand_link': expand_link, 'disp': disp})
    assert resp.status_code == 200
    assert resp.context['disp'] == disp
    return resp


def child_url(ds, cat, child):
    """The child's link points to the child's list in the application of the parent's list."""
    return '/editor/%s/%d/%d/%d/%s/0/list_spec_items#%s:%s' % (child.cat, ds['project'].id, list_app_id(ds, cat),
                                                               ds['dvs'].id, child.domain, child.domain,
                                                               child.name)


# Display lists which do not start with the Domain and Name columns
ONE_CELL = [
    ('OpContext', 'disp_short', 'p_link'),      # Title, Description, Duration
    ('OpContext', 'disp_trac', 'p_link'),       # Title, Duration, Danger Situations
    ('DisrEvt', 'disp_trac', 's_link'),         # Title, Freq, Danger Situations
]
# Display lists which start with the Domain and Name columns and have at least 4 columns
IN_COLUMNS = [
    ('OpContext', 'disp_def', 'p_link'),        # 5 columns
    ('DisrEvt', 'disp_def', 's_link'),          # 5 columns
    ('DisrEvt', 'disp_short', 's_link'),        # 4 columns: the short description spans one column
    ('EnumType', 'disp_short', 's_link'),       # project-level category
]


@pytest.mark.parametrize('cat,disp,expand_link', ONE_CELL + IN_COLUMNS)
def test_expand_rows_span_the_header_columns(client, ds, cat, disp, expand_link):
    rows = table_rows(get_expanded(client, ds, cat, disp, expand_link))
    n_columns = header_columns(rows)
    assert n_columns == len(configs['cats'][cat][disp]) + 1      # display list + buttons column
    children = child_rows(rows)
    assert len(children) == len(ds['children'][cat])
    for row in children:
        assert columns(row) == n_columns
        buttons = row['cells'][-1]                               # under the buttons header column
        assert buttons['span'] == 1
        assert any(link['title'].startswith('Edit ') and link['title'].endswith(' Child')
                   for link in buttons['links'])
        assert any(link['title'].startswith('Delete ') and link['title'].endswith(' Child')
                   for link in buttons['links'])


@pytest.mark.parametrize('cat,disp,expand_link', ONE_CELL)
def test_expand_rows_without_domain_and_name_columns_use_one_cell(client, ds, cat, disp, expand_link):
    rows = table_rows(get_expanded(client, ds, cat, disp, expand_link))
    children = child_rows(rows)
    for row, child in zip(children, ds['children'][cat]):
        assert len(row['cells']) == 2
        desc_cell = row['cells'][0]
        assert desc_cell['span'] == len(configs['cats'][cat][disp])
        assert len(desc_cell['links']) == 1
        link = desc_cell['links'][0]
        assert link['href'] == child_url(ds, cat, child)
        assert link['text'] == '%s:%s' % (child.domain, child.name)
        assert desc_cell['text'] == '%s:%s %s: %s' % (child.domain, child.name, child.title, child.desc)


@pytest.mark.parametrize('cat,disp,expand_link', IN_COLUMNS)
def test_expand_rows_with_domain_and_name_columns_keep_them(client, ds, cat, disp, expand_link):
    rows = table_rows(get_expanded(client, ds, cat, disp, expand_link))
    children = child_rows(rows)
    for row, child in zip(children, ds['children'][cat]):
        assert [cell['span'] for cell in row['cells']] == [1, 1, len(configs['cats'][cat][disp]) - 3, 1, 1]
        domain_cell, name_cell, desc_cell, empty_cell = row['cells'][:4]
        assert domain_cell['text'] == child.domain
        assert [(link['href'], link['text']) for link in name_cell['links']] == [(child_url(ds, cat, child), child.name)]
        assert desc_cell['text'] == '%s: %s' % (child.title, child.desc)
        assert empty_cell['text'] == ''
