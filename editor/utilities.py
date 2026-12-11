import os
import shutil
import tempfile
from django.http import FileResponse
import re
import cexprtk
import logging
from tablib import Dataset
from django.contrib import messages
from django.utils.html import escape
from django.core.exceptions import ObjectDoesNotExist
from django.contrib.auth import get_user
from django.contrib.auth.models import User
from django.forms.models import model_to_dict
from django.db.models import ForeignKey, ProtectedError, Q
from django.utils.timezone import get_current_timezone
from datetime import datetime
from editor.models import SpecItem, ProjectUser, Application, Release, Project, ValSet
from editor.configs import configs
from editor.convert import convert_db_to_edit, frmt_string, convert_edit_to_db, \
                           resolve_exp_ref, convert_db_to_latex, eval_di_value, \
                           neutralise_foreign_irefs

logger = logging.getLogger(__name__)


def snake_to_camel(s):
    """ Convert string from snake_case to CamelCase """
    return ''.join(x.capitalize() or '_' for x in s.split('_'))


def get_csv_line(csv_items):
    """ Convert a list of items into a string formatted to be output to a csv file. """
    if len(csv_items) == 0:
       return '\n'

    s = ""
    for i in range(len(csv_items)-1):
       if csv_items[i] == None:
          s = s + '|'
       else:
          s = s + frmt_string(csv_items[i]) + '|'
    s = s + frmt_string(csv_items[len(csv_items)-1]) + '\n'
    return s

          
def spec_item_to_edit(spec_item):
    """ 
    The argument is a specification item and the output is a dictionary representing the specification
    item in a format suitable for display in a form.
    """
    dic = model_to_dict(spec_item)
    for key, value in configs['cats'][spec_item.cat]['attrs'].items():
        if value['kind'] == 'ref_text' or value['kind'] == 'eval_ref':
            dic[key] = convert_db_to_edit(dic[key], spec_item.project_id)
    return dic
    
    
def spec_item_to_latex(spec_item):
    """ 
    The argument is a specification item and the output is a dictionary as follows: 
    - Key: label of the fields to be exported to latex format
    - Value: value of field in latex representation
    The field label is the label as given in the configs dictionary without spaces.  
    """
    cat_attrs = configs['cats'][spec_item.cat]['attrs']
    dic = {}
    for key, value in configs['cats'][spec_item.cat]['attrs'].items():
        label = cat_attrs[key]['label'].replace(' ','')
        if value['kind'] == 'ref_text':
            dic[label] = convert_db_to_latex(getattr(spec_item, key), spec_item.project_id)
        elif value['kind'] == 'table':
            dic[label] = convert_db_to_latex(str(getattr(spec_item, key)), spec_item.project_id)
        elif value['kind'] == 'spec_item_ref':
            dic[label] = frmt_string(str(getattr(spec_item, key))).split(' ')[0]
        elif value['kind'] == 'plain_text':
            dic[label] = frmt_string(str(getattr(spec_item, key)))
        elif value['kind'] == 'eval_ref':
            dic[label] = convert_db_to_latex(getattr(spec_item, key), spec_item.project_id)
            dic['NVal'] = eval_di_value(spec_item.value, spec_item.project_id)
        elif value['kind'] == 'image':
            dic[label] = 'TBD image data'
        else:
            dic[label] = frmt_string(str(getattr(spec_item, key)))
    
    dic['UpdatedAt'] = spec_item.updated_at.strftime('%d-%m-%Y %H:%M')    
    dic['CreatedAt'] = spec_item.created_at.strftime('%d-%m-%Y %H:%M')    
    dic['Owner'] = frmt_string(str(spec_item.owner))
    dic['Status'] = spec_item.status
    dic['Project'] = frmt_string(str(spec_item.project))
    dic['Application'] = frmt_string(str(spec_item.application))
    return dic
    

