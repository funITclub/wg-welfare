from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    # Django 標準の管理サイト。活動ページとは別物で、互いに依存しない。
    path('admin/', admin.site.urls),

    # 活動ページ（funITclub/claude-plugins の wg-activity）。紹介・構想資料・チケット管理。
    # 本番では /welfare/activity/ に付く（homepage の wg-apps.yml で決める）。
    path('activity/', include('welfare_activity.urls', namespace='welfare_activity')),

    # / は WG が作る Web アプリの場所。できるまでは活動ページへ送る（手元で開きやすいように）。
    path('', RedirectView.as_view(pattern_name='welfare_activity:home')),
]
