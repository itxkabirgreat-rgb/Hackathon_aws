from reports.services import notifications as notification_service


def unread_notifications(request):
    return {
        "unread_count": notification_service.get_unread_count(
            getattr(request, "user", None)
        )
    }
