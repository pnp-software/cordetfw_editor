import re
import json
from django import forms
from django.forms import formsets
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Submit, Button
from .utilities import get_user_choices, get_p_kind_choices, get_s_kind_choices, get_hidden_fields
from editor.convert import get_pattern_edit, pattern_db, convert_edit_to_db
from editor.models import Application, ValSet, Project, SpecItem
from editor.cat_validators import ERROR, WARNING, ItemCheck, ItemValues
from editor.configs import get_p_link_choices, get_s_link_choices, do_cat_specific_checks
from editor.project_config import get_project_config, new_project_config
from editor import ext_cats
from editor.svg_check import check_svg_value

# Regex pattern for 'domain' and 'name' (alphanumeric characters, underscores, dashes, and dots only in internal positions)
pattern_identifier = re.compile(r'[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$')
identifier_error = 'Error: Only alphanumeric characters, underscores and dashes allowed; dots must be internal'

def validate_identifier(value):
    if not pattern_identifier.fullmatch(value):
        raise ValidationError(identifier_error)


class CatPicker(forms.TextInput):
    """
    Comma-separated category list shown as two lists (not added / added) with arrow buttons (static/cat_picker.js).
    The posted value stays the text, which is also the input without JavaScript.
    """
    def __init__(self, attrs=None):
        super(CatPicker, self).__init__(attrs)
        self.options = []
        self.options_json = '[]'

    def set_options(self, cat_ids, config, level=None):
        """
        Categories offered, in this order, labelled with their name in 'config'. With 'level', a category of another
        level is not offered; if already listed it is shown with a note (it can be removed, not added).
        """
        cats = config.get('cats', {}) if isinstance(config, dict) else {}
        options = []
        for cat_id in cat_ids:
            cat_def = cats.get(cat_id)
            name = cat_def.get('name') if isinstance(cat_def, dict) else None
            option = {'id': cat_id, 'name': name if isinstance(name, str) and name else cat_id}
            if level is not None and isinstance(cat_def, dict) and cat_def.get('level') != level:
                option['note'] = '%s level' % cat_def.get('level')
            options.append(option)
        self.options = options
        self.options_json = json.dumps(options)


class ProjectForm(forms.Form):
    name = forms.CharField()
    owner = forms.ChoiceField(choices=())
    cats = forms.CharField()
    description = forms.CharField(widget=forms.Textarea)

    def __init__(self, project, *args, config=None, **kwargs):
        """Allowed categories are those of 'config' (default: the project's configuration, the template if new)."""
        super(ProjectForm, self).__init__(*args, **kwargs)
        if config is None:
            config = get_project_config(project) if project is not None else new_project_config()
        self.project_config = config
        self.predefined_cats = ', '.join(config['cats'].keys())
        self.fields['owner'].choices = get_user_choices(project)
        self.fields['description'].widget.attrs.update(rows = 2)
        self.fields['cats'].label = 'Categories'
        self.fields['cats'].help_text = 'A subset of: ' + self.predefined_cats
        self.fields['cats'].widget = CatPicker()
        self.fields['cats'].widget.set_options(list(config['cats'].keys()), config)

    def clean_owner(self):
        owner_id = self.cleaned_data['owner']
        return User.objects.get(id=owner_id)

    def clean_cats(self):
        cats = self.cleaned_data['cats'].replace(' ','')
        cat_list = cats.split(',')
        defined_cats = self.project_config['cats']
        err_msg = 'Must contain a comma-separated list of categories from: ' + self.predefined_cats
        if len(cat_list) == 0:
            raise forms.ValidationError(err_msg)
        for cat_item in cat_list:
            if not cat_item.strip() in defined_cats:
                raise forms.ValidationError(err_msg)
        # If category C1 is included and category C1 has C2 as an 'expand link category' or
        # a 'traceability category', the category C2 must be included too
        for cat in cat_list:
            dependent_cats = (defined_cats[cat]['expand']['s_link'], defined_cats[cat]['expand']['p_link'])
            for dependent_cat in dependent_cats:
                if dependent_cat != 'None':
                    if not dependent_cat in cat_list:
                        err_msg = 'Category '+cat+' requires dependent category '+dependent_cat
                        raise forms.ValidationError(err_msg)
            for trac in defined_cats[cat]['tracs']:
                if not trac['trac_cat'] in cat_list:
                    err_msg = 'Category '+cat+' requires dependent category '+trac['trac_cat']
                    raise forms.ValidationError(err_msg)
        return cats

