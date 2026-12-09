"""
GitHub #13: the checks of the attribute values of a spec_item, shared by the spec_item form (add, edit, copy,
split), the CSV import of a category, Find & Replace and the FW Profile add/refresh (categories Model and FCP).

Existing data which breaks a rule stays editable, deletable, splittable, exportable and importable. A violation
is an ERROR (the value is refused) only for a value which the user enters or changes now: the item is new or the
value differs from the stored one. A violation which is already stored, or which is in an attribute taken from the
FW Profile database (the 'ext_attrs' of the category), is a WARNING which asks the user to correct the item.

Rules (each checks only the attributes which the category has):
- identifier: domain and name hold alphanumeric characters, underscores, dashes and dots in internal positions
- choice: p_kind and s_kind are one of the choices of the category (an empty value is left to the
  required-field check)
- link: the target of p_link and s_link is one of the items get_p_link_choices / get_s_link_choices offer
  (categories for which these functions define no choices are not checked)
- category: the category-specific checks (do_cat_specific_checks in configs.py) on CAT_SPECIFIC_CHECK_ATTRS
The range of the integer attributes (INT_MIN, INT_MAX) is no rule: a value outside it cannot be stored.
"""
import re

from django.core.exceptions import ValidationError
from django.db import models

from editor.configs import configs, get_p_link_choices, get_s_link_choices, cat_specific_check, \
                           CAT_SPECIFIC_CHECK_ATTRS

# Range of the integer attributes n1, n2 and n3 (an IntegerField is a 32-bit INT on MySQL, the production
# database; SQLite would store more, MySQL refuses it)
INT_MIN = -2**31
INT_MAX = 2**31 - 1

# Regex pattern for 'domain' and 'name' (alphanumeric characters, underscores, dashes, and dots only in internal positions)
pattern_identifier = re.compile(r'[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$')
identifier_error = 'Error: Only alphanumeric characters, underscores and dashes allowed; dots must be internal'


def validate_identifier(value):
    if not pattern_identifier.fullmatch(value):
        raise ValidationError(identifier_error)


LINK_CHOICES = {'p_link': get_p_link_choices, 's_link': get_s_link_choices}


def item_values(spec_item, attrs=None):
    """ The values of the attributes of a spec_item which are in attrs (default: all attributes which the
        rules of its category read) and in its category """
    cat_attrs = configs['cats'][spec_item.cat]['attrs']
    if attrs is None:
        attrs = {attr for rule_attrs, check in _rules(spec_item.cat) for attr in rule_attrs}
    return {attr: getattr(spec_item, attr) for attr in cat_attrs if attr in attrs}


def _rules(cat):
    """ The rules of a category: a list of (attributes read by the rule, function(project, application, values)
        returning None or (form field or None, error text, warning text)) """
    cat_config = configs['cats'][cat]
    attrs, ext_attrs = cat_config['attrs'], cat_config['ext_attrs']
    rules = []

    def identifier(attr):
        def check(project, application, values):
            value = values[attr]
            if not value or pattern_identifier.fullmatch(value):
                return None
            where = 'it in FW Profile' if attr in ext_attrs else 'the item'
            return (attr, identifier_error,
                    "%s '%s' contains characters that are not allowed: only alphanumeric characters, underscores "
                    "and dashes, dots only inside; please rename %s" % (attrs[attr]['label'], value, where))
        return check

    def choice(attr):
        choices = list(cat_config[attr + '_choices'])

        def check(project, application, values):
            value = values[attr]
            if value in ('', None) or value in choices:
                return None
            text = "%s '%s' is not one of the choices: %s" % (attrs[attr]['label'], value, ', '.join(choices))
            return (attr, 'Error: ' + text, text + '; please select one of them')
        return check

    def link(attr):
        def check(project, application, values):
            target = values[attr]
            if target is None:
                return None
            choices = LINK_CHOICES[attr](cat, project, application, None, None)
            if choices.query.is_empty() or choices.filter(id=target.id).exists():
                return None
            text = "%s '%s:%s' (%s) is not a valid link target" % (attrs[attr]['label'], target.domain, target.name,
                                                                    target.cat)
            return (attr, 'Error: ' + text, text + '; please select another one')
        return check

    def category(project, application, values):
        text = cat_specific_check(cat, project, values)
        if text == '':
            return None
        return (None, text, text + '; please correct the value')

    for attr in ('domain', 'name'):
        if attr in attrs:
            rules.append(((attr,), identifier(attr)))
    for attr in ('p_kind', 's_kind'):
        if attr in attrs:
            rules.append(((attr,), choice(attr)))
    for attr in ('p_link', 's_link'):
        if attr in attrs:
            rules.append(((attr,), link(attr)))
    if cat in CAT_SPECIFIC_CHECK_ATTRS:
        rules.append((CAT_SPECIFIC_CHECK_ATTRS[cat], category))
    return rules


def _comparable(value):
    """ A value as compared with the stored one: a linked item by its id, a text without surrounding white space
        and with LF line ends (the form strips texts and the browser posts CR LF) """
    if isinstance(value, models.Model):
        return value.pk
    if isinstance(value, str):
        return value.replace('\r\n', '\n').strip()
    return value


def same_value(value, stored_value):
    """ True if value is the stored value (see _comparable) """
    return _comparable(value) == _comparable(stored_value)


def check_item_values(cat, project, application, values, stored=None, warn_stored=True):
    """
    Check the values {attribute: value} of a spec_item of category cat in project (and application, which
    restricts the link targets of some categories). Values are in database representation; a link is a SpecItem
    or None. Only the rules whose attributes are all in values are checked.
    stored: the values of the stored item, or None if the item is new (add, copy, import of a new row).
    Returns (errors, warnings). errors is a list of (form field or None, text): the violations of rules which read
    an attribute that is new or differs from the stored value and is no FW Profile attribute. warnings is a list
    of texts for the other violations (not checked at all if warn_stored is False).
    """
    ext_attrs = configs['cats'][cat]['ext_attrs']

    def entered(attr):
        return (attr not in ext_attrs) and \
               (stored is None or attr not in stored or not same_value(values[attr], stored[attr]))

    errors, warnings = [], []
    for rule_attrs, check in _rules(cat):
        if not all(attr in values for attr in rule_attrs):
            continue
        is_error = any(entered(attr) for attr in rule_attrs)
        if not (is_error or warn_stored):
            continue
        violation = check(project, application, values)
        if violation is None:
            continue
        field, error, warning = violation
        if is_error:
            errors.append((field, error))
        else:
            warnings.append(warning)
    return errors, warnings


def value_warnings(cat, project, application, values):
    """ All violations as warning texts: for values which are accepted as they are (CSV import, FW Profile refresh) """
    return check_item_values(cat, project, application, values, stored=values)[1]


def replaced_value_error(spec_item, field, new_value):
    """
    Find & Replace: the error text if new_value of the field breaks a rule, else None. Violations in the
    other (unchanged) attributes do not count. Only the attributes of the rules which read the field are loaded.
    """
    attrs = {attr for rule_attrs, check in _rules(spec_item.cat) if field in rule_attrs for attr in rule_attrs}
    if not attrs:
        return None
    stored = item_values(spec_item, attrs)
    errors, warnings = check_item_values(spec_item.cat, spec_item.project, spec_item.application,
                                         dict(stored, **{field: new_value}), stored, warn_stored=False)
    return errors[0][1] if errors else None
