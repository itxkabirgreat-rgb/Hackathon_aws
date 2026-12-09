"""URL routes for the reports app: REST API under /api/."""

from django.urls import path

from reports import api_views

api_urlpatterns = [
    path("auth/register/", api_views.RegisterView.as_view(), name="api-register"),
    path("auth/login/", api_views.LoginView.as_view(), name="api-login"),
    path("auth/logout/", api_views.LogoutView.as_view(), name="api-logout"),
    path("reports/", api_views.ReportListCreateView.as_view(), name="api-reports"),
    path("reports/mine/", api_views.MyReportsView.as_view(), name="api-reports-mine"),
    path("reports/<int:pk>/", api_views.ReportDetailView.as_view(), name="api-report-detail"),
    path("matches/", api_views.MatchListView.as_view(), name="api-matches"),
    path("matches/<int:pk>/", api_views.MatchDetailView.as_view(), name="api-match-detail"),
    path("matches/<int:pk>/claim/", api_views.ClaimView.as_view(), name="api-match-claim"),
    path("matches/<int:pk>/decline/", api_views.DeclineView.as_view(), name="api-match-decline"),
    path("matches/<int:pk>/respond/", api_views.RespondView.as_view(), name="api-match-respond"),
    path("matches/<int:pk>/contact-consent/", api_views.ContactConsentView.as_view(), name="api-match-consent"),
    path("matches/<int:pk>/contacts/", api_views.ContactsView.as_view(), name="api-match-contacts"),
    path("matches/<int:pk>/handover/mark/", api_views.HandoverMarkView.as_view(), name="api-handover-mark"),
    path("matches/<int:pk>/handover/confirm/", api_views.HandoverConfirmView.as_view(), name="api-handover-confirm"),
    path("matches/<int:pk>/cancel/", api_views.CancelView.as_view(), name="api-match-cancel"),
    path("notifications/", api_views.NotificationListView.as_view(), name="api-notifications"),
    path("notifications/read-all/", api_views.NotificationReadAllView.as_view(), name="api-notifications-read-all"),
    path("notifications/<int:pk>/read/", api_views.NotificationReadView.as_view(), name="api-notification-read"),
]

# Website routes (templates) are added here by the frontend feature.
web_urlpatterns = []

urlpatterns = web_urlpatterns
