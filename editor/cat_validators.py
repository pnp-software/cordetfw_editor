"""Registry of the category validators a project configuration can select (`cats.<Cat>.validators`).

A configuration lists validators as {"name": NAME, "params": {...}}. NAME must be a key of VALIDATORS (functions
of this module) and the params must match its declaration. Nothing is imported, evaluated or executed on the basis
of a configuration value; an unknown name or a malformed entry is a validation error (`check_validator_specs`) and,
if it reaches a save anyway, an error which rejects the item (`run_validators`).

A validator checks one save of an item (`ItemCheck`): the values the item will have and, when a stored item is
changed, the values it has. `run_validators` gives its violations as findings:

* `link_conditional_reference` checks the saves of the item form (also delete and split); its violations are errors.
* The other validators are rules on the stored data. They check the saves of the item form which add, copy or edit
  an item, the rows of a CSV import and Find & Replace; they never block a deletion or a split. A violation which
  the save creates is an error (every violation of a new item, also of a copy); a violation which the stored item
  already has (the same items and values are involved) is a warning: existing data which breaks a rule stays
  editable. A save which changes a value the violation involves (a role, a link, a discriminant) creates a new
  violation. The callers decide what a finding does: the form refuses errors and shows warnings after the save, a
  CSV import reports both as warnings, Find & Replace refuses errors and ignores warnings.

Supported validators (`message` is the error text; details, e.g. the items involved, follow after ': '):

* link_conditional_reference: if the item's `link` ('p_link'/'s_link') points to an item of category
  `when_link_cat`, then `field` must contain exactly one internal reference to an item of category `ref_cat`
  whose `ref_link` is that linked item. ': The reference is invalid' is appended when the reference does not
  resolve to an item of `ref_cat` in the project.
* kind_excludes_link_cat: an item whose attribute `attr` is `value` cannot have its `link` pointing to an item of
  category `link_cat`.
* link_requires_target_link: if the item's `link` points to an item, link `target_link` of that item must be set
  (a missing `link` is a matter of the attribute's `req_in_form`).
* kind_links_agree: if the item's attribute `attr` is `value`, its `link` points to an item of category
  `link_cat` and link `link_field` of that item is set, then the item's `other_link` must point to an item whose
  link `other_field` points to the same item.
* referrers_satisfy: the items of category `referrer_cat` (not deleted or obsolete) whose `referrer_link` points
  to the item must satisfy their validators named `validator` (one of REFERRER_RULES, with the parameters which
  the configuration of `referrer_cat` gives) with the values the item will have; the details name those items.
  It checks a rule of `referrer_cat` from the item they point to (the reverse direction). Without such a
  validator in the configuration of `referrer_cat` nothing is checked.
"""
import re
from typing import Callable, NamedTuple

from django.core.exceptions import ObjectDoesNotExist

from editor.convert import pattern_db
from editor.link_rules import LINK_FIELDS
from editor.models import SpecItem

MAX_MESSAGE_LENGTH = 300
MAX_DETAILS = 10           # items named in one finding

# Parameter kinds: 'str' (non-empty text), 'link' (one of LINK_FIELDS), 'cat' (a category of the configuration),
# 'attr' (an attribute of the category which declares the validator), 'validator' (a name of REFERRER_RULES).
PARAM_KINDS = ('str', 'link', 'cat', 'attr', 'validator')

ERROR = 'error'            # the save is refused
WARNING = 'warning'        # the item is saved; the finding is shown

# Saves (ItemCheck.mode): the item form ('add', 'copy', 'edit', 'split', 'del'), a row of a CSV import ('import')
# and Find & Replace ('replace')
FORM_MODES = ('add', 'copy', 'edit', 'split', 'del')
RULE_MODES = ('add', 'copy', 'edit', 'import', 'replace')

INACTIVE_STATUSES = ('DEL', 'OBS')


class Violation(NamedTuple):
    key: tuple             # the items and values involved; the stored item has the same violation if it has the key
    detail: str = ''


class Finding(NamedTuple):
    severity: str          # ERROR or WARNING
    message: str


class ItemValues:
    """
    The field values of an item for the validators: those of the SpecItem instance `item`, except the fields in
    `changes` ({field: value}). Links are SpecItem instances or None. A value is read when it is asked for.
    """

    def __init__(self, item, changes=None):
        self.item = item
        self.changes = changes or {}

    def get(self, field):
        if field in self.changes:
            return self.changes[field]
        return getattr(self.item, field)


class ItemCheck:
    """
    One save of an item which the validators check.

    config: the project configuration (as the item pages use it); project, cat: of the item; mode: see FORM_MODES
    and RULE_MODES; values: the item's field values as the save stores them (an ItemValues or a dict); stored: the
    stored item which the save changes, None if the save creates an item (add, copy, a new row of an import).
    """

    def __init__(self, config, project, cat, mode, values, stored=None):
        self.config = config
        self.project = project
        self.cat = cat
        self.mode = mode
        self.values = values
        self.stored = stored


