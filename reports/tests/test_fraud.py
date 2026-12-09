"""Fraud detection rule tests."""

import pytest

from reports.models import Match, Report
from reports.services import fraud, matching
from reports.tests import helpers as h


@pytest.mark.django_db
class TestReportFraudRules:
    def test_cross_user_same_photo(self):
        user_a = h.make_user("usera")
        other = h.make_user("userb")
        # A saved LOST report by another user with a near-identical photo.
        h.make_report(other, "LOST", **h.identical_photo_fields())
        # Current report: different user, same type, hamming 0.
        report = h.make_report(
            user_a, "LOST",
            description="A totally different description about my phone.",
            **h.identical_photo_fields(),
        )
        score, level, reasons = fraud.evaluate_report_fraud(report)
        assert score == 50
        assert level == "MEDIUM"
        assert any("different user" in r for r in reasons)

    def test_lost_vs_found_photo_not_flagged(self):
        # The same photo across LOST and FOUND must NOT trigger rule 1.
        other = h.make_user("other")
        h.make_report(other, "LOST", **h.identical_photo_fields())
        user = h.make_user("user")
        report = h.make_report(
            user, "FOUND",
            description="A totally different description about a phone.",
            **h.identical_photo_fields(),
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert not any("different user" in r for r in reasons)
        assert score < 60

    def test_own_photo_reuse(self):
        user = h.make_user("reuse")
        hash_a = h.identical_photo_fields()["image_hash"]
        hash_b = "9f8e7d6c5b4a3921"  # 1 bit different
        h.make_report(user, "LOST", image_hash=hash_a,
                      description="First report description.")
        h.make_report(user, "LOST", image_hash=hash_b,
                      description="Second report description.")
        report = h.make_report(
            user, "LOST", image_hash=hash_a,
            description="Third report about a lost phone.",
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("reused" in r for r in reasons)
        # Rule 2 alone: +40 -> MEDIUM
        assert score == 40
        assert _level == "MEDIUM"

    def test_contact_bait_url(self):
        user = h.make_user("baiturl")
        report = h.make_report(
            user, "LOST",
            description="I lost my phone, see https://example.com/reward "
                        "for details.",
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("contact bait" in r.lower() for r in reasons)
        assert score >= 25

    def test_contact_bait_phone(self):
        user = h.make_user("baitphone")
        report = h.make_report(
            user, "LOST",
            description="I lost my wallet. Call me at 555-123-4567 "
                        "anytime.",
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("contact bait" in r.lower() for r in reasons)
        assert score >= 25

    def test_contact_bait_messenger(self):
        user = h.make_user("baitmsg")
        report = h.make_report(
            user, "LOST",
            description="Found near the bus stop, message me on "
                        "WhatsApp if it is yours.",
            )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("contact bait" in r.lower() for r in reasons)

    def test_no_false_positive_on_normal_description(self):
        user = h.make_user("normal")
        report = h.make_report(user, "LOST")
        score, level, reasons = fraud.evaluate_report_fraud(report)
        assert score == 0
        assert level == "LOW"
        assert reasons == []

    def test_report_burst(self):
        user = h.make_user("bursty")
        for i in range(4):
            h.make_report(
                user, "LOST",
                title=f"Lost item {i}",
                description=f"Description number {i} of my lost item.",
                image_hash="",
            )
        report = h.make_report(
            user, "LOST",
            title="Lost item 4",
            description="The fifth report within the hour about a "
                        "different object.",
            image_hash="",
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("reporting rate" in r for r in reasons)
        assert score >= 30

    def test_near_duplicate_description(self):
        user = h.make_user("dupdesc")
        h.make_report(
            user, "LOST",
            description="I lost my black Samsung phone in the library "
                        "yesterday evening.",
        )
        report = h.make_report(
            user, "LOST",
            description="I lost my black Samsung phone in the library "
                        "yesterday evening.",
        )
        score, _level, reasons = fraud.evaluate_report_fraud(report)
        assert any("identical to an earlier report" in r for r in reasons)
        assert score >= 20

    def test_brand_new_account(self):
        user = h.make_user("fresh", joined_minutes_ago=5)
        report = h.make_report(user, "LOST")
        score, level, reasons = fraud.evaluate_report_fraud(report)
        assert any("10 minutes" in r for r in reasons)
        assert score >= 10

    def test_scores_capped_at_100(self):
        user = h.make_user("capped", joined_minutes_ago=5)
        for i in range(4):
            h.make_report(
                user, "LOST",
                title=f"Burst item {i}",
                description=f"Burst description {i}.",
            )
        report = h.make_report(
            user, "LOST",
            title="Burst item 4",
            description="I lost my black Samsung phone in the library "
                        "yesterday evening. Call 555-123-4567.",
        )
        h.make_report(
            h.make_user("other1"), "LOST",
            **h.identical_photo_fields(),
            description="Someone else lost a phone.",
        )
        report.image_hash = h.identical_photo_fields()["image_hash"]
        report.image_hist = h.identical_photo_fields()["image_hist"]
        score, _level, _reasons = fraud.evaluate_report_fraud(report)
        assert score <= 100


@pytest.mark.django_db
class TestClaimFraudRules:
    def _setup_match(self, owner, finder):
        lost = h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        return Match.objects.create(
            lost_report=lost,
            found_report=found,
            score=90,
            match_level=Match.LEVEL_STRONG,
        )

    def test_claim_spam_three_claims(self):
        owner = h.make_user("spammer")
        finder = h.make_user("target")
        for _ in range(3):
            match = self._setup_match(owner, finder)
            match.claim_requested_at = h.hours_ago(1)
            match.status = Match.STATUS_APPROVED
            match.save()
        new_match = self._setup_match(owner, h.make_user("t2"))
        score, level, reasons = fraud.evaluate_claim_fraud(
            owner, new_match, "the blue case has a sticker"
        )
        assert any("24 hours" in r for r in reasons)
        assert score == 25
        assert level == "LOW"

    def test_claim_spam_five_claims(self):
        owner = h.make_user("spammer5")
        for _ in range(5):
            match = self._setup_match(owner, h.make_user(f"f{_}"))
            match.claim_requested_at = h.hours_ago(1)
            match.save()
        new_match = self._setup_match(owner, h.make_user("extra"))
        score, _level, reasons = fraud.evaluate_claim_fraud(
            owner, new_match, "the blue case has a sticker"
        )
        assert any("24 hours" in r for r in reasons)
        assert score == 40

    def test_finder_rejected_claims(self):
        owner = h.make_user("rejected_owner")
        for _ in range(2):
            match = self._setup_match(owner, h.make_user(f"r{_}"))
            match.status = Match.STATUS_REJECTED_BY_FINDER
            match.save()
        new_match = self._setup_match(owner, h.make_user("r2"))
        score, _level, reasons = fraud.evaluate_claim_fraud(
            owner, new_match, "the blue case has a sticker"
        )
        assert any("rejected by finders" in r for r in reasons)
        assert score >= 25

    def test_short_answer(self):
        owner = h.make_user("shorty")
        match = self._setup_match(owner, h.make_user("shf"))
        score, _level, reasons = fraud.evaluate_claim_fraud(
            owner, match, "ab"
        )
        assert any("too short" in r for r in reasons)
        assert score >= 30

    def test_high_risk_claim_blocks(self):
        from reports.services import workflow
        from reports.services.workflow import WorkflowError

        owner = h.make_user("highrisk")
        # 3 recent claims + 2 finder-rejected + short answer -> HIGH
        for _ in range(3):
            match = self._setup_match(owner, h.make_user(f"hc{_}"))
            match.claim_requested_at = h.hours_ago(1)
            match.save()
        for _ in range(2):
            match = self._setup_match(owner, h.make_user(f"hr{_}"))
            match.status = Match.STATUS_REJECTED_BY_FINDER
            match.save()
        match = self._setup_match(owner, h.make_user("hrt"))
        with pytest.raises(WorkflowError) as exc:
            workflow.claim_match(match, owner, "ab")
        assert "flagged" in str(exc.value)
        match.refresh_from_db()
        assert match.claim_fraud_level == "HIGH"
        assert match.claim_fraud_reasons
        # Statuses unchanged.
        assert match.status == Match.STATUS_SUGGESTED
        assert match.lost_report.status == Report.STATUS_OPEN
        assert match.found_report.status == Report.STATUS_OPEN

    def test_medium_claim_allowed_with_warning(self):
        from reports.services import workflow

        owner = h.make_user("mediumrisk")
        for _ in range(3):
            match = self._setup_match(owner, h.make_user(f"mc{_}"))
            match.claim_requested_at = h.hours_ago(1)
            match.save()
        match = self._setup_match(owner, h.make_user("mct"))
        workflow.claim_match(match, owner, "the blue case has a sticker")
        match.refresh_from_db()
        assert match.status == Match.STATUS_CLAIM_REQUESTED
        assert match.claim_fraud_level == "LOW"


@pytest.mark.django_db
class TestFraudMatchingInteraction:
    def test_high_fraud_report_excluded_from_matching(self):
        owner = h.make_user("vowner")
        finder = h.make_user("vfinder")
        # Found report flagged HIGH (reused photo + contact bait).
        other = h.make_user("otherphoto")
        h.make_report(
            other, "FOUND",
            category=Report.CATEGORY_KEYS,
            title="Found a key ring",
            description="A bunch of keys found near the parking lot.",
            location="Parking lot",
            **h.identical_photo_fields(),
        )
        lost = h.make_report(owner, "LOST")
        found = h.make_report(
            finder, "FOUND",
            description="Found this phone, see https://example.com for "
                        "details.",
            **h.identical_photo_fields(),
        )
        score, level, _ = fraud.evaluate_report_fraud(found)
        assert level == "HIGH"
        found.fraud_score = score
        found.fraud_level = level
        found.save()
        assert matching.generate_matches_for_report(lost) == []

    def test_admin_cleared_report_matches(self):
        owner = h.make_user("cowner")
        finder = h.make_user("cfinder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        found.fraud_level = "HIGH"
        found.fraud_reviewed = False
        found.save()
        assert matching.generate_matches_for_report(found) == []
        # Staff clears the report for review.
        found.fraud_reviewed = True
        found.save(update_fields=["fraud_reviewed"])
        assert len(matching.generate_matches_for_report(found)) == 1
