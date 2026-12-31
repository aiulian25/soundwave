"""Common URL patterns"""

from django.urls import path
from common.views import ping, AppVersionView, ReadinessView, SubscriptionRequestView

urlpatterns = [
    path('ping/', ping, name='ping'),
    path('ready/', ReadinessView.as_view(), name='ready'),
    path('version/', AppVersionView.as_view(), name='app-version'),
    path('subscription-requests/<str:request_id>/', SubscriptionRequestView.as_view(), name='subscription-request'),
]
