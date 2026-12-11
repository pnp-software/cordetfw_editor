import os
import re
import shutil
import csv
import json

from io import StringIO
from zipfile import ZipFile 
from datetime import datetime
from tablib import Dataset
from itertools import chain
from zipfile import ZipFile
from django.shortcuts import render
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
from django.forms import formset_factory                                 
from django.views import generic
from django.contrib.auth.models import User
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.contrib.auth import update_session_auth_hash, get_user
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.core.files import File
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.forms.models import model_to_dict
from django.core.paginator import Paginator
from django.http import FileResponse
from django.utils.timezone import get_current_timezone
from django.db import transaction
from django.db.models import Count, OuterRef, Prefetch, ProtectedError, Q, Subquery
from django.urls import reverse

from editor.configs import configs
from editor.models import Project, ProjectUser, Application, Release, ValSet, SpecItem
from editor.forms import ApplicationForm, ProjectForm, ValSetForm, ReleaseForm, SpecItemForm, FindReplaceForm
from editor.item_checks import validate_identifier, item_values, value_warnings, replaced_value_error, \
                               INT_MIN, INT_MAX
from editor.utilities import CleanupFileResponse, sanitize_order_by, get_domains, do_application_release, do_project_release, \
                             get_previous_list, spec_item_to_edit, spec_item_to_latex, \
                             spec_item_to_export, export_to_spec_item, get_expand_items, \
                             get_redirect_url, make_temp_dir, get_default_val_set_id, \
                             del_release, list_trac_items_for_latex, make_obs_spec_item_copy, \
                             mark_spec_item_aliases_as_del, create_and_init_spec_item, \
                             remove_spec_item, update_spec_item_aliases, remove_spec_item_aliases, \
                             get_spec_item_query, get_spec_item_aliases, use_links_of_original, \
                             delete_spec_items
from editor.imports import import_project_tables, extract_project_zip, IMPORT_MAX_UPLOAD_BYTES
from editor.resources import ProjectResource, ApplicationResource, ProjectUserResource, \
                             ValSetResource, SpecItemResource, ReleaseResource
from editor.ext_cats import ext_model_refresh
from editor.convert import neutralise_foreign_irefs, convert_edit_to_db
from editor.svg_check import svg_rule_violation
from editor.access import is_project_owner, has_read_access_to_project, \
                    can_create_project, can_add_val_set, has_write_access_to_project, \
                    can_repair, user_has_write_access_to_project, val_set_name_is_default_in_db, get_spec_item_in_project_or_404, get_application_in_project_or_404, \
                    get_val_set_in_project_or_404, get_release_for_project_or_404, \
                    check_parents_in_project_or_404, is_default_val_set_name

import cexprtk
import logging
    
with open(os.environ.get('CORDETFW_CONFIG_PATH', '/etc/dj_cordetfw_config.json')) as config_file:
    config = json.load(config_file)
    
base_url = config['BASE_URL']
logger = logging.getLogger(__name__)


def check_dom_name_unique(project_id, val_set_id, renames, val_set_name=None):
    """
    Raise a ValidationError if two active spec_items of the ValSet have the same domain:name once
    renames ({spec_item id: (domain, name)}) are applied. The active spec_items are locked.
    """
    identifiers = set()
    active_items = SpecItem.objects.select_for_update().filter(
        project_id=project_id, val_set_id=val_set_id
    ).exclude(status='DEL').exclude(status='OBS').values_list('id', 'domain', 'name')
    for item_id, domain, name in active_items:
        identifier = renames.get(item_id, (domain, name))
        if identifier in identifiers:
            msg = "Error: Name '%s' already exists in domain '%s'" % (identifier[1], identifier[0])
            if val_set_name is not None:
                msg += " in ValSet '%s'" % val_set_name
            raise ValidationError(msg)
        identifiers.add(identifier)


def get_find_replace_updates(items, project_id, val_set_id, field, find_string, replace_string, removed=None):
    updates = []
    model_field = SpecItem._meta.get_field(field)
    if find_string == replace_string:
        raise ValidationError(
            'Error: Find and replace values must be different'
        )
    if field in ('domain', 'name'):
        # issue #94: split instances keep the domain:name of their original in the Default ValSet
        if ValSet.objects.get(id=val_set_id).name != 'Default':
            raise ValidationError('Error: Domain and name can only be replaced in the Default ValSet')
        validate_identifier(replace_string)
    for item in items:
        old_value = getattr(item, field)
        if not isinstance(old_value, str) or find_string not in old_value:
            continue
        new_value = old_value.replace(find_string, replace_string)
        if configs['cats'][item.cat]['attrs'].get(field, {}).get('kind') in ('ref_text', 'eval_ref'):
            new_value = neutralise_foreign_irefs(item.project, new_value, removed)   # iref-cross-project-disclosure
        model_field.clean(new_value, item)
        # a value which the replacement makes invalid is refused (a stored violation is not)
        error = replaced_value_error(item, field, new_value)
        if error is not None:
            raise ValidationError(error + ' (item ' + item.domain + ':' + item.name + ')')
        updates.append((item, new_value))

    if field in ('domain', 'name'):
        renames = {}
        alias_renames = {}      # ValSet -> renames of the split instances which update_spec_item_aliases changes
        for item, new_value in updates:
            renames[item.id] = (new_value, item.name) if field == 'domain' else (item.domain, new_value)
            for alias in get_spec_item_aliases(item):
                alias_renames.setdefault(alias.val_set, {})[alias.id] = renames[item.id]
        check_dom_name_unique(project_id, val_set_id, renames)
        for alias_val_set, alias_val_set_renames in alias_renames.items():
            check_dom_name_unique(project_id, alias_val_set.id, alias_val_set_renames, alias_val_set.name)

    return updates

def index(request):
    projects = Project.objects.order_by('name')
    if not request.user.is_staff:
        # non-staff users see only the projects they own or are a member of
        if request.user.is_authenticated:
            projects = projects.filter(Q(owner_id=request.user.id) |
                                       Q(project_users__user_id=request.user.id)).distinct()
        else:
            projects = projects.none()
    projects = projects.select_related('owner', 'release').prefetch_related(
        Prefetch('applications', queryset=Application.objects.select_related('release').order_by('name')),
        Prefetch('val_sets', queryset=ValSet.objects.filter(name='Default'), to_attr='default_val_sets'))
    member_project_ids = set(ProjectUser.objects.filter(user_id=request.user.id).values_list('project_id', flat=True)) \
        if request.user.is_authenticated else set()
    # number of current items of each project, shown in the confirmation of the deletion (staff only)
    item_counts = dict(SpecItem.objects.exclude(status__in=('DEL', 'OBS')).values('project_id')
                       .annotate(n=Count('id')).values_list('project_id', 'n')) if request.user.is_staff else {}
    listOfProjects = []
    for project in projects:
        userHasAccess = project.id in member_project_ids

        applications = project.applications.all()
        if len(project.default_val_sets) == 1:
            default_val_set_id = project.default_val_sets[0].id
        else:       # missing or ambiguous Default ValSet: the lookup reports it
            default_val_set_id = get_default_val_set_id(request, project)
        
        # Create iterable holding the names of the categories for this project
        project_cats = list(map(lambda x: x.strip(), project.cats.split(',')))
        # Create a subset of configs['cats'] holding only the project categories, in alphabetical
        # order of their names (order of the "manage item" dropdowns)
        project_configs = dict(sorted(((key, value) for key, value in configs['cats'].items() if key in project_cats),
                                      key=lambda cat_config: cat_config[1]['name'].lower()))
        
        listOfProjects.append({'project': project, 
                               'applications': list(applications),
                               'default_val_set_id': default_val_set_id,
                               'project_configs': project_configs,
                               'user_has_access': userHasAccess,
                               'item_count': item_counts.get(project.id, 0)})
    context = {'list_of_projects': listOfProjects}
    return render(request, 'index.html', context=context)
 