class ApplicationForm(forms.Form):
    name = forms.CharField()
    description = forms.CharField(widget=forms.Textarea)
    cats = forms.CharField(widget=forms.Textarea)

    def __init__(self, project, *args, **kwargs):
        super(ApplicationForm, self).__init__(*args, **kwargs)
        self.project = project
        self.fields['description'].widget.attrs.update(rows = 2)
        self.fields['cats'].widget.attrs.update(rows = 2)
        self.fields['cats'].label = 'Categories'
        self.fields['cats'].help_text = 'A subset of: ' + project.cats.replace(',', ', ')
        self.fields['cats'].widget = CatPicker()
        # Only categories of level 'application' are offered: items of a project-level category never belong to
        # an application (an application listing one keeps it, shown as 'project level', until it is removed)
        self.fields['cats'].widget.set_options([c.strip() for c in project.cats.split(',') if c.strip()],
                                               get_project_config(project), level='application')

    def clean_cats(self):
        cats = self.cleaned_data['cats'].replace(' ','')
        cat_list = cats.split(',')
        err_msg = 'Must contain a comma-separated list of categories from: ' + self.project.cats
        project_cats = [c.strip() for c in self.project.cats.split(',')]
        for cat_item in cat_list:
            # exact membership: no substrings, no empty entries
            if cat_item == '' or cat_item not in project_cats:
                raise forms.ValidationError(err_msg)
        return cats


class ValSetForm(forms.Form):
    name = forms.CharField()
    description = forms.CharField(widget=forms.Textarea(attrs={'size': '255'}))

    def __init__(self, *args, **kwargs):
        super(ValSetForm, self).__init__(*args, **kwargs)
        self.fields['description'].widget.attrs.update(rows = 2)


class ReleaseForm(forms.Form):
    description = forms.CharField(widget=forms.Textarea)
    
    def __init__(self, *args, **kwargs):
        super(ReleaseForm, self).__init__(*args, **kwargs)


class FindReplaceForm(forms.Form):
    field = forms.CharField(max_length=255)
    find = forms.CharField(max_length=255)
    replace = forms.CharField(max_length=255)

    def __init(self, *args, **kwargs):
        super(FindReplaceForm, self).__init__(*args, **kwargs)


