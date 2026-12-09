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
from django.shortcuts import render, redirect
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
from django.db.models import OuterRef, Q, Subquery
from django.conf import settings
from django.template.loader import render_to_string

from editor.models import Project, ProjectUser, Application, Release, ValSet, SpecItem
from editor.forms import ApplicationForm, ProjectForm, ValSetForm, ReleaseForm, SpecItemForm, FindReplaceForm, \
                         validate_identifier
from editor.utilities import CleanupFileResponse, sanitize_order_by, get_domains, do_application_release, do_project_release, \
                             get_previous_list, spec_item_to_edit, spec_item_to_latex, \
                             spec_item_to_export, export_to_spec_item, get_expand_items, \
                             get_redirect_url, make_temp_dir, get_default_val_set_id, \
                             del_release, list_trac_items_for_latex, make_obs_spec_item_copy, \
                             mark_spec_item_aliases_as_del, create_and_init_spec_item, \
                             remove_spec_item, update_dom_name_in_val_set, remove_spec_item_aliases, \
                             get_spec_item_query, copy_hidden_values, get_hidden_fields
from editor.imports import import_project_tables, extract_project_zip, IMPORT_MAX_UPLOAD_BYTES, CONFIG_MEMBER
from editor.config_store import InvalidConfigError, StaleConfigError, config_token, save_project_config
from editor.config_validation import ALLOWED_KINDS, MAX_JSON_BYTES, config_error, get_external_cats, validate_config, \
                                     validate_config_file, validate_config_json
from editor.config_cleanup import remove_attribute, remove_category
from editor.config_preview import build_preview
from editor.cat_validators import ERROR, REFERRER_RULES, VALIDATORS, ItemCheck, ItemValues
from editor.configs import do_cat_specific_checks
from editor.project_config import get_request_config, new_project_config, resolve_config, split_cats
from editor.resources import ProjectResource, ApplicationResource, ProjectUserResource, \
                             ValSetResource, SpecItemResource, ReleaseResource
from editor.ext_cats import ext_model_refresh
from editor.convert import neutralise_foreign_irefs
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


def get_cat_config_or_404(project_config, cat):
    """Definition of 'cat' in the project configuration; 404 if it is not defined (unknown or hidden)."""
    try:
        return project_config['cats'][cat]
    except KeyError:
        raise Http404('Unknown category')


def check_cat_level_or_404(cat_config, application):
    """
    Items of a category of level 'project' have no application, items of level 'application' have one: a page
    which would create an item at the other level (add, copy, split under a hand-written URL) is a 404.
    """
    level = cat_config.get('level')
    if (level == 'project' and application is not None) or (level == 'application' and application is None):
        raise Http404('Category not available at this level')