def help(request):
    """Help function for home page of CordetFwEditor site"""
    context = {'project_name': 'n.a.'}
    return render(request, 'help.html', context=context)


@login_required  
def repair(request):
    """Repair database"""
    if not can_repair(request):
        return redirect(base_url)
    messages.warning(request, 'Nothing to repair')
    return redirect(base_url)


@login_required         
def change_password(request):
    if request.method == 'POST':
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)  # Important!
            messages.success(request, 'Your password was successfully updated!')
            return redirect('change_password')
        else:
            messages.error(request, 'Please correct the error below')
    else:
        form = PasswordChangeForm(request.user)

    context = {'form': form, 'title': 'Change Password'}
    return render(request, 'generic_form.html', context)


@login_required         
def add_application(request, project_id):
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    
    if request.method == 'POST':    # Bind form to posted data 
        form = ApplicationForm(project, request.POST)
        if form.is_valid():
            new_application = Application(name = form.cleaned_data['name'],
                                          desc = form.cleaned_data['description'],
                                          cats = form.cleaned_data['cats'],
                                          project = project)
            do_application_release(request, new_application, "Initial release for application " \
                                   + new_application.name)
            new_application.save()
            return redirect(base_url)
    else:   
        form = ApplicationForm(project)

    context = {'form': form, 'project': project, 'title': 'Add Application to Project '+project.name, }
    return render(request, 'generic_form.html', context)    

@login_required         
def add_project(request):
    if not can_create_project(request):
        return redirect(base_url)
    
    if request.method == 'POST':    
        form = ProjectForm(None, request.POST)
        if form.is_valid():
            new_project = Project(name = form.cleaned_data['name'],
                                  desc = form.cleaned_data['description'],
                                  cats = form.cleaned_data['cats'],
                                  updated_at = datetime.now(tz=get_current_timezone()),
                                  owner = form.cleaned_data['owner'])
            new_release = Release(desc = "Initial release for project " + new_project.name,
                                  release_author = get_user(request),
                                  updated_at = datetime.now(tz=get_current_timezone()),
                                  application_version = 0,
                                  project_version = 0,
                                  previous = None)
            new_release.save()
            new_project.release = new_release
            new_project.save()
            default_val_set = ValSet(desc = 'Default ValSet',
                                     updated_at = datetime.today(),
                                     project = new_project,
                                     name = 'Default')
            default_val_set.save()
            return redirect(base_url)
    else:   
        form = ProjectForm(None)

    context = {'form': form, 'title': 'Add New Project', }
    return render(request, 'generic_form.html', context)    


@login_required         
def edit_project(request, project_id):
    if not can_create_project(request):
        return redirect(base_url)
    project = Project.objects.get(id=project_id)
    
    # Handle case where edit_project is invoked (by POST only) to add a new user to the project or
    # to change its role. If the new user is not yet attached to the project, it is added to it in
    # the specified role. If the specified user is already attached to the project, it is checked
    # whether it is necessary to change its role. The role must be 'RO' or 'RW'.
    user_id = request.POST.get('user_id')
    user_role = request.POST.get('role')
    if user_id != None:
        if user_role not in ('RO', 'RW'):
            messages.error(request, 'Invalid role '+repr(user_role)+': it must be RO or RW')
            return redirect('edit_project', project_id=project_id)
        try:
            new_user = User.objects.get(id=user_id)
        except (User.DoesNotExist, ValueError):
            messages.error(request, 'Invalid user: '+repr(user_id))
            return redirect('edit_project', project_id=project_id)
        if not ProjectUser.objects.filter(project_id=project_id, user_id=new_user.id).exists():
            new_project_user = ProjectUser(updated_at = datetime.now(tz=get_current_timezone()),
                                           user = new_user,
                                           project = project,
                                           role = user_role)
            new_project_user.save()
        else:
            user =  ProjectUser.objects.get(project_id=project_id, user_id=new_user.id)
            if user.role != user_role:
                user.role = user_role
                user.save()
        return redirect('edit_project', project_id=project_id)

    # Handle case where edit_project is invoked to delete a user or ValSet.
    del_user_id = request.POST.get('del_user_id')
    if del_user_id != None:
        try:
            del_user_id = int(del_user_id)
        except ValueError:
            messages.error(request, 'Invalid user: '+repr(del_user_id))
            return redirect('edit_project', project_id=project_id)
        ProjectUser.objects.filter(id=del_user_id, project_id=project_id).delete()
        return redirect('edit_project', project_id=project_id)

    del_val_set_id = request.POST.get('del_val_set_id')
    if del_val_set_id != None:
        try:
            del_val_set_id = int(del_val_set_id)
        except ValueError:
            messages.error(request, 'Invalid ValSet: '+repr(del_val_set_id))
            return redirect('edit_project', project_id=project_id)
        if ValSet.objects.filter(id=del_val_set_id, project_id=project_id).exists() and \
                is_default_val_set_name(ValSet.objects.get(id=del_val_set_id).name):
            messages.error(request, 'The Default ValSet cannot be deleted')
            return redirect('edit_project', project_id=project_id)
        try:
            ValSet.objects.filter(id=del_val_set_id, project_id=project_id).delete()
        except Exception as e:
            messages.error(request, 'Failure to delete ValSet with id '+str(del_val_set_id)+\
                                    ', possibly because it is still in use: '+repr(e))
        return redirect('edit_project', project_id=project_id)

    if request.method != 'POST' and any(k in request.GET for k in ('user_id', 'del_user_id', 'del_val_set_id')):
        # Old bookmarks / stale pages: these links used to change the project. They no longer do.
        messages.warning(request, 'This link no longer changes the project. Use the buttons on this page.')

    if request.method == 'POST':    # Bind form to posted data 
        form = ProjectForm(project, request.POST)
        if form.is_valid():
            project.name = form.cleaned_data['name']
            project.desc = form.cleaned_data['description']
            project.owner = form.cleaned_data['owner']
            project.cats = form.cleaned_data['cats']
            project.save()
            return redirect(base_url)
    else:   
        form = ProjectForm(project, initial={'name': project.name, 
                                             'description': project.desc, 
                                             'cats': project.cats,
                                             'owner': project.owner})
    
    users = User.objects.all().exclude(username=project.owner).order_by('username').values()
    project_users = list(ProjectUser.objects.filter(project_id=project_id))
    val_sets = list(ValSet.objects.filter(project_id=project_id))
    context = {'form': form, 'project': project, 'users': users, \
                'project_users': project_users, 'val_sets': val_sets}
    return render(request, 'edit_project.html', context)    


@login_required         
@require_POST
def del_project(request, project_id):
    if not can_create_project(request):
        return redirect(base_url)
    project = get_object_or_404(Project, id=project_id)
    project_name = project.name

    # All or nothing. Items of another project that point to items of this project make the
    # deletion fail (PROTECT); the transaction then restores everything, including the links removed below.
    try:
        with transaction.atomic():
            project_release = project.release
            # Remove all cross-references between the spec_items of the project
            SpecItem.objects.filter(project_id=project.id).update(p_link=None, s_link=None, previous=None)
            SpecItem.objects.filter(project_id=project.id).delete()

            ValSet.objects.filter(project_id=project.id).delete()
            for application in Application.objects.filter(project_id=project.id):
                application_release = application.release
                application.delete()
                del_release(application_release)

            ProjectUser.objects.filter(project_id=project.id).delete()
            Project.objects.filter(id=project.id).delete()
            del_release(project_release)
    except ProtectedError:
        messages.error(request, 'Project '+project_name+' cannot be deleted: items of other projects refer to its '
                                'items. Nothing was deleted.')
        return redirect(base_url)

    messages.success(request, 'Project '+project_name+' deleted')
    return redirect(base_url)


