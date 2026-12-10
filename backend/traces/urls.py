from django.urls import path

from . import views

urlpatterns = [
    path("auth/signup/", views.SignupView.as_view()),
    path("auth/login/", views.LoginView.as_view()),
    path("auth/logout/", views.LogoutView.as_view()),
    path("auth/me/", views.MeView.as_view()),
    path("projects/", views.ProjectListView.as_view()),
    path("projects/<int:project_id>/", views.ProjectDetailView.as_view()),
    path("projects/<int:project_id>/members/", views.ProjectMemberListView.as_view()),
    path("projects/<int:project_id>/members/<int:user_id>/", views.ProjectMemberView.as_view()),
    path("runs/", views.RunListView.as_view()),
    path("runs/<uuid:pk>/", views.RunDetailView.as_view()),
    path("runs/<uuid:pk>/events/", views.RunEventsView.as_view()),
    path("runs/<uuid:pk>/explain/", views.RunExplainView.as_view()),
    path("runs/<uuid:pk>/diff/<uuid:other_pk>/", views.RunDiffView.as_view()),
    path("ingest/runs/", views.IngestRunCreateView.as_view()),
    path("ingest/runs/<uuid:pk>/steps/", views.IngestStepsView.as_view()),
    path("ingest/runs/<uuid:pk>/finish/", views.IngestRunFinishView.as_view()),
]
