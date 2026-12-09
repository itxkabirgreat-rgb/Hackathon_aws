"""Website tests: page access, admin actions and the Ali/Sara journey."""

import io

import pytest
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from reports.models import Match, Notification, Report
from reports.tests.helpers import PASSWORD, make_report, make_user

pytestmark = pytest.mark.django_db


def _photo(name="p.png", color=(10, 10, 10)):
    buf = io.BytesIO()
    img = Image.new("RGB", (40, 40), color)
    for x in range(20):
        img.putpixel((x, x), (255, 255, 255))
    img.save(buf, "PNG")
    buf.seek(0)
    buf.name = name
    return buf


def _login(client, user):
    assert client.login(username=user.username, password=PASSWORD)
    return client


def test_public_pages(client):
    for name in ("home", "login", "register"):
        assert client.get(reverse(name)).status_code == 200


def test_private_pages_redirect_anonymous(client):
    for name in (
        "dashboard", "report-create", "my-reports", "match-list",
        "notification-list",
    ):
        resp = client.get(reverse(name))
        assert resp.status_code == 302
        assert "/login/" in resp["Location"]


def test_private_pages_for_logged_in_user(client):
    _login(client, make_user("ali"))
    for name in (
        "dashboard", "report-create", "my-reports", "match-list",
        "notification-list",
    ):
        assert client.get(reverse(name)).status_code == 200


def test_register_unique_email_case_insensitive(client):
    make_user("existing")
    resp = client.post(reverse("register"), {
        "username": "newbie", "email": "EXISTING@example.com",
        "password1": PASSWORD, "password2": PASSWORD,
    })
    assert resp.status_code == 200
    assert not User.objects.filter(username="newbie").exists()


def test_found_report_requires_verification_question(client):
    _login(client, make_user("sara"))
    resp = client.post(reverse("report-create"), {
        "report_type": "FOUND", "title": "Phone", "description": "A phone",
        "category": "ELECTRONICS", "location": "Library",
        "event_datetime": "2020-01-01T10:00",
    })
    assert resp.status_code == 200
    assert Report.objects.count() == 0


def test_future_event_rejected(client):
    _login(client, make_user("ali"))
    future = (timezone.now() + timezone.timedelta(days=2)).strftime(
        "%Y-%m-%dT%H:%M"
    )
    resp = client.post(reverse("report-create"), {
        "report_type": "LOST", "title": "Phone", "description": "A phone",
        "category": "ELECTRONICS", "location": "Library",
        "event_datetime": future,
    })
    assert resp.status_code == 200
    assert Report.objects.count() == 0


def test_invalid_image_rejected(client):
    _login(client, make_user("ali"))
    bad = io.BytesIO(b"not an image")
    bad.name = "x.png"
    resp = client.post(reverse("report-create"), {
        "report_type": "LOST", "title": "Phone", "description": "A phone",
        "category": "ELECTRONICS", "location": "Library",
        "event_datetime": "2020-01-01T10:00", "image": bad,
    })
    assert resp.status_code == 200
    assert Report.objects.count() == 0