@login_required
def edit_application(request, application_id):
    application = Application.objects.get(id = application_id)
    project = application.project
    if not is_project_owner(request, project):
        return redirect(base_url)

    if request.method == 'POST':
        form = ApplicationForm(project, request.POST)
        if form.is_valid():
            application.name = form.cleaned_data['name']
            application.desc = form.cleaned_data['description']
            application.cats = form.cleaned_data['cats']
            application.save()
            return redirect(base_url)
    else:
        form = ApplicationForm(project, initial={'name': application.name,
                                                 'description': application.desc,
                                                 'cats': application.cats})

    context = {'form': form, 'title': 'Edit Application '+application.name, }
    return render(request, 'generic_form.html', context)


@login_required         
def make_project_release(request, project_id):
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    
    if request.method == 'POST':    
        form = ReleaseForm(request.POST)
        if form.is_valid():
            if form.cleaned_data['description'].strip() != '':
                do_project_release(request, project, form.cleaned_data['description'])
                return redirect(base_url)
    else:   
        form = ReleaseForm()
            
    context = {'form': form, 'releases': get_previous_list(project.release), 'entity_being_released': project}
    return render(request, 'make_release.html', context)   


@login_required         
def make_application_release(request, application_id):
    application = Application.objects.get(id=application_id)
    if not is_project_owner(request, application.project):
        return redirect(base_url)
    
    if request.method == 'POST':    
        form = ReleaseForm(request.POST)
        if form.is_valid():
            if form.cleaned_data['description'].strip() != '':
                do_application_release(request, application, form.cleaned_data['description'])
                return redirect(base_url)
    else:   
        form = ReleaseForm()
        
    context = {'form': form, 'releases': get_previous_list(application.release), 'entity_being_released': application}
    return render(request, 'make_release.html', context)   


@login_required         
def add_val_set(request, project_id):
    project = Project.objects.get(id=project_id)
    if not can_add_val_set(request):
        return redirect(base_url)
    
    redirect_url = '/editor/'+str(project_id)+'/edit_project'
    if request.method == 'POST':    
        form = ValSetForm(request.POST)
        if form.is_valid() and (is_default_val_set_name(form.cleaned_data['name'])
                                or val_set_name_is_default_in_db(project, form.cleaned_data['name'])):
            form.add_error('name', 'The name Default is reserved for the Default ValSet of the project')
        if form.is_valid():
            new_val_set = ValSet(name = form.cleaned_data['name'],
                                 desc = form.cleaned_data['description'],
                                 project = project,
                                 updated_at = datetime.now(tz=get_current_timezone()))
            new_val_set.save()
            return redirect(redirect_url)
    else:   
        form = ValSetForm()

    context = {'form': form, 'project': project, 'title': 'Add ValSet to Project '+project.name}
    return render(request, 'generic_form.html', context)    

@login_required         
def edit_val_set(request, project_id, val_set_id):
    project = Project.objects.get(id=project_id)
    if not can_add_val_set(request):
        return redirect(base_url)
    val_set = get_val_set_in_project_or_404(project, val_set_id)
    
    redirect_url = '/editor/'+str(project_id)+'/edit_project'
    if request.method == 'POST':    
        form = ValSetForm(request.POST)
        if form.is_valid() and (is_default_val_set_name(form.cleaned_data['name']) or is_default_val_set_name(val_set.name)
                                or val_set_name_is_default_in_db(project, form.cleaned_data['name'], exclude_id=val_set.id)) \
                and (form.cleaned_data['name'] != val_set.name):
            form.add_error('name', 'The Default ValSet cannot be renamed and no other ValSet can be named Default')
        if form.is_valid():
            val_set.name = form.cleaned_data['name']
            val_set.desc = form.cleaned_data['description']
            val_set.updated_at = datetime.now(tz=get_current_timezone())
            val_set.save()
            return redirect(redirect_url)
    else:   
        form = ValSetForm(initial={'name': val_set.name, 'description': val_set.desc})

    context = {'form': form, 'project': project, 'title': 'Edit ValSet '+val_set.name}
    return render(request, 'generic_form.html', context)    