def get_find_replace_updates(config, items, project_id, val_set_id, field, find_string, replace_string, removed=None):
    updates = []
    model_field = SpecItem._meta.get_field(field)
    if find_string == replace_string:
        raise ValidationError(
            'Error: Find and replace values must be different'
        )
    if field in ('domain', 'name'):
        validate_identifier(replace_string)
    project = Project.objects.get(id=project_id)
    for item in items:
        old_value = getattr(item, field)
        if not isinstance(old_value, str) or find_string not in old_value:
            continue
        new_value = old_value.replace(find_string, replace_string)
        if config['cats'][item.cat]['attrs'].get(field, {}).get('kind') in ('ref_text', 'eval_ref'):
            new_value = neutralise_foreign_irefs(item.project, new_value, removed)   # iref-cross-project-disclosure
        model_field.clean(new_value, item)
        # GitHub #21: a replacement which creates a violation of a category rule is refused (nothing is replaced);
        # violations which the item already has do not block it
        check = ItemCheck(config, project, item.cat, 'replace', ItemValues(item, {field: new_value}), item)
        check_errors = [finding.message for finding in do_cat_specific_checks(check) if finding.severity == ERROR]
        if check_errors:
            raise ValidationError('Error: %s:%s: %s' % (item.domain, item.name, check_errors[0]))
        updates.append((item, new_value))

    if field in ('domain', 'name'):
        replacements = {item.id: new_value for item, new_value in updates}
        identifiers = {}
        active_items = SpecItem.objects.select_for_update().filter(
            project_id=project_id, val_set_id=val_set_id
        ).exclude(status='DEL').exclude(status='OBS').values('id', 'domain', 'name')
        for active_item in active_items:
            if active_item['id'] in replacements:
                active_item[field] = replacements[active_item['id']]
            identifier = (active_item['domain'], active_item['name'])
            if identifier in identifiers:
                raise ValidationError(
                    "Error: Name '%s' already exists in domain '%s'" % (
                        active_item['name'], active_item['domain']
                    )
                )
            identifiers[identifier] = active_item['id']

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
    listOfProjects = []
    for project in projects:
        userHasAccess = request.user.is_authenticated and ProjectUser.objects.filter(
            project_id=project, user_id=request.user.id).exists()
         
        applications = project.applications.all().order_by('name')
        for application in applications:
            # list of category names: the menu matches them exactly (not as a substring of Application.cats)
            application.cat_list = split_cats(application.cats)
        default_val_set_id = get_default_val_set_id(request, project)
        
        # Create iterable holding the names of the categories for this project
        project_cats = list(map(lambda x: x.strip(), project.cats.split(',')))
        # Create a subset of the project configuration holding only the project categories which it defines
        project_config = get_request_config(request, project)
        project_configs = {key: value for key, value in project_config['cats'].items() if key in project_cats}
        
        listOfProjects.append({'project': project, 
                               'applications': list(applications),
                               'default_val_set_id': default_val_set_id,
                               'project_configs': project_configs,
                               'user_has_access': userHasAccess})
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
                                  owner = form.cleaned_data['owner'],
                                  config = new_project_config())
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
        form = ProjectForm(project, request.POST, config=get_request_config(request, project))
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
                                             'owner': project.owner},
                           config=get_request_config(request, project))
    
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
    project = Project.objects.get(id=project_id)
    project_config = get_request_config(request, project)     # read before the project is deleted
    
    project_release = project.release
    
    spec_items = SpecItem.objects.filter(project_id=project_id)
    for spec_item in spec_items:    # Remove all cross-references between spec_items
        spec_item.p_link = None
        spec_item.s_link = None
        spec_item.previous = None
        spec_item.save()
    SpecItem.objects.filter(project_id=project_id).delete()
    
    ValSet.objects.filter(project_id=project_id).delete()
    applications = Application.objects.filter(project_id=project_id)
    for application in applications:
        application_release = application.release
        application.delete()
        del_release(request, application_release, 1, project_config)
        
    ProjectUser.objects.filter(project_id=project_id).delete()
    Project.objects.filter(id=project_id).delete()
    del_release(request, project_release, 1, project_config)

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
def config_page(request, project_id):
    """ Configuration page of the project (owner only) """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    # Not named 'config': base_generic.html reads config.name for the breadcrumb of the item pages.
    # The configuration and the editor settings are JSON texts for the data attributes of the page.
    context = {'project': project, 'title': 'Configuration',
               'initial_config': json.dumps(resolve_config(project.config)),
               'config_token': config_token(project.config), 'editor_meta': json.dumps(get_config_editor_meta())}
    return render(request, 'project_config.html', context)


def get_config_editor_meta():
    """ The settings which the configuration editor offers (the server stays the authority) """
    return {'allowed_kinds': {name: list(kinds) for name, kinds in ALLOWED_KINDS.items()},
            'validators': {name: validator.params for name, validator in VALIDATORS.items()},
            'referrer_rules': list(REFERRER_RULES),
            'external_cats': get_external_cats()}


def config_refusal(status, message):
    return JsonResponse({'errors': [config_error('', message)]}, status=status)