def spec_item_to_export(spec_item):
    """ 
    The argument is a specification item and the output is a dictionary as follows: 
    - Key: label of the fields to be exported
    - Value: value of field in export representation
    The field label is the label as given in the configs dictionary.  
    """
    cat_attrs = configs['cats'][spec_item.cat]['attrs']
    dic = {}
    for key, value in cat_attrs.items():
        if value['kind'] == 'ref_text':
            dic[cat_attrs[key]['label']] = convert_db_to_edit(getattr(spec_item, key), spec_item.project_id)
        elif value['kind'] == 'spec_item_ref':
            dic[cat_attrs[key]['label']] = str(getattr(spec_item, key)).split(' ')[0]
        else:
            dic[cat_attrs[key]['label']] = str(getattr(spec_item, key))
    return dic
        
            
def export_to_spec_item(request, project, imp_dict, spec_item, warnings=None):
    """ 
    Argument imp_dict is a dictionary created by reading a line in a 
    plain import file.
    The function converts the dictionary entries to db format and uses them 
    to initialize the argument spec_item.
    Only attributes listed in the 'attrs' field of the configuration dictionary
    of the spec_item category are converted.
    Only attributes which are imported are initialized.
    The function will raise an exception if one of the fields expected
    in the dictionary is not found. 
    If the list argument warnings is given, a text is appended for every link which is
    stored empty because its target is unknown or ambiguous, and a text if references to items of
    another project were removed (neutralise_foreign_irefs).
    """
    removed = []
    cat_attrs = configs['cats'][spec_item.cat]['attrs']
    for key, value in configs['cats'][spec_item.cat]['attrs'].items():
        if key == 'val_set':
            spec_item.val_set = ValSet.objects.get(project_id=project.id, name=imp_dict[cat_attrs[key]['label']])
        elif key == 'owner' or key == 'status':    # These are overridden by import function: no need to copy them into spec_item
            continue
        elif value['kind'] == 'ref_text':
            setattr(spec_item, key, convert_edit_to_db(project, imp_dict[cat_attrs[key]['label']], removed))
        elif value['kind'] == 'eval_ref':
            # exported as stored (literal #iref:<id>); only references into other projects are refused
            setattr(spec_item, key, neutralise_foreign_irefs(project, imp_dict[cat_attrs[key]['label']], removed))
        elif value['kind'] == 'spec_item_ref':
            label = cat_attrs[key]['label']
            target, problem = resolve_exp_ref(project, imp_dict[label])
            setattr(spec_item, key, target)
            if problem and warnings is not None:
                shown = imp_dict[label] if len(imp_dict[label]) <= 80 else imp_dict[label][:80]+'...'
                warnings.append('link '+label+' "'+shown+'" '+(
                    'is ambiguous (several items have this domain:name)' if problem == 'ambiguous'
                    else 'matches no item')+', imported without link')
        else:
            setattr(spec_item, key, imp_dict[cat_attrs[key]['label']])
    if removed and warnings is not None:
        warnings.append(str(len(removed))+' reference(s) to items of another project removed')


def get_user_choices(project):
    """ 
        Return a list of pairs (id, user) representing the users in the system 
        (excluding, if it exists, the owner of the project)
    """
    user_choices = []
    if project != None:
        users = User.objects.all().exclude(id=project.owner.id).order_by('username').\
                                           values_list('id', 'username', 'first_name', 'last_name')
        owner = project.owner
        if (owner.first_name != '') or (owner.last_name != ''):
            user_choices.append((owner.id, owner.username+' ('+owner.first_name+' '+owner.last_name+')'))
        else:
            user_choices.append((owner.id, owner.username))
    else:
        users = User.objects.all().order_by('username').values_list('id','username', 'first_name', 'last_name')
    for user in users:
       if ((user[2] != '') or (user[3] != '')):
          user_choices.append((user[0], user[1]+' ('+user[2]+' '+user[3]+')'))
       else:
          user_choices.append((user[0], user[1]))      
    return user_choices


def get_previous_list(item):
    """ 
    Item is a model instance with a 'previous' field. This function returns the list of previous items for 'item'.
    """
    items =[]
    items.append(item)
    while True:
       if not item.previous:
          break
       else:
          item = item.previous
          items.append(item)
    return items
        
        