@login_required         
def list_spec_items(request, cat, project_id, application_id, val_set_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    if not has_read_access_to_project(request, project):
        return redirect(base_url)
    if cat not in configs['cats']:      # list-500s: unknown category
        raise Http404('Unknown category')

    if request.method == 'POST' and not user_has_write_access_to_project(request.user.id, project):
        # Find & Replace changes spec_items: read access is not enough
        if request.headers.get('x-requested-with') != 'XMLHttpRequest':
            has_write_access_to_project(request, project)       # queues the usual message
            return redirect(base_url)
        return JsonResponse({'errors': {'__all__': [{'message': 'This operation requires read/write access to project '+project.name,
                                                     'code': 'forbidden'}]}}, status=403)

    application = get_application_in_project_or_404(project, application_id)
    val_set = get_val_set_in_project_or_404(project, val_set_id)
    val_sets = ValSet.objects.filter(project_id=project_id).order_by('name')
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    get_parameter_sting = '?'
    expand_id = request.GET.get('expand_id')
    expand_link = request.GET.get('expand_link')
    if (expand_id != None) and (expand_link != 'None') and \
            ((expand_link not in ('s_link', 'p_link')) or (not (expand_id.isascii() and expand_id.isdigit()))):
        expand_id = expand_link = None      # list-500s: incomplete or invalid expansion parameters are ignored
    if expand_id is not None:
        get_parameter_sting += 'expand_id=' + str(expand_id) + '&'
    if expand_link is not None:
        get_parameter_sting += 'expand_link=' + str(expand_link) + '&'
    # list-500s: an unknown display mode falls back to the default one
    disp = request.GET.get('disp')
    if disp not in ('disp_def', 'disp_short', 'disp_trac') or disp not in configs['cats'][cat]:
        disp = 'disp_def'
    if disp is not None:
        get_parameter_sting += 'disp=' + str(disp) + '&'
    order_by = sanitize_order_by(request.GET.get('order_by'))
    if order_by is not None:
        get_parameter_sting += 'order_by=' + str(order_by) + '&'
    n_pad_fields = range(len(configs['cats'][cat][disp])-3)
    # The rows of the expand items have a Domain and a Name column only if the display list starts
    # with them and leaves a column for the short description; otherwise domain:name and the short
    # description share one cell which spans the display list (issue #81)
    expand_in_columns = (len(configs['cats'][cat][disp]) >= 4) and \
        ([disp_item.get('attrs') for disp_item in configs['cats'][cat][disp][:2]] == [['domain'], ['name']])

    # Get selected release object and the list of previous releases
    sel_rel = get_release_for_project_or_404(project, application, sel_rel_id)    # Release to be displayed
    releases = get_previous_list(project.release)       # Only project releases are handled

    # Prepare data for dropdown in header through which users can access
    # the list of all project and applications spec_items
    breadcrumb = {}
    breadcrumb['rest'] = []
    drop_down_items = []
    project_cats = list(map(str.strip, project.cats.split(',')))
    # links to the full lists of the child categories (configs.json `expand`); some, e.g. Enumerated Value, are not
    # in the index menus
    child_lists = []
    for link in ('s_link', 'p_link'):
        child_cat = configs['cats'][cat]['expand'].get(link, 'None')
        if child_cat == 'None' or child_cat not in project_cats or child_cat in [c['cat'] for c in child_lists]:
            continue
        child_application_id = application_id if configs['cats'][child_cat]['level'] == 'application' else 0
        child_lists.append({'cat': child_cat, 'name': configs['cats'][child_cat]['name'],
                            'application_id': child_application_id})
    for cat_item in project_cats:
        if (cat_item == cat and application_id == 0) or configs['cats'][cat_item]['access_from_index']['level'] != 'Project':
            continue
        drop_down_item = {}
        if application_id == 0:
            list_as = configs['cats'][cat_item]['name']
        else:
            list_as = project.name + ' / ' + configs['cats'][cat_item]['name']
        drop_down_item['list_as'] = list_as
        drop_down_item['spec_item'] = cat_item
        drop_down_item['project_id'] = project_id
        drop_down_item['application_id'] = 0
        drop_down_item['val_set_id'] = default_val_set.id
        drop_down_item['domain_id'] = sel_val
        drop_down_items.append(drop_down_item)
    drop_down_items.sort(key=lambda item: item['list_as'].lower())
    if application_id == 0:
        breadcrumb['active'] = drop_down_items
    else:
        breadcrumb['rest'] = drop_down_items
    applications = project.applications.all().order_by('name')
    for application_item in applications:
        drop_down_items = []
        application_cats = list(map(str.strip, application_item.cats.split(',')))
        if application_cats == ['']:    # There are no categories in this application
            continue
        for cat_item in application_cats:
            if (cat_item == cat and application_id == application_item.id) or configs['cats'][cat_item]['access_from_index']['level'] != 'Application':
                continue
            drop_down_item = {}
            if application_id == application_item.id:
                list_as = configs['cats'][cat_item]['name']
            else:
                list_as = project.name + ' / ' + application_item.name + ' / ' + configs['cats'][cat_item]['name']
            drop_down_item['list_as'] = list_as
            drop_down_item['spec_item'] = cat_item
            drop_down_item['project_id'] = project_id
            drop_down_item['application_id'] = application_item.id
            drop_down_item['val_set_id'] = default_val_set.id
            drop_down_item['domain_id'] = sel_val
            drop_down_items.append(drop_down_item)
        drop_down_items.sort(key=lambda item: item['list_as'].lower())
        if application_id == application_item.id:
            breadcrumb['application_name_active'] = application_item.name
            breadcrumb['active'] = drop_down_items
        else:
            breadcrumb['rest'] += drop_down_items

    # Create list of items to be displayed
    items = get_spec_item_query(project_id, application_id, val_set_id, cat, sel_rel, sel_val, order_by)
                             
    if (expand_id != None) and (expand_link != 'None'):   # parent_id must be listed together with its children
        expand_items = get_expand_items(cat, project_id, val_set_id, expand_id, expand_link)     
        expand_id = int(expand_id)      # Cast is necessary for comparison to spec_item_id in list_spec_items.html
    else:
        expand_items = None

    find_replace_form = FindReplaceForm()
    find_replace_update_count = 0
    find_replace_removed_refs = 0

    # Find & Replace (POST form)
    if request.method == 'POST':
        find_replace_form = FindReplaceForm(request.POST)
        if sel_rel_id != 0:
            # Release views list CNF/OBS/DEL historical rows: never rewrite them
            release_msg = 'Find & Replace is not available on a release view'
            find_replace_form.add_error(None, release_msg)
        elif find_replace_form.is_valid():
            field_to_search = find_replace_form.cleaned_data['field']
            find_string = find_replace_form.cleaned_data['find']
            replace_string = find_replace_form.cleaned_data['replace']
            cat_cfg = configs['cats'][cat]
            # Task 6.6b: FW Profile attributes (ext_attrs, incl. the SVG `image` field) are not editable
            if field_to_search in cat_cfg['attrs'] and field_to_search not in cat_cfg['ext_attrs'] \
                    and cat_cfg['attrs'][field_to_search]['kind'] != 'image':
                try:
                    removed_refs = []
                    with transaction.atomic():
                        item_ids = items.values_list('id', flat=True)
                        locked_items = SpecItem.objects.select_for_update().filter(id__in=item_ids)
                        updates = get_find_replace_updates(
                            locked_items, project_id, val_set_id, field_to_search,
                            find_string, replace_string, removed_refs
                        )
                        # The split instances have the domain:name before the change: get them
                        # first, as an item may take the old domain:name of another one (Int1->Int12, Int12->Int122)
                        aliases = {item.id: get_spec_item_aliases(item) for item, new_value in updates} \
                                  if field_to_search in ('domain', 'name') else {}
                        for update_spec_item, new_value in updates:
                            setattr(update_spec_item, field_to_search, new_value)
                            update_spec_item.updated_at = datetime.now(tz=get_current_timezone())
                            update_spec_item.owner = get_user(request)
                            update_spec_item.save()
                            if field_to_search in ('domain', 'name'):     # as in edit_spec_item (issue #94)
                                update_spec_item_aliases(update_spec_item, aliases[update_spec_item.id],
                                                         ('domain', 'name'))
                        find_replace_update_count = len(updates)
                    if removed_refs:
                        find_replace_removed_refs = len(removed_refs)
                        if request.headers.get('x-requested-with') != 'XMLHttpRequest':
                            messages.warning(request, str(len(removed_refs))+
                                             ' reference(s) to items of another project removed')
                except ValidationError as error:
                    find_replace_form.add_error(None, error)
            else:
                find_replace_form.add_error('field', 'Select a valid field')

        if sel_rel_id != 0 and request.headers.get('x-requested-with') != 'XMLHttpRequest':
            messages.error(request, release_msg)
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            if find_replace_form.errors:
                return JsonResponse(
                    {'errors': find_replace_form.errors.get_json_data()},
                    status=400
                )
            response = {'updated_count': find_replace_update_count}
            if find_replace_removed_refs:
                response['removed_foreign_refs'] = find_replace_removed_refs
            return JsonResponse(response)

    domains = get_domains(cat, application_id, project_id)

    # Pagination
    paginator_items = Paginator(items, configs['cats'][cat]['page_size'])
    # list-500s: a non-integer page is page 1, a page beyond the last one is the last page
    page_items = paginator_items.get_page(request.GET.get('page', 1))
    page_number = page_items.number
    previous_page = None
    if page_items.has_previous():
        previous_page = page_items.previous_page_number()
    next_page = None
    if page_items.has_next():
        next_page = page_items.next_page_number()
    pagination = {
        'page_number': page_number,
        'has_previous': page_items.has_previous(),
        'previous_page': previous_page,
        'has_next': page_items.has_next(),
        'next_page': next_page,
        'page_list': paginator_items.get_elided_page_range(page_number)
    }
    
    context = {
        'page_items': page_items, 
        'pagination': pagination, 
        'project': project,
        'application_id': application_id, 
        'domains': domains,
        'sel_val': sel_val, 
        'val_set': val_set, 
        'val_sets': val_sets,
        'default_val_set_id': default_val_set.id,
        'config': configs['cats'][cat], 
        'cat': cat, 
        'breadcrumb': breadcrumb,
        'expand_id': expand_id, 
        'expand_items': expand_items,
        'expand_link': expand_link, 
        'n_pad_fields': n_pad_fields, 
        'expand_in_columns': expand_in_columns,
        'disp': disp,
        'disp_list': configs['cats'][cat][disp], 
        'history': False,
        'bulk_delete': (sel_rel_id == 0) and (val_set.id == default_val_set.id),
        'find_replace_fields': configs['cats'][cat]['attrs'],
        'find_replace_form': find_replace_form,
        'order_by': order_by, 
        'sel_rel': sel_rel,
        'sel_rel_id': sel_rel_id,
        'releases': releases,
        'child_lists': child_lists,
        'get_parameter_sting': get_parameter_sting
    }
    return render(request, 'list_spec_items.html', context)    


def show_warnings(request, form):
    """ Show the warnings of a saved SpecItemForm (rules broken by values which were already stored) """
    for text in form.warnings:
        messages.warning(request, text)


def refuse_on_release_view(request, cat, project_id, application_id, default_val_set_id, sel_val, sel_rel_id):
    """ Issue #38: a release view is read-only; report it and return to the list of that release """
    messages.error(request, 'This operation is not available on a release view')
    return redirect(reverse('list_spec_items', args=[cat, project_id, application_id, default_val_set_id,
                                                     sel_val, sel_rel_id]))


@login_required         
def add_spec_item(request, cat, project_id, application_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)

    application = get_application_in_project_or_404(project, application_id)
    if application is not None:
        title = 'Add '+configs['cats'][cat]['name']+' to Application '+application.name
    else:
        title = 'Add '+configs['cats'][cat]['name']
        
    s_parent, p_parent = check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    sub_title = ''    
    if (s_parent_id != None):
        sub_title = sub_title + configs['cats'][cat]['attrs']['s_link']['label'] + ' ' + str(s_parent)     
    if (p_parent_id != None):
        sub_title = sub_title + configs['cats'][cat]['attrs']['p_link']['label'] + ' ' + str(p_parent)     
        
    if request.method == 'POST':   
        form = SpecItemForm('add', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, request.POST)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, cat, form.cleaned_data)
            new_spec_item.cat = cat
            new_spec_item.val_set = default_val_set
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.status = 'NEW'
            new_spec_item.project = project
            new_spec_item.application = application
            new_spec_item.save()
            show_warnings(request, form)
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('add', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id)

    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'sub_title': sub_title, \
               'sel_val': sel_val, 'config': configs['cats'][cat], 'cat': cat, 'spec_items': spec_items}
    return render(request, 'spec_item_form.html', context)  


