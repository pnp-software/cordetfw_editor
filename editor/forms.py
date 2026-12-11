import re
import json
from django import forms
from django.forms import formsets
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Submit, Button
from .utilities import get_user_choices, get_p_kind_choices, get_s_kind_choices
from editor.convert import get_pattern_edit, pattern_db, convert_edit_to_db
from editor.models import Application, ValSet, Project, SpecItem
from editor.configs import configs, get_p_link_choices, get_s_link_choices
from editor import ext_cats
from editor.svg_check import check_svg_value
from editor.item_checks import pattern_identifier, identifier_error, validate_identifier, check_item_values, \
                               item_values, same_value, INT_MIN, INT_MAX

# the attributes of a spec_item; the form has a field for each attribute which a category can have
ITEM_FIELDS = {field.name for field in SpecItem._meta.concrete_fields}

class ProjectForm(forms.Form):
    name = forms.CharField()
    owner = forms.ChoiceField(choices=())
    cats = forms.CharField()
    description = forms.CharField(widget=forms.Textarea)
    predefined_cats = ''
    for item in configs['cats'].keys():
        predefined_cats = predefined_cats + item + ', '
    predefined_cats = predefined_cats[:-2] if len(predefined_cats)>2 else predefined_cats

    def __init__(self, project, *args, **kwargs):
        super(ProjectForm, self).__init__(*args, **kwargs)
        self.fields['owner'].choices = get_user_choices(project)
        self.fields['description'].widget.attrs.update(rows = 2)
        self.fields['cats'].label = 'Categories'
        self.fields['cats'].help_text = 'A subset of: ' + self.predefined_cats

    def clean_owner(self):
        owner_id = self.cleaned_data['owner']
        return User.objects.get(id=owner_id)

    def clean_cats(self):
        cats = self.cleaned_data['cats'].replace(' ','')
        cat_list = cats.split(',')
        err_msg = 'Must contain a comma-separated list of categories from: ' + self.predefined_cats
        if len(cat_list) == 0:
            raise forms.ValidationError(err_msg)
        for cat_item in cat_list:
            if not cat_item.strip() in configs['cats']:
                raise forms.ValidationError(err_msg)
        # If category C1 is included and category C1 has C2 as an 'expand link category' or
        # a 'traceability category', the category C2 must be included too
        for cat in cat_list:
            dependent_cats = (configs['cats'][cat]['expand']['s_link'], configs['cats'][cat]['expand']['p_link'])
            for dependent_cat in dependent_cats:
                if dependent_cat != 'None':
                    if not dependent_cat in cat_list:
                        err_msg = 'Category '+cat+' requires dependent category '+dependent_cat
                        raise forms.ValidationError(err_msg)
            for trac in configs['cats'][cat]['tracs']:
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
    # the identifier rule is checked in clean(), only for a value which is entered or changed
    domain = forms.CharField(max_length=255)
    name = forms.CharField(max_length=255)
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
    # a value outside the range of the database column is a form error
    n1 = forms.IntegerField(min_value=INT_MIN, max_value=INT_MAX)
    n2 = forms.IntegerField(min_value=INT_MIN, max_value=INT_MAX)
    n3 = forms.IntegerField(min_value=INT_MIN, max_value=INT_MAX)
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
        super(SpecItemForm, self).__init__(*args, **kwargs)
        self.project = project
        self.application = application
        self.mode = mode
        self.cat = cat
        self.config = config
        self.request = request
        self.item_id = item_id
        self.warnings = []      # texts about stored violations, shown after the save
        self._stored = None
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
        self.fields['p_kind'].choices = get_p_kind_choices(cat)
        self.fields['s_kind'].choices = get_s_kind_choices(cat)
        self.fields['p_link'].queryset = get_p_link_choices(cat, self.project, self.application, p_parent_id, s_parent_id)
        self.fields['s_link'].queryset = get_s_link_choices(cat, self.project, self.application, s_parent_id, p_parent_id)

        # Hide fields which are not required for a given category
        for field in self.fields:
            if (field not in config['attrs']) or (field in config['ext_attrs']):
                self.fields[field].widget = forms.HiddenInput()
                self.fields[field].required = False
                continue
            self.fields[field].label = config['attrs'][field]['label']
            if not config['attrs'][field]['req_in_form']:
                self.fields[field].required = False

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

        # In split mode, the ValSet can be edited but domain and name must remain unchanged.
        # the links (s_link, p_link) are those of the original: visible but not editable.
        if (self.mode == 'split'):
            self.fields['val_set'].queryset = ValSet.objects.filter(project_id=project.id).order_by('name')
            self.fields['domain'].disabled = True
            self.fields['name'].disabled = True
            self.fields['p_link'].disabled = True
            self.fields['s_link'].disabled = True

        # an item in another ValSet than Default is a split instance; its domain, name and
        # links are those of its original in the Default ValSet and cannot be edited
        if (self.mode == 'edit') and (self.initial['val_set'] != default_val_set.id):
            for field in ('domain', 'name', 'p_link', 's_link'):
                self.fields[field].disabled = True

        # In delete mode, all fields but the change_log are visible but not editable
        if (self.mode == 'del'):
            for field in self.fields:
                if (field in config['attrs']) and (field != 'change_log'):
                    self.fields[field].disabled = True
            val_set_id = self.initial['val_set']
            self.fields['val_set'].queryset = ValSet.objects.filter(id=val_set_id)

        # in edit, split and delete mode the stored link remains a valid choice, also if it is not
        # one of the choices (e.g. a target of another category, imported from a CSV file): the item can be
        # saved (with a warning), split and deleted; edit mode offers the valid targets besides it
        if self.mode in ('edit', 'split', 'del'):
            self.add_initial_links_to_choices()

    def add_initial_links_to_choices(self):
        """ The initial value of the link fields (p_link, s_link) is valid even if it is not among their choices """
        for link_field in ('p_link', 's_link'):
            link_id = self.initial.get(link_field)
            if link_id is not None:
                self.fields[link_field].queryset = (
                    self.fields[link_field].queryset | SpecItem.objects.filter(id=link_id, project_id=self.project.id)
                )

    def clean_s_data(self):
        cs_s_data = self.cleaned_data['s_data']
        if cs_s_data is None:
            cs_s_data = {}
        return cs_s_data
                    
    def stored_values(self):
        """ The values of the stored item in edit and split mode; None for a new item (add, copy). A disabled link
            is set by the editor, not by the user (a split instance gets the links of its original): it counts as
            stored """
        if (self.mode not in ('edit', 'split')) or (self.item_id is None):
            return None
        if self._stored is None:
            self._stored = item_values(SpecItem.objects.get(id=self.item_id), self.config['attrs'])
            for link in ('p_link', 's_link'):
                if (link in self._stored) and self.fields[link].disabled and (link in self.cleaned_data):
                    self._stored[link] = self.cleaned_data[link]
        return self._stored

    def check_values(self, values):
        """ Check values (see check_item_values); keep the warnings and return the errors """
        errors, warnings = check_item_values(self.cat, self.project, self.application, values, self.stored_values())
        self.warnings.extend(warnings)
        return errors

    def keep_fields_outside_category(self, cd):
        """ A field which the category does not have is hidden: its stored value, which the user cannot change, is
            not checked. It is left out of the cleaned data, so the item keeps it. """
        for field in [f for f in self.errors if (f in ITEM_FIELDS) and (f not in self.config['attrs']) and
                      not self.fields[f].has_changed(self[f].initial, self[f].data)]:
            del self.errors[field]
            cd.pop(field, None)

    def keep_unchanged_stored_values(self, cd):
        """
        Edit and split mode: a field which the user leaves as it is keeps its stored value, also if the check of the
        field refuses that value: a required field whose stored value is empty (with a warning), and a kind which is
        not one of the choices (its select shows the blank option, which the browser posts; the choice rule of
        check_item_values gives the warning)
        """
        stored = self.stored_values()
        if stored is None:
            return
        for field in [f for f in self.errors if f in stored]:
            codes = {error.code for error in self.errors[field].as_data()}
            value = stored[field]
            if (codes == {'required'}) and ((value is None) or same_value(value, '')):
                self.warnings.append('Required field %s is empty; please fill it in' %
                                     self.config['attrs'][field]['label'])
            elif not ((field in ('p_kind', 's_kind')) and (codes <= {'required', 'invalid_choice'}) and
                      (value not in dict(self.fields[field].choices)) and (self[field].data in ('', None, value))):
                continue
            del self.errors[field]
            cd[field] = value

    def clean(self):
        cd = self.cleaned_data
        ext_attrs = self.config['ext_attrs']
        self.keep_fields_outside_category(cd)
        if self.mode == 'del':
            # only the change log is written. A stored value which breaks a rule of its (disabled)
            # field, e.g. an empty required field or a kind which is not one of the choices, does not block it.
            for field in [f for f in self.errors if (f in self.config['attrs']) and self.fields[f].disabled]:
                del self.errors[field]
                cd[field] = self.initial.get(field)
        else:
            self.keep_unchanged_stored_values(cd)
            # the identifier rule, checked here so that its errors are shown together with those of the other
            # fields. FW Profile attributes are checked below.
            for field, text in self.check_values({attr: cd[attr] for attr in ('domain', 'name')
                                                  if (attr in cd) and (attr not in ext_attrs)}):
                self.add_error(field, text)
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
        # (not checked in delete mode; an error is raised below, after the conversion to the 'db'
        #  representation, unless the value is the stored one)
        eval_ref_errors = []
        for field in self.fields:  
            if (field in self.config['attrs']) and (not field in self.config['ext_attrs']) and (self.mode != 'del'):
                if self.config['attrs'][field]['kind'] == 'eval_ref':
                    internal_refs = re.findall(get_pattern_edit(self.project.id), cd[field])
                    for ref in internal_refs:
                        if not field in configs['cats'][ref[0]]['attrs']:
                            err_msg = 'The field \"'+field+'\" of kind eval_ref contains internal reference ' + \
                                      str(ref) + ' to a spec_item which does not support field \"' + field + '\"'
                            eval_ref_errors.append((field, err_msg))
                            break
                        if configs['cats'][ref[0]]['attrs'][field]['kind'] != 'eval_ref':
                            err_msg = 'The field \"'+field+'\" of kind eval_ref contains internal reference ' + \
                                      str(ref) + ' to a spec_item whose field \"' + field + '\" is not of kind eval_ref'
                            eval_ref_errors.append((field, err_msg))
                            break
 
        # Fields of kind 'ref_text' or 'eval_ref' are converted from 'edit' to 'db' representation
        # (but external attribute fields are left untouched because they are loaded from an
        #  external resource) 
        for field in self.fields:  
            if (field in self.config['attrs']) and (not field in self.config['ext_attrs']):
                if (self.config['attrs'][field]['kind'] == 'ref_text') or  (self.config['attrs'][field]['kind'] == 'eval_ref'):
                    cd[field] = convert_edit_to_db(self.project, cd[field])

        # an eval_ref value which is stored unchanged gives a warning, an entered one an error
        stored = self.stored_values()
        for field, err_msg in eval_ref_errors:
            if (stored is not None) and same_value(cd[field], stored[field]):
                self.warnings.append(err_msg + '; please correct the value')
            else:
                raise forms.ValidationError(err_msg)
        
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
        
        # the other rules (choices, link targets and the category-specific checks of
        # do_cat_specific_checks; the identifier rule for FW Profile attributes): an error for an entered or
        # changed value, a warning for a stored one, nothing in delete mode (item_checks.py)
        if self.mode != 'del':
            errors = self.check_values({attr: cd[attr] for attr in self.config['attrs'] if (attr in cd) and
                                        ((attr in ext_attrs) or (attr not in ('domain', 'name')))})
            for field, text in errors:
                if field is not None:
                    self.add_error(field, text)
            for field, text in errors:
                if field is None:
                    raise forms.ValidationError(text)
 
        return cd
 
