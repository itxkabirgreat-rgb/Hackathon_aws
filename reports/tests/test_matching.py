"""Matching engine tests."""

import pytest

from reports.models import Match, Report
from reports.services import matching
from reports.tests import helpers as h


@pytest.mark.django_db
class TestCandidateFiltering:
    def test_opposite_types_match(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        lost = h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        matches = matching.generate_matches_for_report(found)
        assert len(matches) == 1
        assert matches[0].lost_report == lost
        assert matches[0].found_report == found

    def test_found_after_lost_matches_when_generating_for_lost(self):
        # Reverse submission order: the LOST report is new.
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(finder, "FOUND", event_datetime=h.hours_ago(24))
        lost = h.make_report(owner, "LOST", event_datetime=h.hours_ago(48))
        matches = matching.generate_matches_for_report(lost)
        assert len(matches) == 1

    def test_same_types_do_not_match(self):
        a = h.make_user("a")
        b = h.make_user("b")
        h.make_report(a, "LOST")
        lost2 = h.make_report(b, "LOST")
        assert matching.generate_matches_for_report(lost2) == []

    def test_same_user_reports_do_not_match(self):
        user = h.make_user("solo")
        h.make_report(user, "LOST")
        found = h.make_report(user, "FOUND")
        assert matching.generate_matches_for_report(found) == []

    def test_different_categories_do_not_match(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(
            finder, "FOUND", category=Report.CATEGORY_KEYS
        )
        assert matching.generate_matches_for_report(found) == []

    def test_found_before_lost_excluded(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        found = h.make_report(finder, "FOUND", event_datetime=h.hours_ago(72))
        h.make_report(owner, "LOST", event_datetime=h.hours_ago(24))
        assert matching.generate_matches_for_report(found) == []

    def test_high_fraud_candidate_excluded_until_reviewed(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        found = h.make_report(
            finder, "FOUND", fraud_level=Report.FRAUD_HIGH, fraud_reviewed=False
        )
        lost = h.make_report(owner, "LOST")
        assert matching.generate_matches_for_report(lost) == []
        found.fraud_reviewed = True
        found.save(update_fields=["fraud_reviewed"])
        assert len(matching.generate_matches_for_report(lost)) == 1

    def test_high_fraud_source_report_excluded(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(finder, "FOUND")
        lost = h.make_report(
            owner, "LOST", fraud_level=Report.FRAUD_HIGH, fraud_reviewed=False
        )
        assert matching.generate_matches_for_report(lost) == []


@pytest.mark.django_db
class TestScoring:
    def test_missing_optional_attributes_excluded_from_denominator(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(
            owner, "LOST", brand_model="", color="", distinctive_features=""
        )
        found = h.make_report(
            finder, "FOUND", brand_model="", color="", distinctive_features=""
        )
        matches = matching.generate_matches_for_report(found)
        assert len(matches) == 1
        scores = matches[0].attribute_scores
        assert scores["brand_model"] is None
        assert scores["color"] is None
        assert scores["distinctive_features"] is None
        # category(20) + description(30) + location(15) = 65 weight only
        expected = (
            scores["description"] * (30 / 65)
            + 100 * (20 / 65)
            + scores["location"] * (15 / 65)
        )
        assert float(matches[0].score) == pytest.approx(expected, abs=0.01)

    def test_short_description_penalty(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        lost = h.make_report(
            owner, "LOST",
            title="Phone",
            description="black phone",
        )
        found = h.make_report(
            finder, "FOUND",
            title="Phone",
            description="black phone",
        )
        raw = matching.score_description(lost, found)
        # identical, but fewer than 4 normalized tokens: 100 -> 80
        assert raw == pytest.approx(80.0)
        matches = matching.generate_matches_for_report(found)
        assert len(matches) == 1
        assert matches[0].attribute_scores["description"] == round(raw, 2)

    def test_description_below_gate_rejects(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(
            owner, "LOST",
            title="Lost umbrella",
            description="I lost a big red umbrella with a wooden handle "
                        "outside the cafeteria during the storm.",
            brand_model="", color="red",
            distinctive_features="Wooden handle",
        )
        found = h.make_report(
            finder, "FOUND",
            title="Found phone charger",
            description="Found a white phone charger cable near the "
                        "gym entrance. It is quite long and coiled up.",
            brand_model="", color="white",
            distinctive_features="Coiled cable",
            event_datetime=h.hours_ago(24),
        )
        assert matching.generate_matches_for_report(found) == []

    def test_weak_similarity_below_55_creates_no_match(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(
            owner, "LOST",
            title="Lost silver laptop",
            description="Silver laptop left in the exam hall during the "
                        "afternoon chemistry test.",
            brand_model="Lenovo ThinkPad",
            color="silver",
            distinctive_features="Dented corner",
            location="Science building, room 204",
        )
        found = h.make_report(
            finder, "FOUND",
            title="Found black laptop",
            description="Someone left a black laptop bag in the sports "
                        "centre locker area after practice.",
            brand_model="HP Pavilion",
            color="black",
            distinctive_features="Torn strap",
            location="Sports centre lockers",
            event_datetime=h.hours_ago(24),
        )
        assert matching.generate_matches_for_report(found) == []

    def test_score_below_55_no_match_direct(self):
        # Simulate: description passes the gate but everything else is low.
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(
            owner, "LOST",
            title="Backpack with books",
            description="Gray backpack with calculus books inside was "
                        "left in the lecture hall.",
            brand_model="Eastpak",
            color="gray",
            distinctive_features="Zipper pull broken",
            location="Lecture hall B",
        )
        found = h.make_report(
            finder, "FOUND",
            title="Backpack found",
            description="Gray backpack with calculus books inside was "
                        "left in the lecture hall.",
            brand_model="Nike",
            color="pink",
            distinctive_features="Small keychain",
            location="Bus stop",
            event_datetime=h.hours_ago(24),
        )
        matches = matching.generate_matches_for_report(found)
        # If any match exists it must be >= 55.
        for m in matches:
            assert float(m.score) >= matching.MIN_SCORE

    def test_threshold_levels(self):
        assert matching._level_for(80) == Match.LEVEL_STRONG
        assert matching._level_for(79.99) == Match.LEVEL_POSSIBLE
        assert matching._level_for(65) == Match.LEVEL_POSSIBLE
        assert matching._level_for(64.99) == Match.LEVEL_REVIEW
        assert matching._level_for(55) == Match.LEVEL_REVIEW

    def test_strong_match_level(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        matches = matching.generate_matches_for_report(found)
        assert len(matches) == 1
        assert matches[0].match_level == Match.LEVEL_STRONG
        assert float(matches[0].score) >= 80

    def test_medium_and_weak_levels(self):
        owner = h.make_user("owner")
        h.make_report(owner, "LOST")
        # A weaker found report: same category and location but
        # different brand, colour and description wording.
        finder2 = h.make_user("finder2")
        weaker = h.make_report(
            finder2, "FOUND",
            title="Found a phone in the library",
            description="Found a phone lying near the study desks in "
                        "the central library. It seems to be a black "
                        "smartphone of some kind.",
            brand_model="Google Pixel",
            color="dark",
            distinctive_features="No case",
            event_datetime=h.hours_ago(24),
        )
        matches = matching.generate_matches_for_report(weaker)
        assert len(matches) == 1
        assert matches[0].match_level in (
            Match.LEVEL_POSSIBLE, Match.LEVEL_REVIEW
        )
        assert 55 <= float(matches[0].score) < 80

    def test_sorted_descending(self):
        owner = h.make_user("owner")
        h.make_report(owner, "LOST")
        f1 = h.make_report(h.make_user("f1"), "FOUND")
        f2 = h.make_report(
            h.make_user("f2"), "FOUND",
            title="Found a black phone",
            description="Found a black phone in the library, third "
                        "floor, near the reading desks.",
            brand_model="Samsung Galaxy S21",
            color="black",
            distinctive_features="Blue case",
        )
        m1 = matching.generate_matches_for_report(f1)
        m2 = matching.generate_matches_for_report(f2)
        all_matches = Match.objects.all().order_by("-score")
        scores = [float(m.score) for m in all_matches]
        assert scores == sorted(scores, reverse=True)
        assert float(m2[0].score) <= float(m1[0].score)

    def test_reprocessing_creates_no_duplicates(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        first = matching.generate_matches_for_report(found)
        second = matching.generate_matches_for_report(found)
        assert len(first) == 1
        assert len(second) == 1
        assert Match.objects.count() == 1

    def test_max_ten_suggestions(self):
        owner = h.make_user("owner")
        lost = h.make_report(owner, "LOST")
        for i in range(12):
            finder = h.make_user(f"finder{i}")
            h.make_report(finder, "FOUND")
        matching.generate_matches_for_report(lost)
        assert Match.objects.count() == 10


@pytest.mark.django_db
class TestPhotoSimilarity:
    def test_photo_requires_both_images(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        lost = h.make_report(owner, "LOST", **h.identical_photo_fields())
        found = h.make_report(finder, "FOUND")
        assert matching.image_service.calculate_photo_similarity(
            lost, found
        ) is None
        for field, value in h.identical_photo_fields().items():
            setattr(found, field, value)
        found.save()
        assert matching.image_service.calculate_photo_similarity(
            lost, found
        ) == 100.0

    def test_photo_similarity_included_in_final_score(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST", **h.identical_photo_fields())
        # Slightly different wording so text < 100.
        found = h.make_report(
            finder, "FOUND",
            title="Found black Samsung phone",
            description="Found a black Samsung Galaxy phone in the "
                        "central library. There is a crack on the screen.",
            **h.identical_photo_fields(),
        )
        matches = matching.generate_matches_for_report(found)
        assert len(matches) == 1
        m = matches[0]
        assert m.attribute_scores["photo"] == 100.0
        # final score matches a fresh score_pair computation
        scores = matching.score_pair(m.lost_report, m.found_report)
        assert scores["text_score"] < 100
        expected = max(
            scores["text_score"],
            0.75 * scores["text_score"] + 25,
        )
        assert abs(float(m.score) - expected) < 0.01

    def test_no_photo_when_only_text(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        matches = matching.generate_matches_for_report(found)
        assert matches[0].attribute_scores["photo"] is None


@pytest.mark.django_db
class TestExplainability:
    def test_reasons_and_confidence_note_generated(self):
        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST", **h.identical_photo_fields())
        found = h.make_report(finder, "FOUND", **h.identical_photo_fields())
        matches = matching.generate_matches_for_report(found)
        m = matches[0]
        assert m.matching_reasons
        assert any("Electronics" in r for r in m.matching_reasons)
        assert any("photograph" in r for r in m.matching_reasons)
        assert any(
            "verification question" in r for r in m.matching_reasons
        )
        assert "Compared" in m.confidence_note
        assert "photograph" in m.confidence_note

    def test_notification_created_for_lost_owner(self):
        from reports.models import Notification

        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        matching.generate_matches_for_report(found)
        assert Notification.objects.filter(
            recipient=owner, notification_type="MATCH_FOUND"
        ).count() == 1

    def test_no_notification_on_rerun(self):
        from reports.models import Notification

        owner = h.make_user("owner")
        finder = h.make_user("finder")
        h.make_report(owner, "LOST")
        found = h.make_report(finder, "FOUND")
        matching.generate_matches_for_report(found)
        matching.generate_matches_for_report(found)
        assert Notification.objects.filter(
            recipient=owner, notification_type="MATCH_FOUND"
        ).count() == 1


@pytest.mark.django_db
class TestNormalization:
    def test_normalize_text(self):
        assert matching.normalize_text(
            "The Laptop was in the CS Dept!"
        ) == "notebook computer science department"

    def test_synonyms(self):
        assert matching.normalize_text(
            "grey mobile phone"
        ) == "gray phone phone"
        assert matching.normalize_text("notebook computer") == "notebook"
        assert matching.normalize_text("cell phone") == "phone"
        assert matching.normalize_text("lib") == "library"

    def test_numbers_and_negations_preserved(self):
        assert "1234" in matching.normalize_text("serial 1234 not mine")
        assert "not" in matching.normalize_text("not mine")
        assert "no" in matching.normalize_text("no marks")

    def test_original_description_not_modified(self):
        owner = h.make_user("owner")
        original = "My Laptop in the CS Dept"
        lost = h.make_report(
            owner, "LOST", description=original
        )
        matching.normalize_text(lost.description)
        lost.refresh_from_db()
        assert lost.description == original