def get_p_kind_choices(cat):
    """ Return the range of choices for the 'p_kind' attribute of a specification of a given category """
    return list(configs['cats'][cat]['p_kind_choices'].items())


def get_s_kind_choices(cat):
    """ Return the range of choices for the 's_kind' attribute of a specification of a given category """
    return list(configs['cats'][cat]['s_kind_choices'].items())
  
    
def get_expand_items(cat, project_id, val_set_id, expand_id, expand_link):
    """ 
    Get the list of expand_items for the spec_item whose ID is expand_id.
    The expand_link is either 's_link' or 'p_link'    
    If the expand_link is 's_link', the expand_items are the spec_items whose
    s_link points to expand_id (i.e. they are the children of expand_id 
    according to s_link).
    If the expand_link is 'p_link', the expand_items the spec_items whose
    p_link points to expand_id (i.e. they are the children of expand_id 
    according to p_link).
    The information in configs[cat]['expand'] determines whether or not
    a given spec_item has s_link or p_link children. 
    """
    if configs['cats'][cat]['expand'][expand_link] == 'None':
        return None
    expand_items = None
    if expand_link == 's_link':
        expand_items = SpecItem.objects.filter(project_id=project_id, \
                            cat=configs['cats'][cat]['expand'][expand_link], \
                            s_link_id=expand_id, \
                            val_set_id=val_set_id).\
                            exclude(status='DEL').exclude(status='OBS').order_by('domain','name')
    if expand_link == 'p_link':
        expand_items = SpecItem.objects.filter(project_id=project_id, \
                            cat=configs['cats'][cat]['expand'][expand_link], \
                            p_link_id=expand_id, \
                            val_set_id=val_set_id).\
                            exclude(status='DEL').exclude(status='OBS').order_by('domain','name')
    return expand_items
   

def get_redirect_url(cat, project_id, application_id, default_val_set_id, \
                     sel_val, sel_rel_id, s_parent_id, p_parent_id, target_spec_item):
    """
    Compute the url to which the user is re-directed after having added/copied/edited/deleted
    a spec_item. If s_parent_id or p_parent_id are different from 'None', then the 
    add/copy/edit/del operation is being done on a spec_item in an expansion list and
    hence the re-direct is to the list_spec_items view with an expand_id. 
    """
    if (s_parent_id != None):
        s_parent = SpecItem.objects.get(id=s_parent_id, project_id=project_id)
        target = '#'+s_parent.domain+':'+s_parent.name
        return '/editor/'+s_parent.cat+'/'+str(project_id)+'/'+str(application_id)+'/'+str(default_val_set_id)+\
                           '/'+sel_val+'/'+str(sel_rel_id)+'/list_spec_items?expand_id='+str(s_parent_id)+'&expand_link=s_link'+target        
    if (p_parent_id != None):
        p_parent = SpecItem.objects.get(id=p_parent_id, project_id=project_id)
        target = '#'+p_parent.domain+':'+p_parent.name 
        return '/editor/'+p_parent.cat+'/'+str(project_id)+'/'+str(application_id)+'/'+str(default_val_set_id)+\
                           '/'+sel_val+'/'+str(sel_rel_id)+'/list_spec_items?expand_id='+str(p_parent_id)+'&expand_link=p_link'+target         
    
    target = '#'+target_spec_item.domain+':'+target_spec_item.name if target_spec_item!=None else ''
    return '/editor/'+cat+'/'+str(project_id)+'/'+str(application_id)+'/'+str(default_val_set_id)+\
                           '/'+sel_val+'/'+str(sel_rel_id)+'/list_spec_items'+target
      
         
def get_domains(cat, application_id, project_id):
    """ 
    Return the list of domains for the specification items in the argument category. If application_id is zero,
    then the model are filtered by project; otherwise they are filtered by application.
    """           
    domains = ['Sel_All']
    if application_id == 0:
         for domain in SpecItem.objects.filter(project_id=project_id).filter(cat=cat).exclude(domain='').exclude(status='DEL'). \
                                exclude(status='OBS').order_by('domain').values_list('domain').distinct():
          domains.append(domain[0])
    else:
         for domain in SpecItem.objects.filter(project_id=project_id, application_id=application_id).filter(cat=cat).exclude(domain='').exclude(status='DEL'). \
                                exclude(status='OBS').order_by('domain').values_list('domain').distinct():
          domains.append(domain[0])
    return domains    
                   
 