def test_ali_sara_journey_via_web(client, django_user_model):
    from django.test import Client

    ali_c, sara_c, eve_c = client, Client(), Client()

    # Registration through the website.
    for c, name in ((ali_c, "ali"), (sara_c, "sara"), (eve_c, "eve")):
        resp = c.post(reverse("register"), {
            "username": name, "email": f"{name}@example.com",
            "password1": PASSWORD, "password2": PASSWORD,
        })
        assert resp.status_code == 302
    ali = User.objects.get(username="ali")
    sara = User.objects.get(username="sara")
    for u in (ali, sara):  # avoid the new-account fraud rule
        u.date_joined = timezone.now() - timezone.timedelta(days=30)
        u.save()

    lost_resp = ali_c.post(reverse("report-create"), {
        "report_type": "LOST", "title": "Black Samsung Galaxy smartphone",
        "description": "I lost my black Samsung Galaxy smartphone in the "
                       "central library on the third floor. Cracked screen "
                       "and blue protective case.",
        "category": "ELECTRONICS", "brand_model": "Samsung Galaxy S21",
        "color": "black", "distinctive_features": "cracked screen, blue case",
        "location": "Central library, third floor",
        "event_datetime": (timezone.now() - timezone.timedelta(hours=48))
        .strftime("%Y-%m-%dT%H:%M"),
        "image": _photo(),
    })
    assert lost_resp.status_code == 200
    assert Report.objects.get(reporter=ali).status == "OPEN"

    found_resp = sara_c.post(reverse("report-create"), {
        "report_type": "FOUND", "title": "Found black Samsung smartphone",
        "description": "Found a black Samsung Galaxy smartphone in the "
                       "central library on the third floor. Cracked screen "
                       "and blue protective case.",
        "category": "ELECTRONICS", "brand_model": "Samsung Galaxy S21",
        "color": "black", "distinctive_features": "cracked screen, blue case",
        "location": "Central library, third floor",
        "event_datetime": (timezone.now() - timezone.timedelta(hours=24))
        .strftime("%Y-%m-%dT%H:%M"),
        "verification_question": "What sticker is on the phone case?",
        "image": _photo("f.png"),
    })
    assert found_resp.status_code == 200
    match = Match.objects.get()
    assert match.status == "SUGGESTED"
    assert Notification.objects.filter(
        recipient=ali, notification_type="MATCH_FOUND"
    ).exists()

    # Visibility: finder and stranger cannot see a SUGGESTED match.
    assert sara_c.get(reverse("match-detail", args=[match.pk])).status_code == 404
    assert eve_c.get(reverse("match-detail", args=[match.pk])).status_code == 404

    detail = ali_c.get(reverse("match-detail", args=[match.pk]))
    assert detail.status_code == 200
    assert b"What sticker is on the phone case?" in detail.content
    assert b"Submit claim" in detail.content
    assert b"Accept claim" not in detail.content
    assert ali_c.get(reverse("match-list")).status_code == 200

    # Finder cannot claim; stranger cannot claim.
    sara_c.post(reverse("match-claim", args=[match.pk]), {"answer": "x"})
    eve_c.post(reverse("match-claim", args=[match.pk]), {"answer": "x"})
    match.refresh_from_db()
    assert match.status == "SUGGESTED"

    ali_c.post(reverse("match-claim", args=[match.pk]),
               {"answer": "A silver star sticker"})
    match.refresh_from_db()
    assert match.status == "CLAIM_REQUESTED"
    assert Notification.objects.filter(
        recipient=sara, notification_type="CLAIM_REQUESTED"
    ).exists()

    sara_detail = sara_c.get(reverse("match-detail", args=[match.pk]))
    assert b"A silver star sticker" in sara_detail.content
    assert b"Accept claim" in sara_detail.content
    ali_detail = ali_c.get(reverse("match-detail", args=[match.pk]))
    assert b"Accept claim" not in ali_detail.content
    assert eve_c.get(reverse("match-detail", args=[match.pk])).status_code == 404

    # Owner cannot do finder actions.
    ali_c.post(reverse("match-respond", args=[match.pk]),
               {"decision": "accept"})
    match.refresh_from_db()
    assert match.status == "CLAIM_REQUESTED"

    sara_c.post(reverse("match-respond", args=[match.pk]),
                {"decision": "accept"})
    match.refresh_from_db()
    assert match.status == "APPROVED"

    ali_c.post(reverse("match-consent", args=[match.pk]),
               {"contact_note": "Call 0300"})
    page = sara_c.get(reverse("match-detail", args=[match.pk]))
    assert b"ali@example.com" not in page.content
    sara_c.post(reverse("match-consent", args=[match.pk]),
                {"contact_note": "Desk 5"})
    match.refresh_from_db()
    assert match.status == "CONTACT_SHARED"
    for c in (ali_c, sara_c):
        body = c.get(reverse("match-detail", args=[match.pk])).content
        assert b"ali@example.com" in body and b"sara@example.com" in body
    assert eve_c.get(reverse("match-detail", args=[match.pk])).status_code == 404

    # Only the finder sees the handover action.
    assert b"Mark item handed over" in sara_c.get(
        reverse("match-detail", args=[match.pk])).content
    assert b"Mark item handed over" not in ali_c.get(
        reverse("match-detail", args=[match.pk])).content
    sara_c.post(reverse("match-handover", args=[match.pk]))
    match.refresh_from_db()
    assert match.status == "HANDOVER_PENDING"

    sara_c.post(reverse("match-confirm", args=[match.pk]))
    match.refresh_from_db()
    assert match.status == "HANDOVER_PENDING"
    ali_c.post(reverse("match-confirm", args=[match.pk]))
    match.refresh_from_db()
    assert match.status == "COMPLETED"
    assert set(Report.objects.values_list("status", flat=True)) == {"RESOLVED"}
    assert Notification.objects.filter(
        recipient=sara, notification_type="RECOVERY_COMPLETED"
    ).exists()

    # Notifications page + read actions.
    assert ali_c.get(reverse("notification-list")).status_code == 200
    ali_c.post(reverse("notification-read-all"))
    assert not Notification.objects.filter(recipient=ali, is_read=False).exists()
    other = Notification.objects.filter(recipient=sara).first()
    resp = ali_c.post(reverse("notification-read", args=[other.pk]))
    assert resp.status_code == 404
    dash = sara_c.get(reverse("dashboard"))
    assert dash.status_code == 200
    assert dash.context["stats"]["completed"] == 1


def test_admin_clears_high_risk_report_and_retries(client):
    from django.contrib.admin.sites import site
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.test import RequestFactory

    from reports.admin import ReportAdmin

    owner = make_user("ali")
    finder = make_user("sara")
    make_report(owner, "LOST")
    found = make_report(
        finder, "FOUND", fraud_score=70, fraud_level="HIGH",
        fraud_reviewed=False,
    )
    assert Match.objects.count() == 0
    admin_user = User.objects.create_superuser("root", "r@example.com", PASSWORD)
    request = RequestFactory().post("/admin/")
    request.user = admin_user
    request.session = {}
    request._messages = FallbackStorage(request)
    model_admin = ReportAdmin(Report, site)
    model_admin.clear_high_risk_and_retry(
        request, Report.objects.filter(pk=found.pk)
    )
    found.refresh_from_db()
    assert found.fraud_reviewed is True
    assert Match.objects.count() == 1


def test_admin_clears_high_risk_claim():
    from django.contrib.admin.sites import site
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.test import RequestFactory

    from reports.admin import MatchAdmin

    owner = make_user("ali")
    finder = make_user("sara")
    lost = make_report(owner, "LOST")
    found = make_report(finder, "FOUND")
    match = Match.objects.create(
        lost_report=lost, found_report=found, score=90,
        match_level="STRONG", claim_fraud_level="HIGH",
        claim_fraud_score=70,
    )
    admin_user = User.objects.create_superuser("root", "r@example.com", PASSWORD)
    request = RequestFactory().post("/admin/")
    request.user = admin_user
    request.session = {}
    request._messages = FallbackStorage(request)
    MatchAdmin(Match, site).clear_high_risk_claims(
        request, Match.objects.filter(pk=match.pk)
    )
    match.refresh_from_db()
    assert match.claim_fraud_reviewed is True


def test_admin_site_requires_staff(client):
    assert client.get("/admin/").status_code == 302
    _login(client, make_user("plain"))
    assert client.get("/admin/", follow=False).status_code == 302