class SpecItemForm(forms.Form):
    domain = forms.CharField(max_length=255, validators=[validate_identifier])
    name = forms.CharField(max_length=255, validators=[validate_identifier])
    title = forms.CharField(max_length=255)
    desc = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    value = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    rationale = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    implementation = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    remarks = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    change_log = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    s_data = forms.JSONField()
    p_kind = forms.ChoiceField(choices=())
    s_kind = forms.ChoiceField(choices=())
    val_set = forms.ModelChoiceField(queryset=None, empty_label=None)
    p_link = forms.ModelChoiceField(queryset=None, empty_label='')
    s_link = forms.ModelChoiceField(queryset=None, empty_label='')
    n1 = forms.IntegerField()
    n2 = forms.IntegerField()
    n3 = forms.IntegerField()
    t1 = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    t2 = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    t3 = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    t4 = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    t5 = forms.CharField(widget=forms.Textarea(attrs={'class': 'link-suggest'}))
    ext_item = forms.ChoiceField(choices=())
    # use of charfield for submit and cancel values
    submit = forms.CharField()
    cancel = forms.CharField(label='Cancel')

    def __init__(self, mode, request, cat, project, application, config, s_parent_id, p_parent_id, *args, item_id=None, **kwargs):
        """'config': the project configuration (see get_request_config), which must define 'cat' (self.config)."""
        super(SpecItemForm, self).__init__(*args, **kwargs)
        self.project = project
        self.application = application
        self.mode = mode
        self.cat = cat
        self.project_config = config
        self.config = config['cats'][cat]
        config = self.config
        self.request = request
        self.item_id = item_id
        self.rule_warnings = []     # set by clean(): rule violations the stored item already has (shown by the view)
        if mode == 'del':
            self.fields['submit'].label = 'Delete'
        else:
            self.fields['submit'].label = 'Submit'

        default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
        application_id = 0 if application==None else application.id
        cancel_location = '/editor/'+cat+'/'+str(project.id)+'/'+str(application_id)+\
                          '/'+str(default_val_set.id)+'/Sel_All/0/list_spec_items'
        # set cancel_location as help_text value (uggly but it works)
        self.fields['cancel'].help_text = cancel_location

        self.fields['desc'].widget.attrs.update(rows = 1)
        self.fields['value'].widget.attrs.update(rows = 1)
        self.fields['rationale'].widget.attrs.update(rows = 1)
        self.fields['implementation'].widget.attrs.update(rows = 1)
        self.fields['remarks'].widget.attrs.update(rows = 1)
        self.fields['change_log'].widget.attrs.update(rows = 1)
        self.fields['t1'].widget.attrs.update(rows = 1)
        self.fields['t2'].widget.attrs.update(rows = 1)
        self.fields['t3'].widget.attrs.update(rows = 1)
        self.fields['t4'].widget.attrs.update(rows = 1)
        self.fields['t5'].widget.attrs.update(rows = 1)
        self.fields['p_kind'].choices = get_p_kind_choices(self.project_config, cat)
        self.fields['s_kind'].choices = get_s_kind_choices(self.project_config, cat)
        self.fields['p_link'].queryset = get_p_link_choices(cat, self.project, self.application, p_parent_id,
                                                            s_parent_id, self.project_config)
        self.fields['s_link'].queryset = get_s_link_choices(cat, self.project, self.application, s_parent_id,
                                                            p_parent_id, self.project_config)
        # The stored links of an item remain valid when the item is edited or copied, also if the category of
        # the target is hidden or the rules no longer offer it
        if self.mode in ('edit', 'copy'):
            for link_field in ('p_link', 's_link'):
                link_id = self.initial.get(link_field)
                if link_id is not None:
                    self.fields[link_field].queryset = (
                        self.fields[link_field].queryset | SpecItem.objects.filter(id=link_id, project_id=project.id)
                    )

        # Hide fields which are not required for a given category
        for field in self.fields:
            if (field not in config['attrs']) or (field in config['ext_attrs']):
                self.fields[field].widget = forms.HiddenInput()
                self.fields[field].required = False
                continue
            self.fields[field].label = config['attrs'][field]['label']
            if not config['attrs'][field]['req_in_form']:
                self.fields[field].required = False

        # A choice the category does not show keeps its stored value (the views do not overwrite it), so a stored
        # value which is not one of the choices must not block the form
        for field in ('p_kind', 's_kind'):
            stored = self.initial.get(field)
            if field not in config['attrs'] and stored and stored not in [c[0] for c in self.fields[field].choices]:
                self.fields[field].choices = list(self.fields[field].choices) + [(stored, stored)]

        # form-choice-empty-silent-default (Task 7.6b): in edit, copy and split mode a REQUIRED choice field whose
        # stored value is empty (or not one of the choices) gets a blank option, which is then the selected one.
        # Without it the browser would show and submit the first choice, silently storing it. Items with a valid
        # stored value get no blank option. Add mode and optional fields are unchanged.
        if self.mode in ('edit', 'copy', 'split'):
            for field in ('p_kind', 's_kind'):
                f = self.fields[field]
                if f.required and not isinstance(f.widget, forms.HiddenInput) \
                        and self.initial.get(field) not in [c[0] for c in f.choices]:
                    f.choices = [('', '---------')] + list(f.choices)

        # For external spec_item in add mode: load choices of external item
        if (len(config['ext_attrs']) > 0) and (self.mode == 'add'):
            get_choices_func_name = 'ext_' + cat.lower() + '_get_choices'
            self.fields['ext_item'].widget = forms.Select()
            self.fields['ext_item'].required = True
            self.fields['ext_item'].label = cat
            self.fields['ext_item'].choices = getattr(ext_cats, get_choices_func_name)(request)

        # In add mode, the ValSet is not visible
        if (self.mode == 'add'):
            self.fields['val_set'].widget = forms.HiddenInput()
            # No valid choice: a posted value is a form error, not a crash (items go to the Default ValSet)
            self.fields['val_set'].queryset = ValSet.objects.none()

        # In copy and edit mode, the ValSet cannot be edited but is visible
        if (self.mode == 'copy') or (self.mode == 'edit'):
            self.fields['val_set'].disabled = True
            val_set_id = self.initial['val_set']
            self.fields['val_set'].queryset = ValSet.objects.filter(id=val_set_id)

        # In split mode, the ValSet can be edited but domain and name
        # must remain unchanged. The s_link and p_link fields must remain hidden.
        if (self.mode == 'split'):
            self.fields['val_set'].queryset = ValSet.objects.filter(project_id=project.id).order_by('name')
            self.fields['domain'].disabled = True
            self.fields['name'].disabled = True
            self.fields['p_link'].disabled = True
            self.fields['p_link'].widget = forms.HiddenInput()
            self.fields['s_link'].disabled = True
            self.fields['s_link'].widget = forms.HiddenInput()

        # In delete mode, all fields but the change_log are visible but not editable
        if (self.mode == 'del'):
            for field in self.fields:
                if (field in config['attrs']) and (field != 'change_log'):
                    self.fields[field].disabled = True
            val_set_id = self.initial['val_set']
            self.fields['val_set'].queryset = ValSet.objects.filter(id=val_set_id)
            for link_field in ('p_link', 's_link'):
                link_id = self.initial.get(link_field)
                if link_id is not None:
                    self.fields[link_field].queryset = (
                        self.fields[link_field].queryset | SpecItem.objects.filter(id=link_id)
                    )

    def clean_s_data(self):
        cs_s_data = self.cleaned_data['s_data']
        if cs_s_data == None:
            cs_s_data = '{}'
        return cs_s_data
                    
    def clean(self):
        cd = self.cleaned_data
        if self.errors:
            return cd

        default_val_set_id = ValSet.objects.filter(project_id=self.project.id).get(name='Default')

        # Task 6.6b (image-svg-unsanitised): in edit, copy and split mode the FW Profile attributes
        # (ext_attrs, incl. the SVG `value`) are taken from the source item; a posted value is ignored.
        if (len(self.config['ext_attrs']) > 0) and (self.mode in ('edit', 'copy', 'split')) \
                and (self.item_id is not None):
            source = SpecItem.objects.get(id=self.item_id)
            for ext_attr in self.config['ext_attrs']:
                cd[ext_attr] = getattr(source, ext_attr)
        
        # When in add mode: load data for external attributes
        if (len(self.config['ext_attrs']) > 0) and (self.mode == 'add'):
            get_choice_func_name = 'ext_' + self.cat.lower() + '_get_choice'
            ext_choice = getattr(ext_cats, get_choice_func_name)(self.request, cd['ext_item'])
            if ext_choice is None:
                raise ValidationError({'ext_item': 'Model not found or no longer accessible'})
            for ext_attr in self.config['ext_attrs']:
                if ext_attr in ext_choice:
                    cd[ext_attr] = ext_choice[ext_attr]
                else:
                    cd[ext_attr] = ''
 
        # Only add mode takes the value from outside (FW Profile choice): validate it there. In edit/copy/split
        # it comes from the source item and in del nothing is written, so an item whose stored diagram is
        # invalid (shown as placeholder) can still be edited, copied, split and deleted (Task 6.6d).
        if self.mode == 'add':
            for field in self.config['attrs']:
                if (self.config['attrs'][field]['kind'] == 'image') and (field in cd):
                    check_svg_value(cd[field])

        # Fields F of kind 'eval_ref' may only contain internal references to spec_items with the following
        # characteristics: (a) they contain field F and (b) field F is of type 'eval_ref'
        for field in self.fields:  
            if (field in self.config['attrs']) and (not field in self.config['ext_attrs']):
                if self.config['attrs'][field]['kind'] == 'eval_ref':
                    internal_refs = re.findall(get_pattern_edit(self.project.id), cd[field])
                    for ref in internal_refs:
                        ref_attrs = self.project_config['cats'].get(ref[0], {}).get('attrs', {})
                        if not field in ref_attrs:
                            err_msg = 'The field \"'+field+'\" of kind eval_ref contains internal reference ' + \
                                      str(ref) + ' to a spec_item which does not support field \"' + field + '\"'
                            raise forms.ValidationError(err_msg)
                        if ref_attrs[field]['kind'] != 'eval_ref':
                            err_msg = 'The field \"'+field+'\" of kind eval_ref contains internal reference ' + \
                                      str(ref) + ' to a spec_item whose field \"' + field + '\" is not of kind eval_ref'
                            raise forms.ValidationError(err_msg)
 
        # Fields of kind 'ref_text' or 'eval_ref' are converted from 'edit' to 'db' representation
        # (but external attribute fields are left untouched because they are loaded from an
        #  external resource) 
        for field in self.fields:  
            if (field in self.config['attrs']) and (not field in self.config['ext_attrs']):
                if (self.config['attrs'][field]['kind'] == 'ref_text') or  (self.config['attrs'][field]['kind'] == 'eval_ref'):
                    cd[field] = convert_edit_to_db(self.project, cd[field])
        
        # Verify that, in add and copy modes, the domain:name pair is unique within non-deleted, 
        # non-obsolete spec_items in the project and ValSet
        if (self.mode == 'add') or (self.mode == 'copy'):
            if SpecItem.objects.exclude(status='DEL').exclude(status='OBS').filter(project_id=self.project.id, \
                         domain=cd['domain'], name=cd['name'], val_set_id=default_val_set_id).exists():
                self.add_error(
                    'name', "Error: Name '%s' already exists in domain '%s'" % (cd['name'], cd['domain'])
                )

        # Verify that, in edit mode, if the domain:name has been modified, it is unique within non-deleted, 
        # non-obsolete spec_items in the project and in the default ValSet
        # (the item being edited is excluded, since some DB backends use case-insensitive collation, which 
        #  would otherwise make a pure case change of domain/name match the item's own current DB row)
        if (self.mode == 'edit') and (('name' in self.changed_data) or ('domain' in self.changed_data)):
            if SpecItem.objects.exclude(status='DEL').exclude(status='OBS').exclude(id=self.item_id).filter(project_id=self.project.id, \
                         domain=cd['domain'], name=cd['name'], val_set_id=default_val_set_id).exists():
                    self.add_error(
                        'name', "Error: Name '%s' already exists in domain '%s'" % (cd['name'], cd['domain'])
                    )
        
        # Verify that, in split mode, the ValSet is not duplicated within the set of non-deleted, non-obsolete 
        # spec_items of a project with the same domain:name 
        if (self.mode == 'split'):
            if SpecItem.objects.exclude(status='DEL').exclude(status='OBS').filter(project_id=self.project.id, \
                     domain=cd['domain'], name=cd['name'], val_set_id=cd['val_set']).exists():
                raise forms.ValidationError('Split Error: ValSet is already in use for this domain:name')
        
        # Perform category-specific checks (the validators of the category). Errors reject the item; warnings are
        # rule violations which the stored item already has: the item is saved and the view shows them (GitHub #21)
        findings = do_cat_specific_checks(self.item_check())
        check_errors = [finding.message for finding in findings if finding.severity == ERROR]
        if check_errors:
            raise forms.ValidationError(check_errors)
        self.rule_warnings = [finding.message for finding in findings if finding.severity == WARNING]
 
        return cd

    def item_check(self):
        """
        The save which the view makes with the cleaned data, for the category validators. The values are those the
        view stores: the attributes of the form; the fields the category does not show keep the values of the
        source item (edit, copy, split) or are empty (add). Only an edit changes a stored item.
        """
        source = SpecItem.objects.get(id=self.item_id) if self.item_id is not None else SpecItem()
        hidden = get_hidden_fields(self.project_config, self.cat)
        changes = {field: value for field, value in self.cleaned_data.items() if field not in hidden}
        return ItemCheck(self.project_config, self.project, self.cat, self.mode, ItemValues(source, changes),
                         source if self.mode == 'edit' else None)
 
