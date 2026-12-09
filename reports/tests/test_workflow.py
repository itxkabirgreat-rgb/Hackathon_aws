"""Recovery workflow state machine tests, including the full
Ali/Sara smartphone acceptance scenario."""

import pytest

from reports.models import Match, Notification, Report
from reports.services import matching, workflow
from reports.services.workflow import WorkflowError
from reports.tests import helpers as h


def build_matched_pair():
    """Return (match, owner, finder) for a fresh SUGGESTED match."""
    owner = h.make_user("ali")
    finder = h.make_user("sara")
    h.make_report(owner, "LOST")
    found = h.make_report(finder, "FOUND")
    matches = matching.generate_matches_for_report(found)
    assert len(matches) == 1
    return matches[0], owner, finder


@pytest.mark.django_db
class TestDecline:
    def test_owner_can_decline(self):
        match, owner, _finder = build_matched_pair()
        workflow.decline_match(match, owner)
        match.refresh_from_db()
        assert match.status == Match.STATUS_REJECTED_BY_OWNER
        assert match.lost_report.status == Report.STATUS_OPEN
        assert match.found_report.status == Report.STATUS_OPEN

    def test_finder_cannot_decline(self):
        match, _owner, finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.decline_match(match, finder)

    def test_cannot_decline_claimed_match(self):
        match, owner, _ = build_matched_pair()
        workflow.claim_match(match, owner, "It has a space sticker.")
        with pytest.raises(WorkflowError):
            workflow.decline_match(match, owner)