class _State:
    """The saved item with the values in which the validators are evaluated (the new or the stored ones)."""

    def __init__(self, check, values):
        self.check = check
        self.values = values

    def link_id(self, target, link):
        """Id of the item which link `link` of item `target` points to; for the saved item the value of this state."""
        stored = self.check.stored
        if stored is not None and target.id == stored.id:
            value = self.values.get(link)
            return value.id if value is not None else None
        return getattr(target, link + '_id')


def _link_conditional_reference(state, item, params):
    link_item = item.get(params['link'])
    if (link_item is None) or (link_item.cat != params['when_link_cat']):
        return []
    text = (item.get(params['field']) or '').strip()
    m = re.match(pattern_db, text)
    if (m is None) or (m.span()[1] != len(text)):
        return [Violation(())]
    ref = text.split(':')
    try:
        target = SpecItem.objects.get(id=ref[1], cat=params['ref_cat'], project_id=state.check.project.id)
    except ObjectDoesNotExist:
        return [Violation((), 'The reference is invalid')]
    back_link = getattr(target, params['ref_link'])
    if (back_link is None) or (back_link.id != link_item.id):
        return [Violation(())]
    return []


def _linked_if_kind(item, params):
    """The item which the `link` of `item` points to if `item` has attribute `attr` = `value` and the target is of
    category `link_cat`, else None."""
    if item.get(params['attr']) != params['value']:
        return None
    target = item.get(params['link'])
    if (target is None) or (target.cat != params['link_cat']):
        return None
    return target


def _kind_excludes_link_cat(state, item, params):
    target = _linked_if_kind(item, params)
    return [Violation((target.id,))] if target is not None else []


def _link_requires_target_link(state, item, params):
    target = item.get(params['link'])
    if (target is None) or (state.link_id(target, params['target_link']) is not None):
        return []
    return [Violation((target.id,))]


def _kind_links_agree(state, item, params):
    target = _linked_if_kind(item, params)
    expected = state.link_id(target, params['link_field']) if target is not None else None
    if expected is None:
        return []
    other = item.get(params['other_link'])
    actual = state.link_id(other, params['other_field']) if other is not None else None
    if actual == expected:
        return []
    return [Violation((target.id, expected, other.id if other is not None else None, actual))]


def _referrers_satisfy(state, item, params):
    check = state.check
    if check.stored is None:
        return []                       # a new item has no referrers
    cat_config = check.config.get('cats', {}).get(params['referrer_cat'])
    specs = cat_config.get('validators') if isinstance(cat_config, dict) else None
    if not isinstance(specs, list):
        return []
    specs = [spec for spec in specs if not _check_spec(spec, '', None, None) and spec['name'] == params['validator']]
    if not specs:
        return []
    referrers = SpecItem.objects.filter(project_id=check.project.id, cat=params['referrer_cat'],
                                        **{params['referrer_link'] + '_id': check.stored.id}) \
        .exclude(status__in=INACTIVE_STATUSES).select_related(*LINK_FIELDS).order_by('domain', 'name', 'id')
    violations = []
    for referrer in referrers:
        values = ItemValues(referrer)
        for spec in specs:
            for violation in VALIDATORS[spec['name']].function(state, values, spec['params']):
                violations.append(Violation((referrer.id,) + violation.key, referrer.domain + ':' + referrer.name))
    return violations


class Validator(NamedTuple):
    function: Callable     # function(state, item, params) -> list of Violation; `item`: the values of the item
    params: dict           # {parameter: kind}; all required
    modes: tuple           # the saves it checks
    compares_stored: bool  # a violation which the stored item has too is a warning


# name -> Validator (see the module docstring)
VALIDATORS = {
    'link_conditional_reference': Validator(_link_conditional_reference, {
        'field': 'attr', 'link': 'link', 'when_link_cat': 'cat', 'ref_cat': 'cat', 'ref_link': 'link',
        'message': 'str'}, FORM_MODES, False),
    'kind_excludes_link_cat': Validator(_kind_excludes_link_cat, {
        'attr': 'attr', 'value': 'str', 'link': 'link', 'link_cat': 'cat', 'message': 'str'}, RULE_MODES, True),
    'link_requires_target_link': Validator(_link_requires_target_link, {
        'link': 'link', 'target_link': 'link', 'message': 'str'}, RULE_MODES, True),
    'kind_links_agree': Validator(_kind_links_agree, {
        'attr': 'attr', 'value': 'str', 'link': 'link', 'link_cat': 'cat', 'link_field': 'link',
        'other_link': 'link', 'other_field': 'link', 'message': 'str'}, RULE_MODES, True),
    'referrers_satisfy': Validator(_referrers_satisfy, {
        'referrer_cat': 'cat', 'referrer_link': 'link', 'validator': 'validator', 'message': 'str'},
        RULE_MODES, True),
}