def config_check_result(config, errors):
    """ Response of validate and upload: 200 if the configuration is valid, 422 with the errors otherwise """
    return JsonResponse({'valid': not errors, 'errors': errors, 'config': config}, status=200 if not errors else 422)


def read_config_body(request):
    """ (body, None) or (None, error response) for a request whose body is a configuration as JSON """
    if request.content_type != 'application/json':
        return None, config_refusal(415, 'the request must have the content type application/json')
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        length = 0
    if length > MAX_JSON_BYTES:
        return None, config_refusal(413, 'the configuration is larger than %d bytes' % MAX_JSON_BYTES)
    return request.body, None


@login_required
def config_download(request, project_id):
    """ The configuration as a JSON file which can be uploaded again """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    response = HttpResponse(json.dumps(resolve_config(project.config), indent=2, ensure_ascii=False) + '\n',
                            content_type='application/json; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="cordetfw_project_%d_config.json"' % project.id
    return response


@login_required
def config_reload(request, project_id):
    """ The stored configuration and its token, as JSON {"config": ..., "token": ...} """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    return JsonResponse({'config': resolve_config(project.config), 'token': config_token(project.config)})


@login_required
@require_POST
def config_validate(request, project_id):
    """ Validate the posted configuration (JSON body); nothing is stored """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    body, error = read_config_body(request)
    if error:
        return error
    config, errors = validate_config_json(body, project)
    return config_check_result(config, errors)


@login_required
@require_POST
def config_preview(request, project_id):
    """ The rendered preview (HTML fragment) of the posted configuration if it is valid; nothing is stored """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    body, error = read_config_body(request)
    if error:
        return error
    config, errors = validate_config_json(body, project)
    if errors:
        return config_check_result(config, errors)
    html = render_to_string('project_config_preview.html', build_preview(config, project), request=request)
    return JsonResponse({'valid': True, 'errors': [], 'html': html})


@login_required
@require_POST
def config_remove(request, project_id):
    """
    The posted configuration (body {"config": ..., "cat": ..., "attr": ...}) without the category, or the attribute
    of the category, and without the references to it; nothing is stored
    """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    body, error = read_config_body(request)
    if error:
        return error
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return config_refusal(400, 'the request body is not valid JSON')
    config = payload.get('config') if isinstance(payload, dict) else None
    cat, attr = (payload.get('cat'), payload.get('attr')) if isinstance(payload, dict) else (None, None)
    cats = config.get('cats') if isinstance(config, dict) else None
    if not isinstance(cats, dict) or not isinstance(cat, str) or cat not in cats:
        return config_refusal(422, 'the request needs a configuration and the identifier of one of its categories')
    if attr is None:
        cleaned = remove_category(config, cat)
    else:
        attrs = cats[cat].get('attrs') if isinstance(cats[cat], dict) else None
        if not isinstance(attr, str) or not isinstance(attrs, dict) or attr not in attrs:
            return config_refusal(422, 'the category has no field "%s"' % attr if isinstance(attr, str) else
                                  'the field must be given as a text')
        cleaned = remove_attribute(config, cat, attr)
    # The result may be invalid (removing a mandatory field): the editor shows the errors
    return JsonResponse({'config': cleaned, 'errors': validate_config(cleaned, project)})


@login_required
@require_POST
def config_upload(request, project_id):
    """ Validate an uploaded configuration file and return its content; nothing is stored """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    uploaded = request.FILES.get('upload_file')
    if uploaded is None:
        return config_refusal(400, 'no file was uploaded in the field "upload_file"')
    if uploaded.size > MAX_JSON_BYTES:
        return config_refusal(413, 'the configuration is larger than %d bytes' % MAX_JSON_BYTES)
    config, errors = validate_config_file(uploaded, project)
    return config_check_result(config, errors)


@login_required
@require_POST
def config_save(request, project_id):
    """ Validate and store the posted configuration if the header X-Config-Token is the token of the stored one """
    project = Project.objects.get(id=project_id)
    if not is_project_owner(request, project):
        return redirect(base_url)
    body, error = read_config_body(request)
    if error:
        return error
    token = request.headers.get('X-Config-Token')
    if not token:
        return config_refusal(428, 'the header X-Config-Token with the token of the configuration the editor was '
                                   'based on is required')
    try:
        new_token = save_project_config(project.id, body, token)
    except StaleConfigError:
        return config_refusal(409, 'the stored configuration has changed since it was loaded; reload it before saving')
    except InvalidConfigError as invalid:
        return JsonResponse({'saved': False, 'errors': invalid.errors}, status=422)
    return JsonResponse({'saved': True, 'token': new_token})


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
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)      # list-500s: unknown or hidden category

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
    if disp not in ('disp_def', 'disp_short', 'disp_trac') or disp not in cat_config:
        disp = 'disp_def'
    if disp is not None:
        get_parameter_sting += 'disp=' + str(disp) + '&'
    order_by = sanitize_order_by(request.GET.get('order_by'), project_config)
    if order_by is not None:
        get_parameter_sting += 'order_by=' + str(order_by) + '&'
    n_pad_fields = range(len(cat_config[disp])-3)

    # Get selected release object and the list of previous releases
    sel_rel = get_release_for_project_or_404(project, application, sel_rel_id)    # Release to be displayed
    releases = get_previous_list(project.release)       # Only project releases are handled

    # Prepare data for dropdown in header through which users can access
    # the list of all project and applications spec_items
    breadcrumb = {}
    breadcrumb['rest'] = []
    drop_down_items = []
    project_cats = list(map(str.strip, project.cats.split(',')))
    for cat_item in project_cats:
        if cat_item not in project_config['cats']:      # hidden category: not in the menus
            continue
        if (cat_item == cat and application_id == 0) or project_config['cats'][cat_item]['access_from_index']['level'] != 'Project':
            continue
        drop_down_item = {}
        if application_id == 0:
            list_as = project_config['cats'][cat_item]['name']
        else:
            list_as = project.name + ' / ' + project_config['cats'][cat_item]['name']
        drop_down_item['list_as'] = list_as
        drop_down_item['spec_item'] = cat_item
        drop_down_item['project_id'] = project_id
        drop_down_item['application_id'] = 0
        drop_down_item['val_set_id'] = default_val_set.id
        drop_down_item['domain_id'] = sel_val
        drop_down_items.append(drop_down_item)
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
            if cat_item not in project_config['cats']:      # hidden category: not in the menus
                continue
            if (cat_item == cat and application_id == application_item.id) or project_config['cats'][cat_item]['access_from_index']['level'] != 'Application':
                continue
            drop_down_item = {}
            if application_id == application_item.id:
                list_as = project_config['cats'][cat_item]['name']
            else:
                list_as = project.name + ' / ' + application_item.name + ' / ' + project_config['cats'][cat_item]['name']
            drop_down_item['list_as'] = list_as
            drop_down_item['spec_item'] = cat_item
            drop_down_item['project_id'] = project_id
            drop_down_item['application_id'] = application_item.id
            drop_down_item['val_set_id'] = default_val_set.id
            drop_down_item['domain_id'] = sel_val
            drop_down_items.append(drop_down_item)
        if application_id == application_item.id:
            breadcrumb['application_name_active'] = application_item.name
            breadcrumb['active'] = drop_down_items
        else:
            breadcrumb['rest'] += drop_down_items

    # Create list of items to be displayed
    items = get_spec_item_query(project_config, project_id, application_id, val_set_id, cat, sel_rel, sel_val, order_by)
                             
    if (expand_id != None) and (expand_link != 'None'):   # parent_id must be listed together with its children
        expand_items = get_expand_items(project_config, cat, project_id, val_set_id, expand_id, expand_link)     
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
            cat_cfg = cat_config
            # Task 6.6b: FW Profile attributes (ext_attrs, incl. the SVG `image` field) are not editable
            if field_to_search in cat_cfg['attrs'] and field_to_search not in cat_cfg['ext_attrs'] \
                    and cat_cfg['attrs'][field_to_search]['kind'] != 'image':
                try:
                    removed_refs = []
                    with transaction.atomic():
                        item_ids = items.values_list('id', flat=True)
                        locked_items = SpecItem.objects.select_for_update().filter(id__in=item_ids)
                        updates = get_find_replace_updates(
                            project_config, locked_items, project_id, val_set_id, field_to_search,
                            find_string, replace_string, removed_refs
                        )
                        for update_spec_item, new_value in updates:
                            setattr(update_spec_item, field_to_search, new_value)
                            update_spec_item.updated_at = datetime.now(tz=get_current_timezone())
                            update_spec_item.owner = get_user(request)
                            update_spec_item.save()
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
    paginator_items = Paginator(items, cat_config['page_size'])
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
        'config': cat_config, 
        'project_config': project_config,
        'cat': cat, 
        'breadcrumb': breadcrumb,
        'expand_id': expand_id, 
        'expand_items': expand_items,
        'expand_link': expand_link, 
        'n_pad_fields': n_pad_fields, 
        'disp': disp,
        'disp_list': cat_config[disp], 
        'history': False,
        'find_replace_fields': cat_config['attrs'],
        'find_replace_form': find_replace_form,
        'order_by': order_by, 
        'sel_rel': sel_rel,
        'sel_rel_id': sel_rel_id,
        'releases': releases,
        'get_parameter_sting': get_parameter_sting
    }
    return render(request, 'list_spec_items.html', context)    


