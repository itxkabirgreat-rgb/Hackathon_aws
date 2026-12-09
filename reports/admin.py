from django.contrib import admin, messages

from reports.models import Match, Notification, Report
from reports.services import matching as matching_service


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = (
        "title", "reporter", "report_type", "category", "status",
        "fraud_score", "fraud_level", "fraud_reviewed", "created_at",
    )
    list_filter = ("report_type", "category", "status", "fraud_level")
    search_fields = ("title", "description", "location")
    actions = ["clear_high_risk_and_retry"]

    @admin.action(
        description="Clear selected high-risk reports and retry matching"
    )
    def clear_high_risk_and_retry(self, request, queryset):
        cleared = 0
        suggestions = 0
        for report in queryset.filter(fraud_level=Report.FRAUD_HIGH):
            report.fraud_reviewed = True
            report.save(update_fields=["fraud_reviewed", "updated_at"])
            cleared += 1
            if report.status == Report.STATUS_OPEN:
                try:
                    suggestions += len(
                        matching_service.generate_matches_for_report(report)
                    )
                except Exception:  # noqa: BLE001
                    self.message_user(
                        request,
                        f"Matching failed for report {report.pk}; it was "
                        f"cleared and can be retried.",
                        messages.WARNING,
                    )
        self.message_user(
            request,
            f"Cleared {cleared} high-risk report(s); matching produced "
            f"{suggestions} suggestion(s).",
            messages.SUCCESS,
        )


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = (
        "lost_report", "found_report", "score", "match_level", "status",
        "claim_fraud_level", "claim_fraud_reviewed", "created_at",
    )
    list_filter = ("match_level", "status", "claim_fraud_level")
    actions = ["clear_high_risk_claims"]

    @admin.action(description="Clear selected high-risk claims for retry")
    def clear_high_risk_claims(self, request, queryset):
        count = queryset.filter(
            claim_fraud_level=Match.FRAUD_HIGH
        ).update(claim_fraud_reviewed=True)
        self.message_user(
            request,
            f"Cleared {count} high-risk claim(s). The owner may now retry.",
            messages.SUCCESS,
        )


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "recipient", "notification_type", "title", "is_read", "created_at",
    )
    list_filter = ("notification_type", "is_read")
    search_fields = ("recipient__username", "title")
