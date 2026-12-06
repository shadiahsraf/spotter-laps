from django.urls import path

from routing.views import RouteMapView, RouteOptimizationView

app_name = 'routing'

urlpatterns = [
    path('route/', RouteOptimizationView.as_view(), name='route-optimize'),
    path('routes/<str:cache_key>/map/', RouteMapView.as_view(), name='route-map'),
]
