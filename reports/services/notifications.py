"""Database-backed in-app notification service.

Every notification relates to a Match.  Creation is idempotent via the
unique (recipient, match, notification_type) constraint.
"""

from reports.models import Notification


def create_notification(recipient, match, notification_type, title, message="",
                        refresh=False):
    """Safely create a notification, never raising on duplicates.

    With refresh=True an existing notification is updated and marked
    unread again, so a repeated event is not silently dropped.
    """
    if recipient is None or match is None:
        return None, False
    notification, created = Notification.objects.get_or_create(
        recipient=recipient,
        match=match,
        notification_type=notification_type,
        defaults={"title": title[:180], "message": message or ""},
    )
    if refresh and not created:
        notification.title = title[:180]
        notification.message = message or ""
        notification.is_read = False
        notification.save(update_fields=["title", "message", "is_read"])
    return notification, created


def get_unread_count(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return 0
    return Notification.objects.filter(
        recipient=user, is_read=False
    ).count()


def mark_read(notification, user):
    """Mark one of the user's own notifications as read."""
    if notification.recipient_id != user.id:
        return False
    notification.is_read = True
    notification.save(update_fields=["is_read"])
    return True


def mark_all_read(user):
    return Notification.objects.filter(
        recipient=user, is_read=False
    ).update(is_read=True)


def notifications_for(user):
    return Notification.objects.filter(recipient=user).select_related("match")


__all__ = [
    "create_notification",
    "get_unread_count",
    "mark_read",
    "mark_all_read",
    "notifications_for",
]