@login_required         
def add_spec_item(request, cat, project_id, application_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)

    application = get_application_in_project_or_404(project, application_id)
    check_cat_level_or_404(cat_config, application)
    if application is not None:
        title = 'Add '+cat_config['name']+' to Application '+application.name
    else:
        title = 'Add '+cat_config['name']
        
    s_parent, p_parent = check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    sub_title = ''    
    if (s_parent_id != None):
        sub_title = sub_title + cat_config['attrs'].get('s_link', {}).get('label', 's_link') + ' ' + str(s_parent)     
    if (p_parent_id != None):
        sub_title = sub_title + cat_config['attrs'].get('p_link', {}).get('label', 'p_link') + ' ' + str(p_parent)     
        
    if request.method == 'POST':   
        form = SpecItemForm('add', request, cat, project, application, project_config, s_parent_id, p_parent_id, request.POST)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, project_config, cat, form.cleaned_data)
            new_spec_item.cat = cat
            new_spec_item.val_set = default_val_set
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.status = 'NEW'
            new_spec_item.project = project
            new_spec_item.application = application
            new_spec_item.save()
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('add', request, cat, project, application, project_config, s_parent_id, p_parent_id)

    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'sub_title': sub_title, \
               'sel_val': sel_val, 'config': cat_config, 'project_config': project_config, 'cat': cat,
               'spec_items': spec_items}
    return render(request, 'spec_item_form.html', context)  


