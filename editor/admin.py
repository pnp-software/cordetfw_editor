"""User accounts in /pnpAdmin/: the administrator no longer chooses and passes on passwords. A new account gets
a generated password by e-mail, and the action "Send new password" does the same for existing accounts
(editor/account_mail.py)."""

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserChangeForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction

from .account_mail import deliver, email_taken, new_password_message

EMAIL_TAKEN = 'An account with this e-mail address already exists.'


class UserAddForm(forms.ModelForm):
    """New account without a password field: the password is generated and e-mailed (UserAdminWithMail)."""

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].required = True
        self.fields['email'].help_text = 'The generated password is sent to this address.'

    def clean_username(self):
        username = self.cleaned_data['username']
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError('A user with that username already exists.')
        return username

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data['email'].strip())
        if email_taken(email):
            raise ValidationError(EMAIL_TAKEN)
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_unusable_password()            # replaced by the generated one in save_model
        if commit:
            user.save()
        return user


class UserChangeFormWithUniqueEmail(UserChangeForm):

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data['email'].strip())
        if email and email_taken(email, exclude_pk=self.instance.pk):
            raise ValidationError(EMAIL_TAKEN)
        return email


class UserAdminWithMail(UserAdmin):
    add_form = UserAddForm
    add_form_template = None                    # Django's add template asks for a password
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'description': 'A password is generated and sent to the e-mail address of the new account.',
            'fields': ('username', 'email', 'first_name', 'last_name'),
        }),
    )
    form = UserChangeFormWithUniqueEmail
    list_display = ('username', 'email', 'first_name', 'last_name', 'is_active', 'is_staff',
                    'date_joined', 'last_login')
    actions = ['send_new_password']

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:
            if deliver(new_password_message(request, obj, new_account=True)):
                self.message_user(request, 'The password was sent to %s.' % obj.email, messages.SUCCESS)
            else:
                self.message_user(request, 'The account was saved, but the e-mail with the password could '
                                           'not be sent to %s. Use the action "Send new password" to try '
                                           'again.' % obj.email, messages.ERROR)

    @admin.action(description='Send new password', permissions=['change'])
    def send_new_password(self, request, queryset):
        sent, no_address, failed = [], [], []
        for user in queryset.order_by('username'):
            if not user.email:
                no_address.append(user.get_username())
                continue
            with transaction.atomic():
                if not deliver(new_password_message(request, user, new_account=False)):
                    transaction.set_rollback(True)  # keep the old password: the new one never arrived
                    failed.append(user.get_username())
                    continue
            sent.append(user.get_username())
            if user.pk == request.user.pk:
                update_session_auth_hash(request, user)
        if sent:
            self.message_user(request, 'A new password was sent to: %s.' % ', '.join(sent), messages.SUCCESS)
        if no_address:
            self.message_user(request, 'No e-mail address, nothing sent: %s.' % ', '.join(no_address),
                              messages.WARNING)
        if failed:
            self.message_user(request, 'The e-mail could not be sent, the password is unchanged: %s.'
                              % ', '.join(failed), messages.ERROR)


admin.site.unregister(User)
admin.site.register(User, UserAdminWithMail)
