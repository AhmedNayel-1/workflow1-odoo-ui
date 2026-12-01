from django.urls import path

from . import views

app_name = "followup"

urlpatterns = [
    path("", views.home, name="home"),
    path("subjects/", views.subject_list, name="list"),
    path("subjects/new/", views.subject_new, name="create"),
    path("subjects/<int:subject_id>/", views.subject_detail, name="detail"),
    path("subjects/<int:subject_id>/pdf/", views.subject_pdf, name="pdf"),
    path("subjects/<int:subject_id>/refer/", views.refer, name="refer"),
    path("subjects/<int:subject_id>/do/", views.subject_do, name="do"),
    path("subjects/<int:subject_id>/status/", views.subject_status, name="status"),
    path("referrals/", views.inbox, name="inbox"),
    path("referrals/<int:recipient_id>/respond/", views.respond, name="respond"),
    path("reports/", views.report, name="report"),
]