@login_required         
def edit_spec_item(request, cat, project_id, application_id, item_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    s_parent_id = request.GET.get('s_parent_id')
    p_parent_id = request.GET.get('p_parent_id')
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    application = get_application_in_project_or_404(project, application_id)
    if application is not None:
        title = 'Edit '+cat_config['name']+' in Application '+application.name
    else:
        title = 'Edit '+cat_config['name']+' in Project '+project.name
  
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    get_cat_config_or_404(project_config, spec_item.cat)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if not spec_item.status in ('CNF', 'MOD', 'NEW'):
        messages.error(request, 'Only SpecItems in state CNF, MOD or NEW can be edited ')
        return redirect(base_url)
    
    if request.method == 'POST':   
        form = SpecItemForm('edit', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            request.POST, initial=spec_item_to_edit(spec_item, project_config), item_id=spec_item.id)
        if form.is_valid():
            if spec_item.status == 'CNF':
                spec_item = make_obs_spec_item_copy(request, spec_item)
            hidden = get_hidden_fields(project_config, cat)    # not in the form: the stored values are kept
            for key, value in form.cleaned_data.items():    # Copy form inputs into spec_item
                if key not in hidden:
                    setattr(spec_item, key, value)
            spec_item.updated_at = datetime.now(tz=get_current_timezone())
            spec_item.owner = get_user(request)
            spec_item.save()
            if (spec_item.val_set.name == 'Default') and (('name' in form.changed_data) or ('domain' in form.changed_data)):
                update_dom_name_in_val_set(spec_item)
            for warning in form.rule_warnings:      # GitHub #21: rule violations the item already had
                messages.warning(request, '%s:%s was saved, but it still violates a rule: %s' % (
                    spec_item.domain, spec_item.name, warning))
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, spec_item)
            return redirect(redirect_url)
    else:   
        initial_spec_item_values = spec_item_to_edit(spec_item, project_config)
        if spec_item.status == 'CNF':
            initial_spec_item_values['change_log'] = ''
        form = SpecItemForm('edit', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            initial=initial_spec_item_values, item_id=spec_item.id)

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
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    get_cat_config_or_404(project_config, spec_item.cat)
    spec_item.change_log = ''
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    check_cat_level_or_404(cat_config, application)
    if application is not None:
        title = 'Copy '+cat_config['name']+' in Application '+application.name
    else:
        title = 'Copy '+cat_config['name']+' in Project '+project.name
    if spec_item.val_set != default_val_set:
        messages.error(request, 'Only SpecItems in default ValSet can be copied ')
        return redirect(base_url)
  
    if request.method == 'POST':   
        form = SpecItemForm('copy', request, cat, project, application, project_config, s_parent_id, \
                            p_parent_id, request.POST, initial=spec_item_to_edit(spec_item, project_config),
                            item_id=spec_item.id)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, project_config, cat, form.cleaned_data)
            copy_hidden_values(spec_item, new_spec_item, project_config, cat)
            new_spec_item.cat = cat
            new_spec_item.val_set = default_val_set
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.project = project
            new_spec_item.application = application
            new_spec_item.status = 'NEW'
            new_spec_item.save()
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('copy', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item, project_config))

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
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    get_cat_config_or_404(project_config, spec_item.cat)
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    check_cat_level_or_404(cat_config, application)
    if application is not None:
        title = 'Split '+cat_config['name']+' in Application '+application.name
    else:
        title = 'Split '+cat_config['name']+' in Project '+project.name
    if spec_item.val_set.name != 'Default':
        return redirect(base_url)
    if not spec_item.status in ('CNF', 'MOD', 'NEW'):
        messages.error(request, 'Only SpecItems in state CNF, MOD or NEW can be split ')
        return redirect(base_url)
  
    if request.method == 'POST':   
        form = SpecItemForm('split', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                             request.POST, initial=spec_item_to_edit(spec_item, project_config), item_id=spec_item.id)
        if form.is_valid():
            new_spec_item = create_and_init_spec_item(request, project_config, cat, form.cleaned_data)
            copy_hidden_values(spec_item, new_spec_item, project_config, cat)
            new_spec_item.cat = cat
            new_spec_item.val_set = form.cleaned_data['val_set']
            new_spec_item.updated_at = datetime.now(tz=get_current_timezone())
            new_spec_item.created_at = datetime.now(tz=get_current_timezone())
            new_spec_item.owner = get_user(request)
            new_spec_item.project = project
            new_spec_item.application = application
            new_spec_item.p_link = spec_item
            new_spec_item.status = 'NEW'
            new_spec_item.save()
            redirect_url = get_redirect_url(cat, project_id, application_id, default_val_set.id,\
                                            sel_val, sel_rel_id, s_parent_id, p_parent_id, new_spec_item)
            return redirect(redirect_url)
    else:   
        form = SpecItemForm('split', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item, project_config))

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
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    get_cat_config_or_404(project_config, spec_item.cat)
    application = get_application_in_project_or_404(project, application_id)
    check_parents_in_project_or_404(project, s_parent_id, p_parent_id)
    if application is not None:
        title = 'Delete '+cat_config['name']+' in Application '+application.name
    else:
        title = 'Delete '+cat_config['name']+' in Project '+project.name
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
        form = SpecItemForm('del', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            request.POST, initial=spec_item_to_edit(spec_item, project_config))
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
        form = SpecItemForm('del', request, cat, project, application, project_config, s_parent_id, p_parent_id, \
                            initial=spec_item_to_edit(spec_item, project_config))

    # Generate list of items for the auto-completion list
    spec_items = SpecItem.objects.filter(project_id=project_id, val_set=default_val_set.id).\
                        exclude(status='DEL').exclude(status='OBS').order_by('cat','domain','name')
    context = {'form': form, 'project': project, 'title': title, 'spec_items': spec_items,
               'confirm_delete': True}
    return render(request, 'spec_item_form.html', context) 

        