# The validators which referrers_satisfy can check for the referring items
REFERRER_RULES = ('kind_excludes_link_cat', 'kind_links_agree', 'link_requires_target_link')


def check_validator_specs(specs, path, config=None, cat=None):
    """
    Errors of a `validators` list as (json_path, message) tuples. With `config` (a full configuration) and
    `cat` (the declaring category) category and attribute references are checked too.
    """
    if not isinstance(specs, list):
        return [(path, 'must be a list')]
    errors = []
    for i, spec in enumerate(specs):
        errors += _check_spec(spec, '%s[%d]' % (path, i), config, cat)
    return errors


def _check_spec(spec, path, config, cat):
    if not isinstance(spec, dict):
        return [(path, 'must be an object')]
    errors = [('%s.%s' % (path, key), 'unknown setting') for key in spec if key not in ('name', 'params')]
    name = spec.get('name')
    if not isinstance(name, str) or name not in VALIDATORS:
        return errors + [(path + '.name', 'unknown validator %s; supported: %s' % (
            repr(name)[:60], ', '.join(sorted(VALIDATORS))))]
    params = spec.get('params')
    if not isinstance(params, dict):
        return errors + [(path + '.params', 'must be an object')]
    declared = VALIDATORS[name].params
    errors += [('%s.params.%s' % (path, key), 'unknown parameter') for key in params if key not in declared]
    for key, kind in declared.items():
        value = params.get(key)
        param_path = path + '.params.' + key
        if key not in params:
            errors.append((param_path, 'is required'))
        elif not isinstance(value, str) or not value:
            errors.append((param_path, 'must be a non-empty string'))
        elif kind == 'link' and value not in LINK_FIELDS:
            errors.append((param_path, 'must be one of ' + ', '.join(LINK_FIELDS)))
        elif kind == 'validator' and value not in REFERRER_RULES:
            errors.append((param_path, 'must be one of ' + ', '.join(REFERRER_RULES)))
        elif kind == 'str' and len(value) > MAX_MESSAGE_LENGTH:
            errors.append((param_path, 'must have at most %d characters' % MAX_MESSAGE_LENGTH))
        elif config is not None and kind == 'cat' and value not in config.get('cats', {}):
            errors.append((param_path, 'unknown category "%s"' % value))
        elif config is not None and kind == 'attr' and value not in config.get('cats', {}).get(cat, {}).get('attrs', {}):
            errors.append((param_path, 'unknown attribute "%s" of category "%s"' % (value, cat)))
    return errors


def spec_is_dangling(spec, keeps_cat, keeps_attr):
    """True if a well-formed spec refers to a category or an attribute for which keeps_cat/keeps_attr is False."""
    declared = VALIDATORS[spec['name']].params
    return any((kind == 'cat' and not keeps_cat(spec['params'][key])) or
               (kind == 'attr' and not keeps_attr(spec['params'][key]))
               for key, kind in declared.items())


def prune_validators(specs, keeps_cat, keeps_attr):
    """
    Copy of a `validators` list without the entries which refer to categories/attributes that no longer exist.
    Malformed entries are kept: reporting them is the job of check_validator_specs.
    """
    if not isinstance(specs, list):
        return specs
    return [spec for spec in specs
            if _check_spec(spec, '', None, None) or not spec_is_dangling(spec, keeps_cat, keeps_attr)]


def _message(text, violations):
    """`text` followed by the distinct details of `violations` (at most MAX_DETAILS)."""
    details = []
    for violation in violations:
        if violation.detail and violation.detail not in details:
            details.append(violation.detail)
    if not details:
        return text
    if len(details) > MAX_DETAILS:
        details = details[:MAX_DETAILS] + ['and %d more' % (len(details) - MAX_DETAILS)]
    return text + ': ' + ', '.join(details)


def run_validators(check, specs, path):
    """
    Findings of the validators `specs` (the `validators` setting at `path`) for the save `check`: per validator
    at most one error (the violations the save creates) and one warning (those the stored item already has).
    A spec which does not satisfy the schema is a single configuration error (the item is rejected, never
    checked loosely).
    """
    errors = check_validator_specs(specs, path)
    if errors:
        return [Finding(ERROR, 'Configuration error at %s: %s' % errors[0])]
    findings = []
    for spec in specs:
        validator, params = VALIDATORS[spec['name']], spec['params']
        if check.mode not in validator.modes:
            continue
        violations = validator.function(_State(check, check.values), check.values, params)
        if not violations:
            continue
        stored_keys = set()
        if validator.compares_stored and check.stored is not None:
            stored = ItemValues(check.stored)
            stored_keys = {violation.key for violation in validator.function(_State(check, stored), stored, params)}
        created = [violation for violation in violations if violation.key not in stored_keys]
        kept = [violation for violation in violations if violation.key in stored_keys]
        if created:
            findings.append(Finding(ERROR, _message(params['message'], created)))
        if kept:
            findings.append(Finding(WARNING, _message(params['message'], kept)))
    return findings
