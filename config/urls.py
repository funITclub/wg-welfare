from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    # チケット管理（funITclub/claude-plugins の django-tracker）。admin の認証もモデル登録も使わない。
    # 本番では /welfare/tracker/ に付く（homepage の wg-apps.yml で決める）。
    path('tracker/', include('welfare_tracker.urls', namespace='welfare_tracker')),

    path('', include('welfare.urls', namespace='welfare')),
]
