"""
Issue #4: the plain import (list_spec_items) and the project import (index) select and upload
the file in a pop-up (Bootstrap modal) on the page itself. The trigger links keep the href of
the GET upload page as a fallback without JavaScript; the views are unchanged.
"""
from html.parser import HTMLParser

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from editor.models import SpecItem
from tests.factories import make_user
from tests.test_import_export import (DI_LABELS, DI_LIST_URL, DI_URL, build_world, csv_bytes,
                                      di_row, messages_of)

pytestmark = pytest.mark.django_db

IMPORT_PROJECT_URL = '/editor/import_project'
RELEASE_LIST_URL = '/editor/DataItem/1/0/1/Sel_All/2/list_spec_items'     # release 1.0 (id 2)
VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source',
             'track', 'wbr'}


class Node:
    def __init__(self, tag, attrs):
        self.tag, self.attrs, self.children, self.texts = tag, dict(attrs), [], []

    def iter(self):
        yield self
        for child in self.children:
            yield from child.iter()

    def find_all(self, tag=None, **attrs):
        """Descendants (self included) with the given tag and attribute values; attribute
        names are written with '_' for '-' and a trailing '_' for a keyword (for_)."""
        wanted = {name.rstrip('_').replace('_', '-'): value for name, value in attrs.items()}
        return [node for node in self.iter()
                if (tag is None or node.tag == tag) and
                all(name in node.attrs and node.attrs[name] == value for name, value in wanted.items())]

    def one(self, tag=None, **attrs):
        found = self.find_all(tag, **attrs)
        assert len(found) == 1, 'expected one <%s %s>, found %d' % (tag, attrs, len(found))
        return found[0]

    def text(self):
        return ' '.join(' '.join(t for n in self.iter() for t in n.texts).split())


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('#root', [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        while len(self.stack) > 1:
            if self.stack.pop().tag == tag:
                break

    def handle_data(self, data):
        self.stack[-1].texts.append(data)


def page(response):
    assert response.status_code == 200
    builder = TreeBuilder()
    builder.feed(response.content.decode('utf-8'))
    builder.close()
    return builder.root


def assert_unique_ids(root, *ids):
    for element_id in ids:
        assert len(root.find_all(id=element_id)) == 1, element_id


def assert_upload_form(form, action, accept, help_text):
    """The modal's form posts one required file named upload_file (the field the views read)."""
    assert form.attrs['method'] == 'post'
    assert form.attrs['enctype'] == 'multipart/form-data'
    assert form.attrs['action'] == action
    token = form.one('input', name='csrfmiddlewaretoken')
    assert token.attrs['type'] == 'hidden' and token.attrs['value']
    file_input = form.one('input', type='file')
    assert file_input.attrs['name'] == 'upload_file'
    assert file_input.attrs['accept'] == accept
    assert 'required' in file_input.attrs
    assert form.one('label', for_=file_input.attrs['id']).text() == 'File'
    help_line = form.one(id=file_input.attrs['aria-describedby'])
    assert help_line.text() == help_text
    close = form.one('button', data_bs_dismiss='modal')
    assert (close.attrs['type'], close.text()) == ('button', 'Close')
    submit = form.one('button', type='submit')
    assert submit.text() == 'Upload'
    return file_input


@pytest.fixture
def world():
    return build_world()


# ---------------------------------------------------------------------------
# Plain import from the list of spec_items
# ---------------------------------------------------------------------------

def test_list_view_import_link_opens_modal(client, world):
    client.force_login(world.rw)
    root = page(client.get(DI_LIST_URL))
    trigger = root.one('a', data_bs_target='#importModal')
    assert trigger.attrs['data-bs-toggle'] == 'modal'
    assert trigger.attrs['class'] == 'nav-link bi-cloud-upload'
    assert trigger.attrs['href'] == DI_URL          # the GET upload page stays the fallback
    assert trigger.text() == 'Import'


def test_list_view_import_modal_holds_upload_form(client, world):
    client.force_login(world.rw)
    root = page(client.get(DI_LIST_URL))
    modal = root.one('div', id='importModal')
    assert modal.attrs['class'] == 'modal fade'
    assert modal.attrs['aria-labelledby'] == 'importModalLabel'
    assert modal.one(id='importModalLabel').text() == 'Upload CSV File'
    file_input = assert_upload_form(
        modal.one('form'), DI_URL, '.csv,text/csv',
        'The CSV file must have the same columns as the plain export of this category.')
    assert_unique_ids(root, 'importModal', 'importModalLabel', file_input.attrs['id'],
                      file_input.attrs['aria-describedby'])


def test_list_view_import_modal_form_action_follows_val_set_and_domain(client, world):
    client.force_login(world.rw)
    root = page(client.get('/editor/DataItem/1/0/2/Dom/0/list_spec_items'))
    assert root.one('div', id='importModal').one('form').attrs['action'] == \
        '/editor/DataItem/1/0/2/Dom/import_spec_items'


def test_release_view_keeps_the_import(client, world):
    # The release view offers the import as before (hiding it there belongs to issue #38),
    # with the same upload form as the current view
    client.force_login(world.rw)
    release_root = page(client.get(RELEASE_LIST_URL))
    current_root = page(client.get(DI_LIST_URL))
    assert len(release_root.find_all(data_bs_target='#importModal')) == 1
    release_form = release_root.one('div', id='importModal').one('form')
    current_form = current_root.one('div', id='importModal').one('form')
    assert release_form.attrs == current_form.attrs


def test_import_through_modal_form_imports_and_redirects_to_list(client, world):
    client.force_login(world.rw)
    form = page(client.get(DI_LIST_URL)).one('div', id='importModal').one('form')
    file_name = form.one('input', type='file').attrs['name']
    content = csv_bytes(DI_LABELS, [di_row(Name='ViaModal')])
    response = client.post(form.attrs['action'], {file_name: SimpleUploadedFile('items.csv', content)})
    assert response.status_code == 302
    assert response['Location'] == DI_LIST_URL
    assert messages_of(response) == [('alert-success', '1 imported, 0 rejected')]
    item = SpecItem.objects.get(project=world.project, cat='DataItem', domain='Dom', name='ViaModal')
    assert (item.status, item.owner, item.val_set) == ('NEW', world.rw, world.default)


# ---------------------------------------------------------------------------
# Project import from the index
# ---------------------------------------------------------------------------

def test_index_import_project_link_opens_modal_for_staff(client, world):
    client.force_login(make_user('admin', is_staff=True))
    root = page(client.get('/editor/'))
    trigger = root.one('a', data_bs_target='#importProjectModal')
    assert trigger.attrs['data-bs-toggle'] == 'modal'
    assert trigger.attrs['class'] == 'nav-link bi-cloud-upload'
    assert trigger.attrs['href'] == IMPORT_PROJECT_URL      # the GET upload page stays the fallback
    assert trigger.text() == 'import project'


def test_index_import_project_modal_holds_upload_form_for_staff(client, world):
    client.force_login(make_user('admin', is_staff=True))
    root = page(client.get('/editor/'))
    modal = root.one('div', id='importProjectModal')
    assert modal.attrs['class'] == 'modal fade'
    assert modal.attrs['aria-labelledby'] == 'importProjectModalLabel'
    assert modal.one(id='importProjectModalLabel').text() == 'Upload Zip File'
    file_input = assert_upload_form(
        modal.one('form'), IMPORT_PROJECT_URL, '.zip,application/zip',
        'The ZIP file must come from a project export.')
    assert_unique_ids(root, 'importProjectModal', 'importProjectModalLabel', file_input.attrs['id'],
                      file_input.attrs['aria-describedby'])


def test_index_has_no_import_project_for_non_staff(client, world):
    client.force_login(world.owner)
    response = client.get('/editor/')
    root = page(response)
    assert root.find_all(data_bs_target='#importProjectModal') == []
    assert root.find_all(id='importProjectModal') == []
    assert b'import_project' not in response.content