@login_required         
def export_spec_items(request, cat, project_id, application_id, val_set_id, sel_val, sel_rel_id):
    project = Project.objects.get(id=project_id)
    order_by = request.GET.get('order_by')
    if not has_read_access_to_project(request, project):
        return redirect(base_url)
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    application = get_application_in_project_or_404(project, application_id)
    get_val_set_in_project_or_404(project, val_set_id)
    export_type = request.GET.get('export')

    # Get selected release object 
    sel_rel = get_release_for_project_or_404(project, application, sel_rel_id)   # Selected release to be displayed

    items = get_spec_item_query(project_config, project_id, application_id, val_set_id, cat, sel_rel, sel_val, order_by)

    if cat_config['level'] == 'project':   # Items to be exported are 'project items'
        fdName = project.name.replace(' ','_') + cat + '.csv'
    else:                       # Items to be exported are 'application items'
        if application == None:
            fdName = project.name.replace(' ','') + cat + '.csv'
        else:
            fdName = application.name.replace(' ','') + cat + '.csv'
        
    csv_sep = project_config['general']['csv_sep']
    fd = StringIO()
    for i, item in enumerate(items):
        if (export_type == 'latex_format'):
            item_dic = spec_item_to_latex(item, project_config)
            for trac in cat_config['tracs']:
                item_dic[trac['trac_cat']] = list_trac_items_for_latex(item, trac['trac_cat'], trac['trac_link'])
        else:
            item_dic = spec_item_to_export(item, project_config)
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


