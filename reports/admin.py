from django.contrib import admin

from .models import Match, Notification, Report


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "reporter",
        "report_type",
        "category",
        "status",
        "fraud_score",
        "fraud_level",
        "fraud_reviewed",
        "created_at",
    )
    list_filter = ("report_type", "category", "status", "fraud_level")
    search_fields = ("title", "description", "location")


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = (
        "lost_report",
        "found_report",
        "score",
        "match_level",
        "status",
        "claim_fraud_level",
        "created_at",
    )
    list_filter = ("match_level", "status", "claim_fraud_level")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("recipient", "notification_type", "title", "is_read", "created_at")
    list_filter = ("notification_type", "is_read")
    search_fields = ("recipient__username", "title")