def do_application_release(request, application, description, is_proj_release = False):
    """ 
    Do an application release by updating the status of the application requirements, models and test cases.
    """
    # A new, unsaved application (id None) has no items. Filtering on application_id=None would
    # match the project-level items of every project (add-app-releases-null-app-items).
    if application.id is not None:
       spec_items = SpecItem.objects.filter(application_id=application.id)
       for spec_item in spec_items:
          if (spec_item.status == 'NEW') or (spec_item.status == 'MOD'):
             spec_item.status = 'CNF'
             spec_item.save()

    if application.release_id == None:    # Application has just been created
       new_application_version = 0
       previous = None
    elif not is_proj_release:         # Application release is not done as part of a project release
       new_application_version =  application.release.application_version+1
       previous = application.release
    else:
       new_application_version =  0
       previous = application.release
    
    new_release = Release(desc = description,
                     release_author = get_user(request),
                     updated_at = datetime.now(tz=get_current_timezone()),
                     application_version = new_application_version,
                     project_version = application.project.release.project_version,
                     previous = previous)
    new_release.save()
    application.release = new_release
    application.save()
          

def do_project_release(request, project, description):
    """ 
    Do a project release by updating the status of the project data items, data types and applications.
    """
    spec_items = SpecItem.objects.filter(project_id=project.id). filter(application_id=None)
    for spec_item in spec_items:
       if (spec_item.status == 'NEW') or (spec_item.status == 'MOD'):
          spec_item.status = 'CNF'
          spec_item.save()

    new_release = Release(desc = description,
                     release_author = get_user(request),
                     updated_at = datetime.now(tz=get_current_timezone()),
                     application_version = 0,
                     project_version = project.release.project_version+1,
                     previous = project.release)
    new_release.save()
    project.release = new_release
    project.save()
    
    applications = Application.objects.filter(project_id=project.id)
    for application in applications:
       do_application_release(request, application, description, is_proj_release = True)
    
    
def make_temp_dir(dir_path, name, request=None):
    """ Create a new, private (mode 0700) and unique directory in the directory 'dir_path'. 
        Its name is 'name<TimeStamp>_<random>'. Return the dir name or an empty string if the 
        creation failed (an error message is then issued if a request is given).
    """
    prefix = name+datetime.now(tz=get_current_timezone()).strftime('%Y_%m_%d_%H_%M_%S')+'_'
    try:
        return tempfile.mkdtemp(prefix=prefix, dir=dir_path)
    except OSError as e:
        if request is not None:
            messages.error(request, 'Failure to create export directory at '+str(dir_path)+': '+str(e))
        return ''