def import_rule_warnings(project, project_config, spec_item, stored):
    """
    The violations of the category rules by an imported item about to be saved (`stored`: the stored item it
    replaces, None for a new one) as texts: an import reports them as warnings and imports the row (GitHub #21)
    """
    check = ItemCheck(project_config, project, spec_item.cat, 'import', ItemValues(spec_item), stored)
    return [finding.message for finding in do_cat_specific_checks(check)]


def import_spec_item_row(request, project, application, val_set, default_val_set, cat, sel_val, item, project_config):
    """
    Import one row (a dict read by csv.DictReader) of a spec item CSV file. Returns (reason, warnings):
    reason is None if the row was imported, otherwise the text why it was rejected (nothing saved);
    warnings is a list of texts about an imported row. The caller wraps the call in a transaction.
    """
    attrs = project_config['cats'][cat]['attrs']
    csv_domain = attrs['domain']['label']
    csv_name = attrs['name']['label']
    csv_val_set = attrs['val_set']['label'] if 'val_set' in attrs else None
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
    try:
        validate_identifier(item[csv_domain])
        validate_identifier(item[csv_name])
    except ValidationError as error:
        return str(error), warnings
    for attr_cfg in attrs.values():
        if attr_cfg['kind'] == 'image':         # Task 6.6b: image-svg-unsanitised
            svg_error = svg_rule_violation(item[attr_cfg['label']])
            if svg_error:
                return 'disallowed content in image ('+svg_error+')', warnings
    if (sel_val != 'Sel_All') and (item[csv_domain] != sel_val):
        return 'incorrect Domain', warnings
    if csv_val_set is not None and item[csv_val_set] != val_set.name:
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
        new_spec_item.val_set = val_set
        export_to_spec_item(request, project, item, new_spec_item, project_config, warnings)
        new_spec_item.status = 'NEW'
        new_spec_item.updated_at = now
        new_spec_item.created_at = now
        new_spec_item.previous = None
        new_spec_item.owner = get_user(request)
        new_spec_item.project = project
        new_spec_item.application = application
        warnings += import_rule_warnings(project, project_config, new_spec_item, None)
        new_spec_item.save()
    else:
        if q_cat[0].status == 'CNF':
            spec_item = make_obs_spec_item_copy(request, q_cat[0])
        else:
            spec_item = q_cat[0]
        export_to_spec_item(request, project, item, spec_item, project_config, warnings)
        spec_item.updated_at = datetime.now(tz=get_current_timezone())
        spec_item.owner = get_user(request)
        warnings += import_rule_warnings(project, project_config, spec_item, SpecItem.objects.get(id=spec_item.id))
        spec_item.save()
    return None, warnings


