from django.urls import path

from . import agent, views

urlpatterns = [
    # Marketing Head
    path("overview", views.OverviewView.as_view()),
    path("agents", views.AgentsView.as_view()),
    path("agents/<int:pk>", views.AgentDetailView.as_view()),
    path("agents/<int:pk>/target", views.TargetView.as_view()),
    path("agents/<int:pk>/campaign", views.AssignView.as_view()),
    path("calls", views.CallsView.as_view()),
    path("leads", views.LeadsView.as_view()),
    path("leads/export.csv", views.LeadsExportView.as_view()),
    path("leads/<int:pk>", views.LeadDetailView.as_view()),
    path("campaigns", views.CampaignsView.as_view()),
    path("ringing", views.RingingView.as_view()),
    path("campaigns/routing", views.CampaignRoutingView.as_view()),
    path("campaigns/<str:key>", views.CampaignView.as_view()),
    path("campaigns/<str:key>/refresh", views.CampaignRefreshView.as_view()),
    # Marketing agent
    path("me/status", agent.StatusView.as_view()),
    path("me/start", agent.StartView.as_view()),
    path("me/stop", agent.StopView.as_view()),
    path("me/break", agent.BreakView.as_view()),
    path("me/back", agent.BackView.as_view()),
    path("me/session", agent.SessionView.as_view()),
    path("me/outcome", agent.OutcomeView.as_view()),
]