class CleanupFileResponse(FileResponse):
    """ FileResponse which removes a directory tree when the response is closed """
    def __init__(self, *args, cleanup_dir=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleanup_dir = cleanup_dir

    def close(self):
        super().close()
        if self._cleanup_dir:
            shutil.rmtree(self._cleanup_dir, ignore_errors=True)

   
def get_default_val_set_id(request, project):
    """ 
        Return the default ValSet id for the argument project. If the ValSet cannot
        be retrieved, a value of zero is returned.
    """
    try:
        id = ValSet.objects.filter(project_id=project.id).get(name='Default').id    
        return id 
    except Exception as e:
        messages.error(request, 'Failure to retrieve the ValSet for project '+str(project)+\
                       '. This probably meanns that the data for the projects are corrupted. '+\
                       'Error message was: '+str(e))
        return 0
    

def del_release(release):
    """
        Delete a release and all its previous releases, the newest first. The chain is followed iteratively,
        without a depth limit; a release that appears twice ends the chain.
    """
    seen = set()
    while release is not None and release.id not in seen:
        seen.add(release.id)
        previous_release = release.previous
        release.delete()
        release = previous_release


def list_trac_items_for_latex(spec_item, trac_cat, trac_link):
    """
    Generate the latex representation of the traceability information for spec_item.
    If S is a spec_item, then this function assumes that the traceability link is stored
    in category 'trac_cat' and that attribute 'trac_link' holds the link from trac_cat
    to spec_item. trac_link is either 's_link' or 'p_link'.
    To illustrate, suppose that 'trac_link' is equal to 's_link'; in this case, 
    the function proceeds in two steps:
    - It extracts all the spec_items L1, L2, ... Ln which belong to category spec_cat  
      and which point to S through their s_link
    - It returns a string holding a list of the spec_items which are pointed at by
      L1, L2, ... Ln through p_link
    Recall: a traceability link sets up a many-to-many relationship between two categories
    of spec_items. 
    Only L1, L2, ... Ln in the ValSet of spec_item are considered (a split instance of a
    traceability link has the links of its original, which must not be listed twice).
    """
    if trac_link == 's_link':
        trac_links = SpecItem.objects.filter(project_id=spec_item.project_id, cat=trac_cat,
                     s_link_id=spec_item.id, val_set_id=spec_item.val_set_id).\
                     exclude(status='DEL').exclude(status='OBS')
    else:
        trac_links = SpecItem.objects.filter(project_id=spec_item.project_id, cat=trac_cat,
                     p_link_id=spec_item.id, val_set_id=spec_item.val_set_id).\
                     exclude(status='DEL').exclude(status='OBS')
    
    s = ''
    for link in trac_links:
        if trac_link == 's_link' and link.p_link != None:
            s = s + link.p_link.domain+':' + link.p_link.name + ' ('+ link.p_link.title +')'
            s = s + '\n'
            continue
        if trac_link == 'p_link' and link.s_link != None:
            s = s + link.s_link.domain+':' + link.s_link.name + ' ('+ link.s_link.title +')'
            s = s + '\n'
            continue
    return frmt_string(s[:-1])    # The last '\n' is removed
    
def make_obs_spec_item_copy(request, spec_item):
    """ 
    The argument spec_item must be made obsolete: the previous pointer of spec_item is reset;
    a copy of the spec_item is created; its status is set to OBS and its update time is set 
    to the current time; the spec_item copy is saved to the database; 
    the status of the argument spec_item is set to MOD; its previous
    pointer is set to point to the newly created OBS copy; the original spec_item instance
    is returned to the caller 
    """
    edited_spec_item_id = spec_item.id
    previous = spec_item.previous
    spec_item.previous = None
    spec_item.save()            # Reset the previous pointer of the spec_item 
    
    spec_item.status = 'OBS'
    spec_item.previous = previous
    spec_item.updated_at = datetime.now(tz=get_current_timezone())
    spec_item.owner = get_user(request)
    spec_item.id = None
    spec_item.save()            # Create new instance holding the OBS version of the spec_item
    
    edited_spec_item = SpecItem.objects.get(id=edited_spec_item_id) # Retrieve original spec_item instance
    edited_spec_item.previous = spec_item   # Now spec_item points to newly-created OBS copy 
    edited_spec_item.status = 'MOD'
    return edited_spec_item     # Return the modified instance of spec_item


def create_and_init_spec_item(request, cat, init_dict):
    """ Create a spec_item of category 'cat' and initialize it with the values in init_dict """
    new_spec_item = SpecItem()
    for attr in configs['cats'][cat]['attrs']:
        if attr in init_dict:
            setattr(new_spec_item, attr, init_dict[attr])
    return new_spec_item


def remove_spec_item(request, spec_item):
    """ Delete the spec_item from the database together with its category-specific items """
    try:
        spec_item.delete()
    except Exception as e:
        messages.error(request, 'Failure to delete ' + str(spec_item) + \
                                ', possibly because other spec_items reference it: ' + str(e))
        return
     
     
def remove_spec_item_aliases(request, spec_item):
    """ Remove the split instances of spec_item (see get_spec_item_aliases) """
    for alias in get_spec_item_aliases(spec_item):
        remove_spec_item(request, alias)


def mark_spec_item_aliases_as_del(request, spec_item):
    """ Set the status of the split instances of spec_item (see get_spec_item_aliases) to DEL """
    for alias in get_spec_item_aliases(spec_item):
        alias.status = 'DEL'
        alias.updated_at = datetime.now(tz=get_current_timezone())
        alias.owner = get_user(request)
        alias.save()


def delete_spec_items(request, spec_items, change_log):
    """
    Delete spec_items of the Default ValSet (status CNF, MOD or NEW) as del_spec_item deletes one of them: a NEW
    item is removed together with its split instances; a CNF or MOD item and its split instances get the status
    DEL, and the item gets change_log unless it is empty. A NEW item which other items refer to is removed after
    those of them which are removed too. Return the items which cannot be removed because other items still refer
    to them (empty if all were deleted); the caller rolls the deletion back if there are any.
    """
    to_remove = []
    for spec_item in spec_items:
        if spec_item.status == 'NEW':
            to_remove += get_spec_item_aliases(spec_item) + [spec_item]
        else:
            mark_spec_item_aliases_as_del(request, spec_item)
            spec_item.status = 'DEL'
            spec_item.updated_at = datetime.now(tz=get_current_timezone())
            spec_item.owner = get_user(request)
            if change_log != '':
                spec_item.change_log = change_log
            spec_item.save()
    while to_remove:
        referenced = []
        for spec_item in to_remove:
            try:
                spec_item.delete()
            except ProtectedError:
                referenced.append(spec_item)
        if len(referenced) == len(to_remove):
            return referenced
        to_remove = referenced
    return []


def get_spec_item_aliases(spec_item):
    """
    Return the split instances of spec_item, which is in the Default ValSet: the active (not DEL or OBS)
    spec_items of its project and category which have its domain:name and belong to another ValSet.
    An instance is identified by its category and domain:name, not through p_link, which
    holds a link of the category (e.g. the Type of a Data Item) as in the original.
    """
    return list(SpecItem.objects.filter(project_id=spec_item.project_id, cat=spec_item.cat,
                                        domain=spec_item.domain, name=spec_item.name).
                exclude(val_set__name='Default').exclude(status='DEL').exclude(status='OBS').
                select_related('val_set').order_by('id'))


def get_spec_item_original(spec_item):
    """
    Return the original of spec_item, a split instance in a ValSet other than Default: the active
    spec_item of its project and category with its domain:name in the Default ValSet (None if there is none)
    """
    return SpecItem.objects.filter(project_id=spec_item.project_id, cat=spec_item.cat, domain=spec_item.domain,
                                   name=spec_item.name, val_set__name='Default').\
                            exclude(status='DEL').exclude(status='OBS').order_by('id').first()


def update_spec_item_aliases(spec_item, aliases, attrs):
    """
    Propagate a change of the attributes attrs (domain and name, the links p_link and s_link) of
    spec_item, which is in the Default ValSet, to its split instances aliases. The instances have the
    domain:name of spec_item before the change: get them (get_spec_item_aliases) before changing it.
    """
    for alias in aliases:
        for attr in attrs:
            setattr(alias, attr, getattr(spec_item, attr))
        alias.save()


def use_links_of_original(spec_item, initial):
    """
    The links (p_link, s_link) of a split instance are those of its original in the Default
    ValSet. Set them in initial, the form values of spec_item (an item in another ValSet), and return a
    warning for every link of the category which was different. A legacy instance has its original in
    p_link (split used to store it there).
    """
    original = get_spec_item_original(spec_item)
    if original is None:
        return []
    warnings = []
    cat_attrs = configs['cats'][spec_item.cat]['attrs']
    for link in ('p_link', 's_link'):
        original_link_id = getattr(original, link + '_id')
        if (initial[link] != original_link_id) and (link in cat_attrs):
            label = cat_attrs[link]['label']
            if initial[link] == original.id:
                warnings.append('The %s of this instance pointed to its original item; it has been replaced '
                                'by the %s of the original' % (label, label))
            else:
                warnings.append('The %s of this instance differed from that of its original item; it has been '
                                'replaced by the %s of the original' % (label, label))
        initial[link] = original_link_id
    return warnings


# Plain SpecItem columns that stay sortable by URL although the list templates do not offer them
_EXTRA_ORDER_BY_FIELDS = ('domain', 'name', 'title')


def _ui_order_by_fields():
    """The sort fields the list templates offer: every 'order_by' key of the column definitions."""
    fields = set(_EXTRA_ORDER_BY_FIELDS)
    for cat_config in configs['cats'].values():
        for value in cat_config.values():
            if isinstance(value, list):
                for column in value:
                    if isinstance(column, dict) and column.get('order_by'):
                        fields.add(column['order_by'])
    return fields


def sanitize_order_by(order_by):
    """Return order_by if it is a permitted sort field, optionally descending ('-field', accepted
    before the fix and kept for old bookmarks), else None (= default domain:name order)."""
    if isinstance(order_by, str) and order_by.removeprefix('-') in _ui_order_by_fields():
        return order_by
    return None


def get_spec_item_query(project_id, application_id, val_set_id, cat, sel_rel, sel_val, order_by):
    """ 
    Query the database for all spec_items belonging to the argument project, application,
    val_set and catefory. 
    If the release identifier (sel_rel_id) is zero, the last version of each spec_item
    is returned; otherwise, the version corresponding to the argument release is returned.
    If sel_val is different from 'Sel_All', then only spec_items with their domain equal to
    sel_val are included in the query.
    If order_by is equal to None, then items are ordered by their domain:name; otherwise,
    they are ordered by the field names in 'order_by'.
    """
    if sel_rel is None:     # Return the latest version of the spec_items
        if (configs['cats'][cat]['level'] == 'project') or (application_id == 0):   
            items = SpecItem.objects.filter(project_id=project_id).filter(cat=cat).filter(val_set_id=val_set_id).\
                        exclude(status='DEL').exclude(status='OBS') 
        else:               # Items to be listed are 'application items'
            items = SpecItem.objects.filter(project_id=project_id, application_id=application_id).filter(cat=cat).filter(val_set_id=val_set_id).\
                        exclude(status='DEL').exclude(status='OBS')
    else:
        if (configs['cats'][cat]['level'] == 'project') or (application_id == 0):   
            items = SpecItem.objects.filter(project_id=project_id).filter(cat=cat).filter(val_set_id=val_set_id).\
                        exclude(status='NEW').exclude(status='MOD')            
        else:               
            items = SpecItem.objects.filter(project_id=project_id, application_id=application_id).filter(cat=cat).filter(val_set_id=val_set_id).\
                        exclude(status='NEW').exclude(status='MOD')
        # Only retain items created before the release date
        items = items.filter(created_at__lte=sel_rel.updated_at)
        # Exclude CNF items updated after the release date
        items = items.exclude(Q(status='CNF') & Q(updated_at__gt=sel_rel.updated_at))
        # Exclude items deleted before the release date 
        items = items.exclude(Q(status='DEL') & Q(updated_at__lt=sel_rel.updated_at))
        # Exclude items which were first updated after the release data and then deleted
        items = items.exclude(Q(status='DEL') & (Q(previous__isnull=False) & Q(previous__updated_at__gt=sel_rel.updated_at)))
        # Exclude items representing updates done before the release date 
        items = items.exclude(Q(status='OBS') & Q(updated_at__lt=sel_rel.updated_at))
        # Exclude items representing updates done after releases later than the selected release
        items = items.exclude(Q(status='OBS') & (Q(previous__isnull=False) & Q(previous__updated_at__gt=sel_rel.updated_at)))

    if (sel_val != "Sel_All"):
        items = items.filter(domain=sel_val)
        
    order_by = sanitize_order_by(order_by)
    if order_by == None:    
        items = items.order_by('domain','name')
    elif order_by in ('p_link', 's_link'):
        items = items.order_by(order_by+'__domain',order_by+'__name')
    elif order_by == 'owner':
        items = items.order_by(order_by+'__username', 'domain','name')
    else:
        items = items.order_by(order_by, 'domain','name')

    return items
    