@login_required         
def edit_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)
    application = get_application_in_project_or_404(project, application_id)
    if application is not None:
        title = 'Edit '+configs['cats'][cat]['name']+' in Application '+application.name
    else:
        title = 'Edit '+configs['cats'][cat]['name']+' in Project '+project.name
  
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if not spec_item.status in ('CNF', 'MOD', 'NEW'):
        messages.error(request, 'Only SpecItems in state CNF, MOD or NEW can be edited ')
        return redirect(base_url)
    
    # the links of a split instance are those of its original (link_warnings: they were different)
    initial_spec_item_values = spec_item_to_edit(spec_item)
    link_warnings = []
    if spec_item.val_set.name != 'Default':
        link_warnings = use_links_of_original(spec_item, initial_spec_item_values)

    if request.method == 'POST':   
        form = SpecItemForm('edit', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            request.POST, initial=initial_spec_item_values, item_id=spec_item.id)
        if form.is_valid():
            # The split instances have the domain:name before the change
            aliases = get_spec_item_aliases(spec_item) if spec_item.val_set.name == 'Default' else []
            if spec_item.status == 'CNF':
                spec_item = make_obs_spec_item_copy(request, spec_item)
            for key, value in form.cleaned_data.items():    # Copy form inputs into spec_item
                setattr(spec_item, key, value)    
            spec_item.updated_at = datetime.now(tz=get_current_timezone())
            spec_item.owner = get_user(request)
            spec_item.save()
            # A change of domain:name or of a link is propagated to the split instances
            alias_attrs = [link for link in ('p_link', 's_link') if link in form.changed_data]
            if ('name' in form.changed_data) or ('domain' in form.changed_data):
                alias_attrs += ['domain', 'name']
            if alias_attrs:
                update_spec_item_aliases(spec_item, aliases, alias_attrs)
            show_warnings(request, form)
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, spec_item)
            return redirect(redirect_url)
    else:   
        if spec_item.status == 'CNF':
            initial_spec_item_values['change_log'] = ''
        form = SpecItemForm('edit', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            initial=initial_spec_item_values, item_id=spec_item.id)
    for warning in link_warnings:       # shown with the form, not after saving
        messages.warning(request, warning)

    # Generate list of items for the auto-completion list
    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS')
    query_sets = SpecItem.objects.none()
    for cat in project.cats.split(','):
        query_set = spec_items.filter(cat=cat.strip())
        query_sets = query_sets | query_set
        
    context = {'form': form, 'project': project, 'title': title, 'spec_items': query_sets.order_by('cat','domain','name')}
    return render(request, 'spec_item_form.html', context) 


# Attributes ext_model_refresh (editor/ext_cats.py) may change on the item
REFRESHED_ATTRS = ('domain', 'name', 'p_kind', 'value', 'n1', 'n2', 'n3')


@login_required         
@require_POST
def refresh_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)
    
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    refresh_outcome = ext_model_refresh(request, spec_item)
    if refresh_outcome == 'REFRESH':
        if spec_item.status == 'CNF':
            # ext_model_refresh changed spec_item in memory only; the OBS copy must hold the
            # previous version (refresh-cnf-obs-copy-new-content), so copy the stored item
            # and then apply the refreshed values to the MOD item.
            refreshed = {attr: getattr(spec_item, attr) for attr in REFRESHED_ATTRS}
            spec_item = make_obs_spec_item_copy(request, SpecItem.objects.get(id=spec_item.id))
            for attr, value in refreshed.items():
                setattr(spec_item, attr, value)
        spec_item.updated_at = datetime.now(tz=get_current_timezone())
        spec_item.owner = get_user(request)
        spec_item.save()
        # the FW Profile attributes are taken as they are; a broken rule (e.g. a name which is
        # not an identifier) is reported as a warning
        for text in value_warnings(cat, project, spec_item.application, item_values(spec_item, REFRESHED_ATTRS)):
            messages.warning(request, text)
    elif refresh_outcome in ('NOT_FOUND', 'INVALID'):
        pass        # ext_model_refresh has issued the (informative) message; the item is unchanged
    elif refresh_outcome == 'NO_CHANGE':
        messages.warning(request,'External spec_item has not changed -- no refresh needed')
 
    redirect_url = '/editor/'+cat+'/'+str(project_id)+'/'+str(application_id)+'/'+\
                    str(default_val_set.id)+'/'+sel_val+'/'+str(sel_rel_id)+'/list_spec_items#'+spec_item.domain+':'+spec_item.name
    return redirect(redirect_url)
    

@login_required         
def copy_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    spec_item.change_log = ''
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if application is not None:
        title = 'Copy '+configs['cats'][cat]['name']+' in Application '+application.name
    else:
        title = 'Copy '+configs['cats'][cat]['name']+' in Project '+project.name
    if spec_item.val_set != default_val_set:
        messages.error(request, 'Only SpecItems in default ValSet can be copied ')
        return redirect(base_url)
  
    if request.method == 'POST':   
        form = SpecItemForm('copy', request, cat, project, application, configs['cats'][cat], s_parent_id, \
                            p_parent_id, request.POST, initial=spec_item_to_edit(spec_item), item_id=spec_item.id)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, cat, form.cleaned_data)
            new_spec_item.cat = cat
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.project = project
            new_spec_item.application = application
            new_spec_item.status = 'NEW'
            new_spec_item.save()
            show_warnings(request, form)
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('copy', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item))

    # Generate list of items for the auto-completion list
    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'spec_items': spec_items}
    return render(request, 'spec_item_form.html', context) 

