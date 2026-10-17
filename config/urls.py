from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    # チケット管理（funITclub/claude-plugins の django-tracker）。admin の認証もモデル登録も使わない。
    path('tracker/', include('tracker.urls', namespace='tracker')),

    path('', include('welfare.urls', namespace='welfare')),
]
