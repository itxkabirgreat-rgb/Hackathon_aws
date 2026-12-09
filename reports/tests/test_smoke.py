"""Smoke tests verifying the scaffold is functional."""


def test_user_can_be_created(db, django_user_model):
    user = django_user_model.objects.create_user(
        username="smoke", email="smoke@example.com", password="s3cret-pass!"
    )
    assert user.pk is not None
    assert user.check_password("s3cret-pass!")


def test_models_importable(db):
    from reports.models import Match, Notification, Report  # noqa: F401