@login_required         
def split_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if application is not None:
        title = 'Split '+configs['cats'][cat]['name']+' in Application '+application.name
    else:
        title = 'Split '+configs['cats'][cat]['name']+' in Project '+project.name
    if spec_item.val_set.name != 'Default':
        return redirect(base_url)
    if not spec_item.status in ('CNF', 'MOD', 'NEW'):
        messages.error(request, 'Only SpecItems in state CNF, MOD or NEW can be split ')
        return redirect(base_url)
  
    if request.method == 'POST':   
        form = SpecItemForm('split', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                             request.POST, initial=spec_item_to_edit(spec_item), item_id=spec_item.id)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, cat, form.cleaned_data)
            new_spec_item.cat = cat
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.project = project
            new_spec_item.application = application
            # the instance is related to spec_item through its domain:name; its links are those of spec_item
            new_spec_item.p_link = spec_item.p_link
            new_spec_item.s_link = spec_item.s_link
            new_spec_item.status = 'NEW'
            new_spec_item.save()
            show_warnings(request, form)
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('split', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item))

    # Generate list of items for the auto-completion list
    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'spec_items': spec_items}
    return render(request, 'spec_item_form.html', context) 


@login_required         
def del_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if sel_rel_id != 0:
        return refuse_on_release_view(request, cat, project_id, application_id, default_val_set.id, sel_val, sel_rel_id)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if application is not None:
        title = 'Delete '+configs['cats'][cat]['name']+' in Application '+application.name
    else:
        title = 'Delete '+configs['cats'][cat]['name']+' in Project '+project.name
    if not spec_item.status in ('CNF', 'MOD', 'NEW'):
        messages.error(request, 'Only SpecItems in state CNF, MOD or NEW can be deleted ')
        return redirect(base_url)

    if request.method == 'POST' and spec_item.status == 'NEW':
        if spec_item.val_set.name == 'Default':
            remove_spec_item_aliases(request, spec_item)
        remove_spec_item(request, spec_item)
        redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                                sel_val, sel_rel_id, s_parent_id, p_parent_id, None)
        return redirect(redirect_url)
  
    if request.method == 'POST':   
        form = SpecItemForm('del', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            request.POST, initial=spec_item_to_edit(spec_item))
        if form.is_valid():
            if spec_item.val_set.name == 'Default':
                mark_spec_item_aliases_as_del(request, spec_item)
            spec_item.status = 'DEL' 
            spec_item.updated_at = datetime.now(tz=get_current_timezone())
            spec_item.owner = get_user(request)
            spec_item.change_log = form.cleaned_data['change_log']
            spec_item.save() 
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                                    sel_val, sel_rel_id, s_parent_id, p_parent_id, None)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('del', request, cat, project, application, configs['cats'][cat], s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item))

    # Generate list of items for the auto-completion list
    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'spec_items': spec_items,
               'confirm_delete': True}
    return render(request, 'spec_item_form.html', context)


class BulkDeleteRefused(Exception):
    """ Rolls back the transaction of bulk_del_spec_items; args[0] are the spec_items which other items refer to """


def bulk_delete_list_url(cat, project_id, application_id, default_val_set_id, sel_val, post):
    """ The list from which the bulk deletion was made, in its display mode, order and page (posted with it) """
    query = []
    disp = post.get('disp')
    if (disp in ('disp_def', 'disp_short', 'disp_trac')) and (disp in configs['cats'][cat]):
        query.append('disp=' + disp)
    order_by = sanitize_order_by(post.get('order_by'))
    if order_by is not None:
        query.append('order_by=' + order_by)
    page = post.get('page', '')
    if page.isascii() and page.isdigit():
        query.append('page=' + page)
    url = reverse('list_spec_items', args=(cat, project_id, application_id, default_val_set_id, sel_val, 0))
    return url + ('?' + '&'.join(query) if query else '')


