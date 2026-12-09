"""Factory helpers for the Trackify service tests."""

from datetime import timedelta

from django.utils import timezone

from reports.models import Report, User

PASSWORD = "sup3r-secret-pass!"


def make_user(username, joined_minutes_ago=100000):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password=PASSWORD,
    )
    if joined_minutes_ago is not None:
        user.date_joined = timezone.now() - timedelta(
            minutes=joined_minutes_ago
        )
        user.save(update_fields=["date_joined"])
    return user


def hours_ago(n):
    return timezone.now() - timedelta(hours=n)


def make_report(reporter, report_type="LOST", **overrides):
    defaults = {
        "title": "Black Samsung Galaxy smartphone",
        "description": (
            "I lost my black Samsung Galaxy smartphone in the central "
            "library on the third floor. It has a cracked screen and a "
            "blue protective case with a space sticker."
        ),
        "category": Report.CATEGORY_ELECTRONICS,
        "brand_model": "Samsung Galaxy S21",
        "color": "black",
        "distinctive_features": "Cracked screen corner, blue case with sticker",
        "location": "Central library, third floor",
        "event_datetime": hours_ago(48),
        "status": Report.STATUS_OPEN,
        "verification_question": "",
    }
    if report_type == Report.TYPE_FOUND:
        defaults["title"] = "Found black Samsung Galaxy smartphone"
        defaults["description"] = (
            "Found a black Samsung Galaxy smartphone in the central "
            "library on the third floor. It has a cracked screen and a "
            "blue protective case."
        )
        defaults["event_datetime"] = hours_ago(24)
        defaults["verification_question"] = (
            "What sticker is on the back of the phone case?"
        )
    defaults.update(overrides)
    return Report.objects.create(
        reporter=reporter, report_type=report_type, **defaults
    )


def identical_photo_fields():
    """Hash + histogram values simulating the same photograph."""
    return {
        "image_hash": "9f8e7d6c5b4a3928",
        "image_hist": [1.0 / 8] * 24,
    }
