"""DRF permission classes enforcing backend-only access rules.

The frontend never decides authorization; these classes (plus the
workflow service guards) do.
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsReporterOrStaff(BasePermission):
    """Only the reporter of a report, or staff, may see its details."""

    message = "Only the reporter of this report (or staff) can view it."

    def has_object_permission(self, request, view, obj):
        if request.user.is_staff:
            return True
        return obj.reporter_id == request.user.id


class IsMatchParticipant(BasePermission):
    """Only the two participants (or staff) may view match details."""

    message = "Only the participants of this match can view it."

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_staff:
            return True
        return (
            obj.lost_report.reporter_id == user.id
            or obj.found_report.reporter_id == user.id
        )


class IsLostOwner(BasePermission):
    """Only the owner of the LOST report (role-checked in services too)."""

    message = "Only the owner of the lost report may perform this action."

    def has_object_permission(self, request, view, obj):
        if request.user.is_staff:
            return False  # staff review, not staff participation
        return obj.lost_report.reporter_id == request.user.id


class IsFoundOwner(BasePermission):
    """Only the finder (owner of the FOUND report)."""

    message = "Only the finder may perform this action."

    def has_object_permission(self, request, view, obj):
        if request.user.is_staff:
            return False
        return obj.found_report.reporter_id == request.user.id


class IsNotificationRecipient(BasePermission):
    """Only the recipient may read or update a notification."""

    message = "Only the recipient can access this notification."

    def has_object_permission(self, request, view, obj):
        return obj.recipient_id == request.user.id


class ReadOnly(BasePermission):
    def has_permission(self, request, view):
        return request.method in SAFE_METHODS
