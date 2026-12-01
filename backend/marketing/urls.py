from django.urls import path

from . import agent, views

urlpatterns = [
    # Marketing Head
    path("overview", views.OverviewView.as_view()),
    path("agents", views.AgentsView.as_view()),
    path("agents/<int:pk>", views.AgentDetailView.as_view()),
    path("agents/<int:pk>/target", views.TargetView.as_view()),
    path("calls", views.CallsView.as_view()),
    path("customers", views.CustomersView.as_view()),
    path("customers/export.csv", views.CustomersExportView.as_view()),
    path("customers/<int:pk>", views.CustomerDetailView.as_view()),
    path("messages/bulk", views.BulkSendView.as_view()),
    path("campaign", views.CampaignView.as_view()),
    path("campaign/refresh", views.CampaignRefreshView.as_view()),
    path("campaign/routing", views.CampaignRoutingView.as_view()),
    # Marketing agent
    path("me/status", agent.StatusView.as_view()),
    path("me/start", agent.StartView.as_view()),
    path("me/stop", agent.StopView.as_view()),
    path("me/break", agent.BreakView.as_view()),
    path("me/back", agent.BackView.as_view()),
    path("me/session", agent.SessionView.as_view()),
    path("me/outcome", agent.OutcomeView.as_view()),
]
