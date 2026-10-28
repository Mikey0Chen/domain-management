from accounts import views as account_views
from cloudsync import business, renewals
from cloudsync import views as cloud_views
from django.urls import path
from inventory import views
from reminders import views as reminder_views

urlpatterns = [
    path("api/v1/reminders", reminder_views.RemindersView.as_view()),
    path("api/v1/reminders/<uuid:pk>", reminder_views.ReminderView.as_view()),
    path("api/v1/notify/rules", reminder_views.RulesView.as_view()),
    path("api/v1/notify/status", reminder_views.NotifyStatusView.as_view()),
    path("api/v1/notify/scan", reminder_views.ScanRequestView.as_view()),
    path("api/v1/notify/test", reminder_views.TestMessageView.as_view()),
    path("api/v1/notify/tasks/<uuid:pk>/retry", reminder_views.TaskRetryView.as_view()),
    path("api/v1/ops/status", views.OpsStatus.as_view()),
    path("api/v1/cloud/options", business.OptionsView.as_view()),
    path("api/v1/cloud/assets/batch", business.BatchView.as_view()),
    path("api/v1/cloud/assets/export", business.ExportView.as_view()),
    path("api/v1/cloud/assets/<uuid:pk>/business", business.BusinessView.as_view()),
    path("api/v1/cloud/assets/<uuid:pk>/renewals", renewals.SubmitView.as_view()),
    path("api/v1/renewals", renewals.RenewalsView.as_view()),
    path("api/v1/renewals/<uuid:pk>", renewals.RenewalView.as_view()),
    path("api/v1/cloud/assets", cloud_views.AssetsView.as_view()),
    path("api/v1/cloud/assets/<uuid:pk>", cloud_views.AssetView.as_view()),
    path("api/v1/cloud/accounts", cloud_views.AccountsView.as_view()),
    path("api/v1/cloud/accounts/<uuid:pk>/runs", cloud_views.RunsView.as_view()),
    path("api/health/live", views.live),
    path("api/health/ready", views.ready),
    path("api/v1/auth/session", account_views.SessionView.as_view()),
    path("api/v1/auth/login", account_views.LoginView.as_view()),
    path("api/v1/auth/password/initial", account_views.InitialPasswordView.as_view()),
    path("api/v1/auth/logout", account_views.LogoutView.as_view()),
    path("api/v1/accounts", account_views.AccountsView.as_view()),
    path("api/v1/accounts/<int:pk>", account_views.AccountDetailView.as_view()),
    path("api/v1/projects", account_views.ProjectsView.as_view()),
    path("api/v1/audit", account_views.AuditView.as_view()),
    path("api/v1/demo/overview", views.DemoOverview.as_view()),
    path("api/v1/demo/domains", views.DemoDomains.as_view()),
    path("api/v1/demo/domains/<uuid:pk>", views.DemoDomainDetail.as_view()),
]
