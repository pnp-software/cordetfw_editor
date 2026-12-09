from django.contrib.auth.views import LoginView
from django.urls import include, path

from . import registration, views

urlpatterns = [
    path('', views.index, name='index'),
    path('help/', views.help, name='help'),
    path('repair/', views.repair, name='repair'),
    # Before django.contrib.auth.urls, which has the same paths and names: these take precedence.
    path('login/', LoginView.as_view(authentication_form=registration.LoginForm), name='login'),
    path('password_reset/', registration.PasswordResetView.as_view(), name='password_reset'),
    path('register/', registration.register, name='register'),
    path('', include('django.contrib.auth.urls')),
    path('change_password', views.change_password, name='change_password'),
    
    path('add_project', views.add_project, name='add_project'),
    path('<int:project_id>/edit_project', views.edit_project, name='edit_project'),
    path('<int:project_id>/del_project', views.del_project, name='del_project'),
    path('<int:project_id>/export_project', views.export_project, name='export_project'),
    path('import_project', views.import_project, name='import_project'),
    path('<int:project_id>/make_project_release', views.make_project_release, name='make_project_release'),

    path('<int:project_id>/config', views.config_page, name='project_config'),
    path('<int:project_id>/config/download', views.config_download, name='project_config_download'),
    path('<int:project_id>/config/reload', views.config_reload, name='project_config_reload'),
    path('<int:project_id>/config/validate', views.config_validate, name='project_config_validate'),
    path('<int:project_id>/config/upload', views.config_upload, name='project_config_upload'),
    path('<int:project_id>/config/save', views.config_save, name='project_config_save'),
    path('<int:project_id>/config/preview', views.config_preview, name='project_config_preview'),
    path('<int:project_id>/config/remove', views.config_remove, name='project_config_remove'),

    path('<int:project_id>/add_val_set', views.add_val_set, name='add_val_set'),
    path('<int:project_id>/<int:val_set_id>/edit_val_set', views.edit_val_set, name='edit_val_set'),
 
    path('<int:project_id>/add_application', views.add_application, name='add_application'),
    path('<int:application_id>/edit_application', views.edit_application, name='edit_application'),
    path('<int:application_id>/make_application_release', views.make_application_release, name='make_application_release'),

    path('<str:cat>/<int:project_id>/<int:application_id>/<int:val_set_id>/<str:sel_val>/<int:sel_rel_id>/list_spec_items', views.list_spec_items, name='list_spec_items'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/list_spec_item_history', views.list_spec_item_history, name='list_spec_item_history'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<str:sel_val>/<int:sel_rel_id>/add_spec_item', views.add_spec_item, name='add_spec_item'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/<int:sel_rel_id>/edit_spec_item', views.edit_spec_item, name='edit_spec_item'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/<int:sel_rel_id>/copy_spec_item', views.copy_spec_item, name='copy_spec_item'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/<int:sel_rel_id>/split_spec_item', views.split_spec_item, name='split_spec_item'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/<int:sel_rel_id>/del_spec_item', views.del_spec_item, name='del_spec_item'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:val_set_id>/<str:sel_val>/<int:sel_rel_id>/export_spec_items', views.export_spec_items, name='export_spec_items'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:val_set_id>/<str:sel_val>/import_spec_items', views.import_spec_items, name='import_spec_items'),
    path('<str:cat>/<int:project_id>/<int:application_id>/<int:item_id>/<str:sel_val>/<int:sel_rel_id>/refresh_spec_item', views.refresh_spec_item, name='refresh_spec_item'),
    
]