@login_required
@require_POST
def bulk_del_spec_items(request, cat, project_id, application_id, sel_val):
    """
    Delete the spec_items selected on their list (item_ids: items of category cat in the Default ValSet) as
    del_spec_item deletes each of them; the posted change_log goes to the CNF and MOD items. Nothing is deleted if
    one of them cannot be deleted.
    """
    project = get_object_or_404(Project, id=project_id)
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    if cat not in configs['cats']:
        raise Http404('Unknown category')
    get_application_in_project_or_404(project, application_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    redirect_url = bulk_delete_list_url(cat, project_id, application_id, default_val_set.id, sel_val, request.POST)

    spec_items = []
    for item_id in dict.fromkeys(request.POST.getlist('item_ids')):
        if not (item_id.isascii() and item_id.isdigit()):
            raise Http404('Invalid spec_item id')
        spec_item = get_spec_item_in_project_or_404(project, int(item_id))
        if (spec_item.cat != cat) or (spec_item.val_set_id != default_val_set.id):
            raise Http404('The spec_item is not in the list')
        spec_items.append(spec_item)
    if not spec_items:
        messages.error(request, 'No spec_items selected; nothing was deleted')
        return redirect(redirect_url)
    not_current = [spec_item for spec_item in spec_items if spec_item.status not in ('CNF', 'MOD', 'NEW')]
    if not_current:
        messages.error(request, 'Nothing was deleted: only spec_items in state CNF, MOD or NEW can be deleted (' +
                       ', '.join(spec_item.domain + ':' + spec_item.name for spec_item in not_current) + ')')
        return redirect(redirect_url)

    change_log = convert_edit_to_db(project, request.POST.get('change_log', '').strip())
    try:
        with transaction.atomic():
            referenced = delete_spec_items(request, spec_items, change_log)
            if referenced:
                raise BulkDeleteRefused(referenced)
    except BulkDeleteRefused as refused:
        names = [spec_item.domain + ':' + spec_item.name +
                 ('' if spec_item.val_set_id == default_val_set.id else ' (ValSet ' + spec_item.val_set.name + ')')
                 for spec_item in refused.args[0]]
        messages.error(request, 'Nothing was deleted: other spec_items refer to ' + ', '.join(names))
        return redirect(redirect_url)
    messages.success(request, '%d %s deleted' % (len(spec_items), 'item' if len(spec_items) == 1 else 'items'))
    return redirect(redirect_url)


@login_required         
def export_spec_items(request, cat, project_id, application_id, val_set_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    order_by = request.GET.get('order_by')
    if not has_read_access_to_project(request, project):
        return redirect(base_url)
    application = get_application_in_project_or_404(project, application_id)
    get_val_set_in_project_or_404(project, val_set_id)
    export_type = request.GET.get('export')

    # Get selected release object 
    sel_rel = get_release_for_project_or_404(project, application, sel_rel_id)   # Selected release to be displayed

    items = get_spec_item_query(project_id, application_id, val_set_id, cat, sel_rel, sel_val, order_by)

    if configs['cats'][cat]['level'] == 'project':   # Items to be exported are 'project items'
        fdName = project.name.replace(' ','_') + cat + '.csv'
    else:                       # Items to be exported are 'application items'
        if application == None:
            fdName = project.name.replace(' ','') + cat + '.csv'
        else:
            fdName = application.name.replace(' ','') + cat + '.csv'
        
    csv_sep = configs['general']['csv_sep']
    fd = StringIO()
    for i, item in enumerate(items):
        if (export_type == 'latex_format'):
            item_dic = spec_item_to_latex(item)
            for trac in configs['cats'][cat]['tracs']:
                item_dic[trac['trac_cat']] = list_trac_items_for_latex(item, trac['trac_cat'], trac['trac_link'])
        else:
            item_dic = spec_item_to_export(item)
        if i == 0:      # Open DictWriter and write header fields
            csv_writer = csv.DictWriter(fd, delimiter=csv_sep, fieldnames=list(item_dic.keys()))
            csv_writer.writeheader()
        csv_writer.writerow(item_dic)
    exp_string = fd.getvalue()
    fd.close()        
            
    content_disposition = 'attachment; filename= "' + fdName + '"'
    response = HttpResponse(exp_string, content_type='text/plain')
    response['Content-Disposition'] = content_disposition
    return response            


IMPORT_SUMMARY_MAX_LINES = 20


def import_summary_details(title, entries):
    """ Format [(line, text)] as '. <Title>: line N: text; ... and K more' (empty if no entries) """
    if not entries:
        return ''
    shown = '; '.join('line '+str(n)+': '+text for n, text in entries[:IMPORT_SUMMARY_MAX_LINES])
    if len(entries) > IMPORT_SUMMARY_MAX_LINES:
        shown += '; ... and '+str(len(entries)-IMPORT_SUMMARY_MAX_LINES)+' more'
    return '. '+title+': '+shown


def import_spec_item_row(request, project, application, val_set, default_val_set, cat, sel_val, item):
    """
    Import one row (a dict read by csv.DictReader) of a spec item CSV file. Returns (reason, warnings):
    reason is None if the row was imported, otherwise the text why it was rejected (nothing saved);
    warnings is a list of texts about an imported row. The caller wraps the call in a transaction.
    """
    attrs = configs['cats'][cat]['attrs']
    csv_domain = attrs['domain']['label']
    csv_name = attrs['name']['label']
    csv_val_set = attrs['val_set']['label']
    warnings = []
    if any(value is None for value in item.values()):
        return 'row has fewer columns than the header', warnings
    missing_fields = sorted(
        field_config['label'] for field_config in attrs.values()
        if field_config['req_in_form'] and field_config['kind'] != 'int'
        and not item.get(field_config['label'], '').strip())
    if missing_fields:      # csv-export-not-reimportable: accepted again (the web form still requires them)
        warnings.append('empty required field(s) '+', '.join(missing_fields))
    for field_config in attrs.values():     # integer columns cannot be stored empty (Task 7.4b review)
        if field_config['kind'] == 'int' and field_config['label'] in item:
            cell = item[field_config['label']].strip()
            if cell == '':
                return 'missing '+field_config['label']+' (number)', warnings
            if not re.fullmatch(r'[+-]?[0-9]+', cell):
                return field_config['label']+' is not a whole number', warnings
            # a number outside the range of the column cannot be stored; a long digit string is not converted at all
            sign = '-' if cell.startswith('-') else ''
            digits = cell.lstrip('+-').lstrip('0') or '0'
            if (len(digits) > len(str(INT_MAX))) or not (INT_MIN <= int(sign+digits) <= INT_MAX):
                return field_config['label']+' is out of range ('+str(INT_MIN)+' to '+str(INT_MAX)+')', warnings
    for attr_cfg in attrs.values():
        if attr_cfg['kind'] == 'image':         # Task 6.6b: image-svg-unsanitised
            svg_error = svg_rule_violation(item[attr_cfg['label']])
            if svg_error:
                return 'disallowed content in image ('+svg_error+')', warnings
    if (sel_val != 'Sel_All') and (item[csv_domain] != sel_val):
        return 'incorrect Domain', warnings
    if item[csv_val_set] != val_set.name:
        return 'incorrect ValSet', warnings
    q_all_cat = SpecItem.objects.filter(project_id=project.id, name=item[csv_name],
                                        domain=item[csv_domain]).exclude(status='DEL').exclude(status='OBS')
    if q_all_cat.exclude(cat=cat).exists():
        return 'identifier already in use outside selected category', warnings
    if val_set.name != 'Default':
        if not q_all_cat.filter(cat=cat, val_set_id=default_val_set.id).exists():
            return 'missing from Default ValSet', warnings
    q_cat = q_all_cat.filter(cat=cat, val_set_id=val_set.id)
    now = datetime.now(tz=get_current_timezone())
    if not bool(q_cat):     # The domain:name is new in selected category
        new_spec_item = SpecItem()
        new_spec_item.cat = cat
        export_to_spec_item(request, project, item, new_spec_item, warnings)
        warnings.extend(value_warnings(cat, project, application, item_values(new_spec_item)))
        new_spec_item.status = 'NEW'
        new_spec_item.updated_at = now
        new_spec_item.created_at = now
        new_spec_item.previous = None
        new_spec_item.owner = get_user(request)
        new_spec_item.project = project
        new_spec_item.application = application
        new_spec_item.save()
    else:
        if q_cat[0].status == 'CNF':
            spec_item = make_obs_spec_item_copy(request, q_cat[0])
        else:
            spec_item = q_cat[0]
        export_to_spec_item(request, project, item, spec_item, warnings)
        warnings.extend(value_warnings(cat, project, application, item_values(spec_item)))
        spec_item.updated_at = datetime.now(tz=get_current_timezone())
        spec_item.owner = get_user(request)
        spec_item.save()
    return None, warnings


@login_required
def import_spec_items(request, cat, project_id, application_id, val_set_id, sel_val):
    project = Project.objects.get(id=project_id)
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    val_set = get_val_set_in_project_or_404(project, val_set_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    application = get_application_in_project_or_404(project, application_id)

    redirect_url = '/editor/'+cat+'/'+str(project_id)+'/'+str(application_id)+'/'+str(val_set_id)+\
                           '/'+sel_val+'/'+str(0)+'/list_spec_items'    
  
    if request.method == 'POST':   
        try:
            csv_file = request.FILES['upload_file']
        except Exception as e:
            messages.error(request,'Unable to upload file: '+repr(e))
            return redirect(redirect_url)
        if csv_file.multiple_chunks():
            messages.error(request,'Uploaded file '+csv_file.name+' is too big, size in MB is: '+str(csv_file.size/(1000*1000)))
            return redirect(redirect_url)
        try:
            file_data = csv_file.read().decode('utf-8')
        except UnicodeDecodeError:
            messages.error(request, 'Uploaded file '+csv_file.name+' is not UTF-8 encoded; nothing was imported')
            return redirect(redirect_url)
        try:
            f = StringIO(file_data)
            items = csv.DictReader(f, delimiter=configs['general']['csv_sep'])
            expected_fields = {
                field_config['label']
                for field_config in configs['cats'][cat]['attrs'].values()
            }
            uploaded_fields = set(items.fieldnames or [])
            if uploaded_fields != expected_fields:
                missing_fields = sorted(expected_fields - uploaded_fields)
                unexpected_fields = sorted(uploaded_fields - expected_fields)
                details = []
                if missing_fields:
                    details.append('missing column(s): '+', '.join(missing_fields))
                if unexpected_fields:
                    details.append('unexpected column(s): '+', '.join(unexpected_fields))
                messages.error(
                    request,
                    'Uploaded CSV does not match the selected '+cat+' category: '+'; '.join(details)
                )
                return redirect(redirect_url)
            rejected = []       # [(line, reason)]
            warned = []         # [(line, [warning, ...])] for imported rows
            imported_count = 0
            line = 0
            stopped = None
            while True:
                try:
                    item = next(items)
                except StopIteration:
                    break
                except csv.Error as e:          # unreadable CSV: rows read so far are kept
                    stopped = 'import stopped at line '+str(items.line_num)+': unreadable CSV ('+str(e)+')'
                    logger.exception('import_spec_items: CSV error (project %s, category %s)', project_id, cat)
                    break
                line = items.line_num       # last physical line of the record
                try:
                    with transaction.atomic():      # a row is saved completely or not at all
                        reason, row_warnings = import_spec_item_row(
                            request, project, application, val_set, default_val_set, cat, sel_val, item)
                except Exception:
                    logger.exception('import_spec_items: row at line %s failed (project %s, category %s)',
                                     line, project_id, cat)
                    reason, row_warnings = 'unexpected error (details in the server log)', []
                if reason:
                    rejected.append((line, reason))
                else:
                    imported_count += 1
                    if row_warnings:
                        warned.append((line, row_warnings))
            summary = str(imported_count)+' imported, '+str(len(rejected))+' rejected'
            summary += import_summary_details('Rejected', [(n, r) for n, r in rejected])
            summary += import_summary_details('Warnings', [(n, '; '.join(w)) for n, w in warned])
            if stopped:
                summary += '. '+stopped[0].upper()+stopped[1:]
            if rejected or stopped:
                messages.error(request, summary)
            elif warned:
                messages.warning(request, summary)
            else:
                messages.success(request, summary)
        except Exception as e:
            logger.exception('import_spec_items: unable to process uploaded file (project %s, category %s)',
                             project_id, cat)
            messages.error(request, 'Unable to read or process uploaded file; the details were written to the server log')
    else:
        context = {'project': project, 'title': 'Upload CSV File'}
        return render(request, 'upload_file.html', context)
    return redirect(redirect_url)


@login_required    
def import_project(request):
    if not can_create_project(request):
        return redirect(base_url)
  
    if request.method == 'POST':   
        try:
            zip_file = request.FILES['upload_file']
        except Exception as e:
            messages.error(request,'Unable to upload file: '+repr(e))
            return redirect(base_url)

        if zip_file.size > IMPORT_MAX_UPLOAD_BYTES:         # import-project-no-limits
            messages.error(request,'Unable to import project zip file: the file is larger than '+
                           str(IMPORT_MAX_UPLOAD_BYTES//(1024*1024))+' MB')
            return redirect(base_url)

        # Create directory where import file is unzipped
        temp_dir = configs['general']['temp_dir']
        csv_sep = configs['general']['csv_sep']
        imp_dir = make_temp_dir(temp_dir, 'cordetfw_editor_', request)
        if imp_dir == '':
            return redirect(base_url)
            
        # Unzip import file    (the directory is removed in all cases: temp-dir-not-cleaned)
        try:
            imp_project = os.path.join(imp_dir,'import_project.zip')
            with open(imp_project, 'wb') as fd:
                for chunk in zip_file.chunks():
                    fd.write(chunk)
            try:
                extract_project_zip(imp_project, imp_dir)
            except ValueError as e:         # import-project-no-limits
                messages.error(request,'Unable to import project zip file: '+str(e))
                return redirect(base_url)
            except Exception as e:
                messages.error(request,'Unable to import project zip file: '+repr(e))
                return redirect(base_url)

            import_project_tables(request, imp_dir)
        finally:
            shutil.rmtree(imp_dir, ignore_errors=True)
    else:
        context = {'title': 'Upload Zip File'}
        return render(request, 'upload_file.html', context)

    return redirect(base_url)


@login_required         
def export_project(request, project_id):
    project = Project.objects.get(id=project_id)
    if not has_read_access_to_project(request, project):
        return redirect(base_url)

    temp_dir = configs['general']['temp_dir']
    csv_sep = configs['general']['csv_sep']
    exp_dir = make_temp_dir(temp_dir, 'cordetfw_editor_', request)
    if exp_dir == '':
        return redirect(base_url)
    
    try:
        project_exp = ProjectResource().export(queryset=Project.objects.filter(id=project_id))
        with open(os.path.join(exp_dir,'project.csv'),'w', encoding='utf-8') as fd:
            fd.write(project_exp.csv)

        spec_items_exp = SpecItemResource().export(queryset=SpecItem.objects.filter(project_id=project_id))
        with open(os.path.join(exp_dir,'spec_items.csv'),'w', encoding='utf-8') as fd:
            fd.write(spec_items_exp.csv)

        val_set_exp = ValSetResource().export(queryset=ValSet.objects.filter(project_id=project_id))
        with open(os.path.join(exp_dir,'val_sets.csv'),'w', encoding='utf-8') as fd:
            fd.write(val_set_exp.csv)

        project_users_exp = ProjectUserResource().export(queryset=ProjectUser.objects.filter(project_id=project_id))
        with open(os.path.join(exp_dir,'project_users.csv'),'w', encoding='utf-8') as fd:
            fd.write(project_users_exp.csv)

        release_list = []
        release = project.release
        while release != None:
            release_list.append(release.id)
            release = release.previous
        applications = Application.objects.filter(project_id=project_id)
        for application in applications:
            release = application.release
            while release != None:
                release_list.append(release.id)
                release = release.previous
        releases = Release.objects.filter(id__in=release_list)
    
        releases_exp = ReleaseResource().export(queryset=releases)
        with open(os.path.join(exp_dir,'releases.csv'),'w', encoding='utf-8') as fd:
            fd.write(releases_exp.csv)

        applications_exp = ApplicationResource().export(queryset=applications)
        with open(os.path.join(exp_dir,'applications.csv'),'w', encoding='utf-8') as fd:
            fd.write(applications_exp.csv)

        zip_file_path = os.path.join(exp_dir,'cordetfw_editor_'+project.name+'.zip')
        zip_obj = ZipFile(zip_file_path, 'w')
        zip_obj.write(os.path.join(exp_dir,'project.csv'), 'project.csv')
        zip_obj.write(os.path.join(exp_dir,'applications.csv'), 'applications.csv')
        zip_obj.write(os.path.join(exp_dir,'val_sets.csv'), 'val_sets.csv')
        zip_obj.write(os.path.join(exp_dir,'project_users.csv'), 'project_users.csv')
        zip_obj.write(os.path.join(exp_dir,'releases.csv'), 'releases.csv')
        zip_obj.write(os.path.join(exp_dir,'spec_items.csv'), 'spec_items.csv')
        zip_obj.close()            
            
        zip_file = open(zip_file_path, 'rb')
        return CleanupFileResponse(zip_file, cleanup_dir=exp_dir)     # removes exp_dir when the response is closed
    except BaseException:
        shutil.rmtree(exp_dir, ignore_errors=True)
        raise


@login_required         
def list_spec_item_history(request, cat, project_id, application_id, item_id, sel_val):
    # If application_id is zero, then the items to be listed are 'project items'; otherwise they are 'application items'
    project = Project.objects.get(id=project_id)
    if not has_read_access_to_project(request, project):
        return redirect(base_url)
    
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    val_set = ValSet.objects.get(id=default_val_set.id)
    disp = 'disp_def'
    disp_list = configs['cats'][cat][disp]
                                                    
    get_application_in_project_or_404(project, application_id)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    items = get_previous_list(spec_item)
    context = {'page_items': items, 'project': project, 'application_id': application_id, 'sel_val': sel_val,\
               'config': configs['cats'][cat], 'cat': cat, 'expand_id': 0, 'val_set_id': val_set.id, \
               'val_set': val_set, 'default_val_set_id': default_val_set.id, 'disp': disp, \
               'disp_list': disp_list, 'history': True, 'sel_rel': None, 'sel_rel_id': 0 }
    return render(request, 'list_spec_items.html', context)    
