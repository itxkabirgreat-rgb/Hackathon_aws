"""API permission and walkthrough tests."""

import io

import pytest
from PIL import Image
from rest_framework.test import APIClient

from reports.models import Match, Notification, Report
from reports.services import matching
from reports.tests import helpers as h


def client_for(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def pair():
    owner = h.make_user("ali")
    finder = h.make_user("sara")
    lost = h.make_report(owner, "LOST")
    found = h.make_report(finder, "FOUND")
    matching.generate_matches_for_report(found)
    match = Match.objects.get(lost_report=lost, found_report=found)
    return match, owner, finder


def action(user, match, name, data=None, method="post"):
    client = client_for(user)
    url = f"/api/matches/{match.pk}/{name}/"
    return getattr(client, method)(url, data or {}, format="json")


@pytest.mark.django_db
class TestAuth:
    def test_register_login_logout(self):
        client = APIClient()
        resp = client.post("/api/auth/register/", {
            "username": "newbie", "email": "New@Example.com",
            "password": "Tr1cky-Pass-99",
        }, format="json")
        assert resp.status_code == 201
        assert resp.data["token"]
        assert "password" not in resp.data["user"]
        dup = client.post("/api/auth/register/", {
            "username": "other", "email": "new@example.com",
            "password": "Tr1cky-Pass-99",
        }, format="json")
        assert dup.status_code == 400
        weak = client.post("/api/auth/register/", {
            "username": "weak", "email": "w@example.com",
            "password": "123",
        }, format="json")
        assert weak.status_code == 400
        login = client.post("/api/auth/login/", {
            "username": "newbie", "password": "Tr1cky-Pass-99",
        }, format="json")
        assert login.status_code == 200
        client.credentials(HTTP_AUTHORIZATION=f"Token {login.data['token']}")
        assert client.post("/api/auth/logout/").status_code == 204
        assert client.get("/api/reports/").status_code in (401, 403)

    def test_anonymous_blocked(self):
        assert APIClient().get("/api/reports/").status_code in (401, 403)
        assert APIClient().get("/api/matches/").status_code in (401, 403)


@pytest.mark.django_db
class TestReports:
    def test_reporter_only_sees_own(self, pair):
        _match, owner, finder = pair
        resp = client_for(owner).get("/api/reports/")
        assert {r["report_type"] for r in resp.data} == {"LOST"}
        other_id = Report.objects.get(reporter=finder).pk
        assert client_for(owner).get(
            f"/api/reports/{other_id}/").status_code == 403

    def test_staff_can_view_report(self, pair):
        _match, _owner, finder = pair
        staff = h.make_user("boss")
        staff.is_staff = True
        staff.save()
        rid = Report.objects.get(reporter=finder).pk
        assert client_for(staff).get(f"/api/reports/{rid}/").status_code == 200

    def test_create_report_via_api_runs_matching(self):
        owner = h.make_user("ali")
        finder = h.make_user("sara")
        h.make_report(owner, "LOST")
        payload = {
            "report_type": "FOUND",
            "title": "Found black Samsung Galaxy smartphone",
            "description": (
                "Found a black Samsung Galaxy smartphone in the central "
                "library on the third floor with a cracked screen."
            ),
            "category": "ELECTRONICS",
            "brand_model": "Samsung Galaxy S21",
            "color": "black",
            "location": "Central library, third floor",
            "event_datetime": h.hours_ago(24).isoformat(),
            "verification_question": "What sticker is on the case?",
            "status": "RESOLVED",
            "fraud_level": "LOW",
        }
        resp = client_for(finder).post("/api/reports/", payload, format="json")
        assert resp.status_code == 201, resp.data
        # SUGGESTED matches are hidden from the finder.
        assert resp.data["suggestions"] == []
        assert Match.objects.filter(status=Match.STATUS_SUGGESTED).count() == 1
        report = Report.objects.get(pk=resp.data["report"]["id"])
        assert report.reporter == finder
        assert report.status == Report.STATUS_OPEN  # status not writable

    def test_create_lost_report_returns_suggestions_to_owner(self):
        owner = h.make_user("ali")
        finder = h.make_user("sara")
        h.make_report(finder, "FOUND")
        payload = {
            "report_type": "LOST",
            "title": "Lost black Samsung Galaxy smartphone",
            "description": (
                "I lost my black Samsung Galaxy smartphone in the central "
                "library on the third floor. It has a cracked screen."
            ),
            "category": "ELECTRONICS",
            "brand_model": "Samsung Galaxy S21",
            "color": "black",
            "location": "Central library, third floor",
            "event_datetime": h.hours_ago(48).isoformat(),
        }
        resp = client_for(owner).post("/api/reports/", payload, format="json")
        assert resp.status_code == 201, resp.data
        assert len(resp.data["suggestions"]) == 1

    def test_staff_match_view_has_no_contact_notes(self, pair):
        match, owner, finder = pair
        match.owner_contact_note = "0300-1111111"
        match.finder_contact_note = "0300-2222222"
        match.save()
        staff = h.make_user("boss")
        staff.is_staff = True
        staff.save()
        data = client_for(staff).get(f"/api/matches/{match.pk}/").data
        assert "owner_contact_note" not in data
        assert "finder_contact_note" not in data
        assert "owner_contact_consent" in data

    def test_found_requires_question_and_no_future(self):
        user = h.make_user("sara")
        base = {
            "report_type": "FOUND", "title": "t", "description": "d",
            "category": "KEYS", "location": "x",
            "event_datetime": h.hours_ago(1).isoformat(),
        }
        resp = client_for(user).post("/api/reports/", base, format="json")
        assert resp.status_code == 400
        assert "verification_question" in resp.data
        future = dict(base, report_type="LOST",
                      event_datetime="2999-01-01T00:00:00Z")
        resp = client_for(user).post("/api/reports/", future, format="json")
        assert resp.status_code == 400

    def test_multipart_with_image_and_bad_image(self):
        user = h.make_user("sara")
        buf = io.BytesIO()
        Image.new("RGB", (40, 40), "red").save(buf, "PNG")
        buf.name = "p.png"
        buf.seek(0)
        data = {
            "report_type": "LOST", "title": "Red thing",
            "description": "a red thing", "category": "OTHER",
            "location": "lib",
            "event_datetime": h.hours_ago(2).isoformat(), "image": buf,
        }
        resp = client_for(user).post("/api/reports/", data, format="multipart")
        assert resp.status_code == 201, resp.data
        assert Report.objects.get(pk=resp.data["report"]["id"]).image_hash
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad = dict(data, image=SimpleUploadedFile("x.png", b"not an image"))
        resp = client_for(user).post("/api/reports/", bad, format="multipart")
        assert resp.status_code == 400


@pytest.mark.django_db
class TestMatchPermissions:
    def test_list_visibility(self, pair):
        match, owner, finder = pair
        assert len(client_for(owner).get("/api/matches/").data) == 1
        assert client_for(finder).get("/api/matches/").data == []
        assert client_for(finder).get(
            f"/api/matches/{match.pk}/").status_code == 404
        action(owner, match, "claim", {"answer": "A space sticker"})
        assert len(client_for(finder).get("/api/matches/").data) == 1

    def test_unrelated_user_blocked(self, pair):
        match, owner, finder = pair
        stranger = h.make_user("eve")
        assert client_for(stranger).get(
            f"/api/matches/{match.pk}/").status_code == 403
        assert client_for(stranger).get("/api/matches/").data == []
        assert action(stranger, match, "claim", {"answer": "guess"}
                      ).status_code == 403
        assert action(stranger, match, "contact-consent",
                      {"consent": True}).status_code == 403
        assert action(stranger, match, "handover/confirm"
                      ).status_code == 403
        assert action(stranger, match, "contacts", method="get"
                      ).status_code == 403

    def test_finder_cannot_claim_owner_cannot_respond(self, pair):
        match, owner, finder = pair
        assert action(finder, match, "claim", {"answer": "mine"}
                      ).status_code == 403
        action(owner, match, "claim", {"answer": "A space sticker"})
        resp = action(owner, match, "respond", {"decision": "accept"})
        assert resp.status_code == 403
        match.refresh_from_db()
        assert match.status == Match.STATUS_CLAIM_REQUESTED

    def test_finder_sees_answer_owner_view_has_question(self, pair):
        match, owner, finder = pair
        owner_view = client_for(owner).get(f"/api/matches/{match.pk}/").data
        assert owner_view["verification_question"]
        assert "owner_contact_note" not in owner_view
        action(owner, match, "claim", {"answer": "A space sticker"})
        finder_view = client_for(finder).get(f"/api/matches/{match.pk}/").data
        assert finder_view["claim_answer"] == "A space sticker"

    def test_staff_can_view(self, pair):
        match, _o, _f = pair
        staff = h.make_user("boss")
        staff.is_staff = True
        staff.save()
        resp = client_for(staff).get(f"/api/matches/{match.pk}/")
        assert resp.status_code == 200
        assert "claim_fraud_level" in resp.data

    def test_no_arbitrary_match_creation_or_edit(self, pair):
        match, owner, _f = pair
        client = client_for(owner)
        assert client.post("/api/matches/", {}, format="json"
                           ).status_code == 405
        assert client.patch(f"/api/matches/{match.pk}/",
                            {"score": 100, "status": "COMPLETED"},
                            format="json").status_code == 405
        match.refresh_from_db()
        assert match.status == Match.STATUS_SUGGESTED

    def test_report_status_not_modifiable(self, pair):
        _m, owner, _f = pair
        rid = Report.objects.get(reporter=owner).pk
        resp = client_for(owner).patch(
            f"/api/reports/{rid}/", {"status": "RESOLVED"}, format="json")
        assert resp.status_code == 405

    def test_contacts_hidden_until_mutual_consent(self, pair):
        match, owner, finder = pair
        action(owner, match, "claim", {"answer": "A space sticker"})
        action(finder, match, "respond", {"decision": "accept"})
        assert action(owner, match, "contacts", method="get"
                      ).status_code == 400
        action(owner, match, "contact-consent",
               {"consent": True, "contact_note": "WhatsApp"})
        assert action(owner, match, "contacts", method="get"
                      ).status_code == 400
        action(finder, match, "contact-consent", {"consent": True})
        resp = action(owner, match, "contacts", method="get")
        assert resp.status_code == 200
        assert resp.data["finder"]["email"] == finder.email


@pytest.mark.django_db
class TestNotificationPermissions:
    def test_only_own_notifications(self, pair):
        match, owner, finder = pair
        assert len(client_for(owner).get("/api/notifications/").data) == 1
        assert client_for(finder).get("/api/notifications/").data == []
        note = Notification.objects.get(recipient=owner)
        assert client_for(finder).post(
            f"/api/notifications/{note.pk}/read/").status_code == 403
        assert client_for(owner).post(
            f"/api/notifications/{note.pk}/read/").status_code == 200
        note.refresh_from_db()
        assert note.is_read

    def test_read_all(self, pair):
        _m, owner, _f = pair
        resp = client_for(owner).post("/api/notifications/read-all/")
        assert resp.data["marked_read"] == 1


@pytest.mark.django_db
def test_full_api_walkthrough(pair):
    match, owner, finder = pair
    assert action(owner, match, "claim", {"answer": "Space sticker"}
                  ).data["status"] == "CLAIM_REQUESTED"
    assert action(finder, match, "respond", {"decision": "accept"}
                  ).data["status"] == "APPROVED"
    action(owner, match, "contact-consent", {"consent": True})
    assert action(finder, match, "contact-consent", {"consent": True}
                  ).data["status"] == "CONTACT_SHARED"
    assert action(finder, match, "handover/mark"
                  ).data["status"] == "HANDOVER_PENDING"
    assert action(owner, match, "handover/confirm"
                  ).data["status"] == "COMPLETED"
    assert Report.objects.filter(status="RESOLVED").count() == 2
    assert Notification.objects.filter(
        recipient=finder, notification_type="RECOVERY_COMPLETED").exists()


@pytest.mark.django_db
def test_schema_and_docs_render():
    client = APIClient()
    assert client.get("/api/schema/").status_code == 200
    assert client.get("/api/docs/").status_code == 200
    assert client.get("/api/redoc/").status_code == 200