@login_required
def import_spec_items(request, cat, project_id, application_id, val_set_id, sel_val):
    project = Project.objects.get(id=project_id)
    if not has_write_access_to_project(request, project):
        return redirect(base_url)
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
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
            items = csv.DictReader(f, delimiter=project_config['general']['csv_sep'])
            expected_fields = {
                field_config['label']
                for field_config in cat_config['attrs'].values()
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
                            request, project, application, val_set, default_val_set, cat, sel_val, item,
                            project_config)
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
        imp_dir = make_temp_dir(settings.TEMP_DIR, 'cordetfw_editor_', request)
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

    exp_dir = make_temp_dir(settings.TEMP_DIR, 'cordetfw_editor_', request)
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
        # Last, so the six csv members keep their names, content and order: the stored configuration (template if
        # unconfigured, no server settings) with its hidden attribute definitions, which the import restores
        with open(os.path.join(exp_dir, CONFIG_MEMBER), 'w', encoding='utf-8') as fd:
            json.dump(resolve_config(project.config), fd, indent=2, ensure_ascii=False)
            fd.write('\n')
        zip_obj.write(os.path.join(exp_dir, CONFIG_MEMBER), CONFIG_MEMBER)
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
    project_config = get_request_config(request, project)
    cat_config = get_cat_config_or_404(project_config, cat)
    
    default_val_set = ValSet.objects.filter(project_id=project.id).get(name='Default')
    val_set = ValSet.objects.get(id=default_val_set.id)
    disp = 'disp_def'
    disp_list = cat_config[disp]
                                                    
    get_application_in_project_or_404(project, application_id)
    spec_item = get_spec_item_in_project_or_404(project, item_id)
    items = get_previous_list(spec_item)
    context = {'page_items': items, 'project': project, 'application_id': application_id, 'sel_val': sel_val,\
               'config': cat_config, 'project_config': project_config, 'cat': cat, 'expand_id': 0,
               'val_set_id': val_set.id, \
               'val_set': val_set, 'default_val_set_id': default_val_set.id, 'disp': disp, \
               'disp_list': disp_list, 'history': True, 'sel_rel': None, 'sel_rel_id': 0 }
    return render(request, 'list_spec_items.html', context)    