@pytest.mark.django_db
class TestClaim:
    def test_lost_owner_can_claim(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a space sticker.")
        match.refresh_from_db()
        assert match.status == Match.STATUS_CLAIM_REQUESTED
        assert match.claim_answer == "The case has a space sticker."
        assert match.claim_requested_at is not None
        assert match.lost_report.status == Report.STATUS_CLAIM_PENDING
        assert match.found_report.status == Report.STATUS_CLAIM_PENDING
        assert Notification.objects.filter(
            recipient=finder, notification_type="CLAIM_REQUESTED"
        ).count() == 1

    def test_finder_cannot_claim(self):
        match, _owner, finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.claim_match(match, finder, "answer text")

    def test_unrelated_user_cannot_claim(self):
        match, _owner, _finder = build_matched_pair()
        outsider = h.make_user("outsider")
        with pytest.raises(WorkflowError):
            workflow.claim_match(match, outsider, "answer text")

    def test_claim_requires_answer(self):
        match, owner, _ = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.claim_match(match, owner, "  ")

    def test_second_active_claim_blocked(self):
        owner = h.make_user("multi")
        finder_a = h.make_user("fa")
        finder_b = h.make_user("fb")
        h.make_report(owner, "LOST")
        found_a = h.make_report(finder_a, "FOUND")
        found_b = h.make_report(finder_b, "FOUND")
        match_a = matching.generate_matches_for_report(found_a)[0]
        match_b = matching.generate_matches_for_report(found_b)[0]
        workflow.claim_match(match_a, owner, "First claim answer.")
        with pytest.raises(WorkflowError) as exc:
            workflow.claim_match(match_b, owner, "Second claim answer.")
        assert match_b.status == Match.STATUS_SUGGESTED
        assert "claim" in str(exc.value) or "OPEN" in str(exc.value)

    def test_claim_on_non_suggested_fails(self):
        match, owner, _ = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        with pytest.raises(WorkflowError):
            workflow.claim_match(match, owner, "Again.")


@pytest.mark.django_db
class TestRespond:
    def test_finder_accepts(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        match.refresh_from_db()
        assert match.status == Match.STATUS_APPROVED
        assert match.lost_report.status == Report.STATUS_CLAIM_PENDING
        assert Notification.objects.filter(
            recipient=owner, notification_type="CLAIM_ACCEPTED"
        ).count() == 1

    def test_finder_rejects(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "A wrong answer.")
        workflow.respond_to_claim(match, finder, "reject")
        match.refresh_from_db()
        assert match.status == Match.STATUS_REJECTED_BY_FINDER
        assert match.lost_report.status == Report.STATUS_OPEN
        assert match.found_report.status == Report.STATUS_OPEN
        assert Notification.objects.filter(
            recipient=owner, notification_type="CLAIM_REJECTED"
        ).count() == 1

    def test_owner_cannot_respond(self):
        match, owner, _finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        with pytest.raises(WorkflowError):
            workflow.respond_to_claim(match, owner, "accept")

    def test_invalid_decision(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        with pytest.raises(WorkflowError):
            workflow.respond_to_claim(match, finder, "maybe")

    def test_respond_without_claim_fails(self):
        match, _owner, finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.respond_to_claim(match, finder, "accept")


@pytest.mark.django_db
class TestConsentAndContacts:
    def _approved(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        return match, owner, finder

    def test_contacts_hidden_before_both_consents(self):
        match, owner, finder = self._approved()
        with pytest.raises(WorkflowError):
            workflow.get_shared_contacts(match, owner)
        workflow.give_contact_consent(match, owner, True, "email me")
        with pytest.raises(WorkflowError):
            workflow.get_shared_contacts(match, finder)

    def test_contacts_visible_after_both_consents(self):
        match, owner, finder = self._approved()
        workflow.give_contact_consent(match, owner, True, "Ali's note")
        workflow.give_contact_consent(match, finder, True, "Sara's note")
        match.refresh_from_db()
        assert match.status == Match.STATUS_CONTACT_SHARED
        for user in (owner, finder):
            contacts = workflow.get_shared_contacts(match, user)
            assert contacts["owner"]["email"] == "ali@example.com"
            assert contacts["finder"]["email"] == "sara@example.com"
            assert contacts["owner"]["contact_note"] == "Ali's note"
        assert Notification.objects.filter(
            notification_type="CONTACT_SHARED"
        ).count() == 2

    def test_unrelated_user_cannot_see_contacts(self):
        match, owner, finder = self._approved()
        workflow.give_contact_consent(match, owner, True, "")
        workflow.give_contact_consent(match, finder, True, "")
        outsider = h.make_user("eavesdrop")
        with pytest.raises(WorkflowError):
            workflow.get_shared_contacts(match, outsider)

    def test_unrelated_user_cannot_consent(self):
        match, _owner, _finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.give_contact_consent(
                match, h.make_user("stranger"), True, ""
            )

    def test_consent_requires_accepted_claim(self):
        match, owner, _finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.give_contact_consent(match, owner, True, "")

    def test_double_consent_rejected(self):
        match, owner, finder = self._approved()
        workflow.give_contact_consent(match, owner, True, "")
        with pytest.raises(WorkflowError):
            workflow.give_contact_consent(match, owner, True, "")


@pytest.mark.django_db
class TestHandoverAndReceipt:
    def _contact_shared(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        workflow.give_contact_consent(match, owner, True, "")
        workflow.give_contact_consent(match, finder, True, "")
        return match, owner, finder

    def test_finder_marks_handover(self):
        match, owner, finder = self._contact_shared()
        workflow.mark_handover(match, finder)
        match.refresh_from_db()
        assert match.status == Match.STATUS_HANDOVER_PENDING
        assert match.finder_handed_over_at is not None
        assert match.owner_received_at is None
        assert match.lost_report.status == Report.STATUS_CLAIM_PENDING
        assert Notification.objects.filter(
            recipient=owner, notification_type="HANDOVER_MARKED"
        ).count() == 1

    def test_owner_cannot_mark_handover(self):
        match, owner, _finder = self._contact_shared()
        with pytest.raises(WorkflowError):
            workflow.mark_handover(match, owner)

    def test_handover_requires_contact_shared(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        with pytest.raises(WorkflowError):
            workflow.mark_handover(match, finder)

    def test_owner_confirms_receipt(self):
        match, owner, finder = self._contact_shared()
        workflow.mark_handover(match, finder)
        workflow.confirm_receipt(match, owner)
        match.refresh_from_db()
        assert match.status == Match.STATUS_COMPLETED
        assert match.owner_received_at is not None
        assert match.lost_report.status == Report.STATUS_RESOLVED
        assert match.found_report.status == Report.STATUS_RESOLVED
        assert Notification.objects.filter(
            recipient=finder, notification_type="RECOVERY_COMPLETED"
        ).count() == 1

    def test_unrelated_user_cannot_confirm_receipt(self):
        match, owner, finder = self._contact_shared()
        workflow.mark_handover(match, finder)
        with pytest.raises(WorkflowError):
            workflow.confirm_receipt(match, h.make_user("nobody"))

    def test_finder_cannot_confirm_receipt(self):
        match, owner, finder = self._contact_shared()
        workflow.mark_handover(match, finder)
        with pytest.raises(WorkflowError):
            workflow.confirm_receipt(match, finder)

    def test_receipt_requires_handover(self):
        match, owner, finder = self._contact_shared()
        with pytest.raises(WorkflowError):
            workflow.confirm_receipt(match, owner)

    def test_other_suggested_matches_cancelled_on_completion(self):
        owner = h.make_user("final")
        finder = h.make_user("finalf")
        finder2 = h.make_user("finalf2")
        h.make_report(owner, "LOST")
        found_a = h.make_report(finder, "FOUND")
        found_b = h.make_report(
            finder2, "FOUND",
            title="Found black Samsung phone",
            description="Found a black Samsung Galaxy phone in the "
                        "central library. Cracked screen.",
            brand_model="Samsung Galaxy S21",
            color="black",
            distinctive_features="Cracked screen",
        )
        match_a = matching.generate_matches_for_report(found_a)[0]
        match_b = matching.generate_matches_for_report(found_b)[0]
        assert match_b.status == Match.STATUS_SUGGESTED

        workflow.claim_match(match_a, owner, "It has a space sticker.")
        workflow.respond_to_claim(match_a, finder, "accept")
        workflow.give_contact_consent(match_a, owner, True, "")
        workflow.give_contact_consent(match_a, finder, True, "")
        workflow.mark_handover(match_a, finder)
        workflow.confirm_receipt(match_a, owner)

        match_b.refresh_from_db()
        assert match_b.status == Match.STATUS_CANCELLED
        assert match_a.status == Match.STATUS_COMPLETED
        lost_report = match_a.lost_report
        lost_report.refresh_from_db()
        assert lost_report.status == Report.STATUS_RESOLVED


@pytest.mark.django_db
class TestCancel:
    def _claimed(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        return match, owner, finder

    def test_participant_can_cancel(self):
        match, owner, finder = self._claimed()
        workflow.cancel_match(match, owner)
        match.refresh_from_db()
        assert match.status == Match.STATUS_CANCELLED
        assert match.lost_report.status == Report.STATUS_OPEN
        assert match.found_report.status == Report.STATUS_OPEN
        assert Notification.objects.filter(
            recipient=finder, notification_type="CLAIM_CANCELLED"
        ).count() == 1

    def test_cancel_allowed_from_contact_shared(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        workflow.give_contact_consent(match, owner, True, "")
        workflow.give_contact_consent(match, finder, True, "")
        workflow.cancel_match(match, finder)
        match.refresh_from_db()
        assert match.status == Match.STATUS_CANCELLED

    def test_cancel_not_allowed_after_handover(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "The case has a sticker.")
        workflow.respond_to_claim(match, finder, "accept")
        workflow.give_contact_consent(match, owner, True, "")
        workflow.give_contact_consent(match, finder, True, "")
        workflow.mark_handover(match, finder)
        with pytest.raises(WorkflowError):
            workflow.cancel_match(match, owner)

    def test_outsider_cannot_cancel(self):
        match, _owner, _finder = self._claimed()
        with pytest.raises(WorkflowError):
            workflow.cancel_match(match, h.make_user("random"))

    def test_cancel_suggested_fails(self):
        match, _owner, _finder = build_matched_pair()
        with pytest.raises(WorkflowError):
            workflow.cancel_match(match, _owner)


@pytest.mark.django_db
class TestAliSaraFullRecovery:
    """The headline acceptance scenario, end to end."""

    def test_ali_sara_full_recovery(self, tmp_path):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        # Two brand new accounts (10-minute rule only adds LOW risk).
        ali = h.make_user("ali", joined_minutes_ago=30)
        sara = h.make_user("sara", joined_minutes_ago=30)

        # Ali files the LOST report for the black Samsung, with a photo
        # taken when the phone was new.
        def photo_bytes(color, size=(240, 320)):
            buffer = BytesIO()
            image = Image.new("RGB", size, color)
            for x in range(size[0] * 4 // 10, size[0] * 6 // 10):
                for y in range(size[1] * 4 // 10, size[1] * 6 // 10):
                    image.putpixel((x, y), (0, 0, 255))
            image.save(buffer, format="JPEG")
            return buffer.getvalue()

        lost_report = h.make_report(
            ali,
            "LOST",
            title="Lost black Samsung Galaxy in the library",
            description=(
                "I lost my black Samsung Galaxy smartphone in the central "
                "library on the third floor. It has a cracked screen and "
                "a blue protective case with a space sticker."
            ),
            event_datetime=h.hours_ago(48),
        )
        lost_upload = SimpleUploadedFile(
            "lost_phone.jpg",
            photo_bytes((25, 25, 25)),
            content_type="image/jpeg",
        )
        lost_result = workflow.process_new_report(
            lost_report, image_file=lost_upload
        )
        lost_report = lost_result["report"]
        assert lost_result["fraud_level"] == "LOW"
        assert lost_report.image_hash
        assert lost_report.status == Report.STATUS_OPEN

        found_report = h.make_report(
            sara,
            "FOUND",
            title="Found black Samsung Galaxy in the library",
            description=(
                "Found a black Samsung Galaxy smartphone in the central "
                "library on the third floor. It has a cracked screen and "
                "a blue protective case."
            ),
            event_datetime=h.hours_ago(24),
            verification_question=(
                "What sticker is on the back of the phone case?"
            ),
        )
        upload = SimpleUploadedFile(
            "found_phone.jpg", photo_bytes((30, 30, 30)), content_type="image/jpeg"
        )
        result = workflow.process_new_report(found_report, image_file=upload)
        found_report = result["report"]
        assert result["fraud_level"] == "LOW"
        assert found_report.image_hash
        assert found_report.image_hist and len(found_report.image_hist) == 24

        # Immediate matching: a real Match with a real score.
        matches = result["matches"]
        assert len(matches) == 1
        match = matches[0]
        assert match.lost_report == lost_report
        assert float(match.score) >= 55
        assert match.status == Match.STATUS_SUGGESTED
        assert match.matching_reasons
        assert match.attribute_scores["photo"] is not None

        # Ali is notified and can see the verification question.
        assert Notification.objects.filter(
            recipient=ali,
            match=match,
            notification_type="MATCH_FOUND",
        ).count() == 1
        assert match.found_report.verification_question

        # Ali answers Sara's private verification question.
        workflow.claim_match(
            match, ali, "It is a rocket space sticker, slightly peeled."
        )
        match.refresh_from_db()
        assert match.status == Match.STATUS_CLAIM_REQUESTED
        assert Notification.objects.filter(
            recipient=sara, notification_type="CLAIM_REQUESTED"
        ).count() == 1

        # Sara reviews the answer and accepts.
        workflow.respond_to_claim(match, sara, "accept")
        match.refresh_from_db()
        assert match.status == Match.STATUS_APPROVED

        # Mutual contact consent.
        workflow.give_contact_consent(match, ali, True, "Reachable at noon.")
        workflow.give_contact_consent(match, sara, True, "Library front desk.")
        match.refresh_from_db()
        assert match.status == Match.STATUS_CONTACT_SHARED

        contacts_ali = workflow.get_shared_contacts(match, ali)
        contacts_sara = workflow.get_shared_contacts(match, sara)
        assert contacts_ali == contacts_sara
        assert contacts_ali["finder"]["email"] == "sara@example.com"
        assert contacts_ali["owner"]["email"] == "ali@example.com"
        assert contacts_ali["finder"]["contact_note"] == "Library front desk."
        outsider = h.make_user("mallory")
        with pytest.raises(WorkflowError):
            workflow.get_shared_contacts(match, outsider)

        # Physical handover.
        workflow.mark_handover(match, sara)
        match.refresh_from_db()
        assert match.status == Match.STATUS_HANDOVER_PENDING

        # Owner receipt confirmation: recovery completed.
        workflow.confirm_receipt(match, ali)
        match.refresh_from_db()
        assert match.status == Match.STATUS_COMPLETED
        lost_report.refresh_from_db()
        found_report.refresh_from_db()
        assert lost_report.status == Report.STATUS_RESOLVED
        assert found_report.status == Report.STATUS_RESOLVED
        assert Notification.objects.filter(
            recipient=sara, notification_type="RECOVERY_COMPLETED"
        ).count() == 1

        # No duplicate matches exist for the pair.
        matching.generate_matches_for_report(lost_report)
        matching.generate_matches_for_report(found_report)
        assert Match.objects.filter(
            lost_report=lost_report, found_report=found_report
        ).count() == 1


@pytest.mark.django_db
class TestReviewFixes:
    def test_matching_failure_is_reported(self, monkeypatch):
        owner = h.make_user("ali")
        h.make_report(owner, "LOST")
        found = h.make_report(h.make_user("sara"), "FOUND")

        def boom(report):
            raise RuntimeError("db down")

        monkeypatch.setattr(matching, "_generate", boom)
        with pytest.raises(RuntimeError):
            matching.generate_matches_for_report(found)
        result = workflow.process_new_report(found)
        assert result["matching_failed"] is True
        assert result["matches"] == []
        found.refresh_from_db()  # report is kept
        assert found.pk

    def test_claim_exclusivity_rechecked_inside_transaction(
        self, monkeypatch
    ):
        from reports.services import fraud

        owner = h.make_user("ali")
        lost = h.make_report(owner, "LOST")
        found_a = h.make_report(h.make_user("sara"), "FOUND")
        found_b = h.make_report(h.make_user("omar"), "FOUND")
        match_a = matching.generate_matches_for_report(found_a)[0]
        match_b = matching.generate_matches_for_report(found_b)[0]
        stale_b = Match.objects.get(pk=match_b.pk)
        real = fraud.evaluate_claim_fraud

        fired = []

        def racing(user, match, answer):
            # A competing claim lands after the early checks passed.
            if fired:
                return real(user, match, answer)
            fired.append(1)
            workflow.claim_match(
                Match.objects.get(pk=match_a.pk), owner, "A space sticker"
            )
            return real(user, match, answer)

        monkeypatch.setattr(fraud, "evaluate_claim_fraud", racing)
        with pytest.raises(WorkflowError):
            workflow.claim_match(stale_b, owner, "A different answer here")
        match_b.refresh_from_db()
        assert match_b.status == Match.STATUS_SUGGESTED
        lost.refresh_from_db()
        assert lost.status == Report.STATUS_CLAIM_PENDING

    def test_repeated_consent_notification_is_refreshed(self):
        match, owner, finder = build_matched_pair()
        workflow.claim_match(match, owner, "A space sticker")
        workflow.respond_to_claim(match, finder, "accept")
        workflow.give_contact_consent(match, owner, False)
        note = Notification.objects.get(
            recipient=finder, notification_type="CONTACT_CONSENT_RECEIVED"
        )
        note.is_read = True
        note.save()
        match.refresh_from_db()
        match.owner_contact_consent = False
        workflow.give_contact_consent(match, owner, True)
        note.refresh_from_db()
        assert note.is_read is False
        assert "agreed" in note.message

    def test_raw_upload_not_stored(self, settings):
        import io
        import os

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (40, 40), (10, 200, 10)).save(buf, "PNG")
        upload = SimpleUploadedFile(
            "orig_upload.png", buf.getvalue(), content_type="image/png"
        )
        user = h.make_user("ali")
        report = Report(
            reporter=user, report_type="LOST", title="t" * 10,
            description="d" * 50, category="ELECTRONICS",
            event_datetime=h.hours_ago(5), image=upload,
        )
        workflow.process_new_report(report, upload)
        files = [
            f for _r, _d, fs in os.walk(settings.MEDIA_ROOT) for f in fs
        ]
        assert len(files) == 1
        assert "orig_upload" not in files[0]
