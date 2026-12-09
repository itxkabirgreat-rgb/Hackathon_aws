"""Deterministic, explainable matching engine (RapidFuzz, no ML).

Entry point: generate_matches_for_report(report).  Matching never
declares ownership; it only ranks textual (and weak photo) similarity
as suggestions for human verification.
"""

import logging
import re

from django.db.models import Q
from rapidfuzz import fuzz

from reports.models import Match, Report
from reports.services import images as image_service
from reports.services import notifications as notification_service

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- weights
WEIGHTS = {
    "category": 20,
    "brand_model": 15,
    "color": 10,
    "description": 30,
    "location": 15,
    "distinctive_features": 10,
}
OPTIONAL_ATTRIBUTES = ("brand_model", "color", "distinctive_features")

DESCRIPTION_GATE = 40  # minimum description similarity
MIN_SCORE = 55
LEVEL_STRONG = 80
LEVEL_POSSIBLE = 65
MAX_SUGGESTIONS = 10

# ------------------------------------------------------------- text rules
STOPWORDS = {
    "the", "a", "an", "is", "was", "of", "in", "on", "at", "to", "for",
    "with", "and", "it", "this", "that", "my", "i", "his", "her", "its",
}
# Multi-word phrases collapsed before token mapping.
PHRASE_MAP = {
    ("notebook", "computer"): "notebook",
    ("cell", "phone"): "phone",
}
# Single-token synonyms: everything maps onto a canonical token.
TOKEN_SYNONYMS = {
    "laptop": "notebook",
    "grey": "gray",
    "mobile": "phone",
    "smartphone": "phone",
}
# Campus location aliases.
CAMPUS_ALIASES = {
    "cs": "computer science",
    "dept": "department",
    "lib": "library",
}


def normalize_text(text):
    """Normalize text for comparison.

    Lowercase, trim, punctuation to spaces, collapse whitespace, drop a
    small stopword list.  Numbers, brand/model tokens and negation
    words (not, without, no) are preserved.  Synonyms and campus
    aliases are folded onto canonical tokens.  Original stored text is
    never modified.
    """
    if not text:
        return ""
    s = str(text).lower().strip()
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split()

    out = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if i + 1 < len(tokens) and (token, tokens[i + 1]) in PHRASE_MAP:
            out.append(PHRASE_MAP[(token, tokens[i + 1])])
            i += 2
            continue
        if token in CAMPUS_ALIASES:
            out.extend(CAMPUS_ALIASES[token].split())
            i += 1
            continue
        if token in TOKEN_SYNONYMS:
            token = TOKEN_SYNONYMS[token]
        out.append(token)
        i += 1

    return " ".join(t for t in out if t not in STOPWORDS)


def _normalized_description_tokens(report):
    return normalize_text(
        f"{report.title} {report.description}"
    ).split()


def score_description(lost, found):
    """Description score: 0.5*token_set + 0.5*token_sort, with the
    short-description penalty (either side < 4 tokens -> * 0.8)."""
    norm_lost = normalize_text(f"{lost.title} {lost.description}")
    norm_found = normalize_text(f"{found.title} {found.description}")
    if not norm_lost or not norm_found:
        return 0.0
    token_set = fuzz.token_set_ratio(norm_lost, norm_found)
    token_sort = fuzz.token_sort_ratio(norm_lost, norm_found)
    score = 0.5 * token_set + 0.5 * token_sort
    if len(norm_lost.split()) < 4 or len(norm_found.split()) < 4:
        score *= 0.8
    return score


def _is_high_fraud_uncleared(report):
    return (
        report.fraud_level == Report.FRAUD_HIGH
        and not report.fraud_reviewed
    )


def score_pair(lost, found):
    """Score a LOST/FOUND pair.  Returns a dict (no side effects)."""
    attribute_scores = {}

    description_score = score_description(lost, found)
    attribute_scores["description"] = round(description_score, 2)

    attribute_scores["category"] = 100.0 if lost.category == found.category else 0.0
    attribute_scores["brand_model"] = round(
        fuzz.ratio(normalize_text(lost.brand_model),
                   normalize_text(found.brand_model)), 2
    )
    attribute_scores["color"] = round(
        fuzz.token_set_ratio(normalize_text(lost.color),
                             normalize_text(found.color)), 2
    )
    attribute_scores["location"] = round(
        fuzz.token_set_ratio(normalize_text(lost.location),
                              normalize_text(found.location)), 2
    )
    attribute_scores["distinctive_features"] = round(
        fuzz.token_set_ratio(normalize_text(lost.distinctive_features),
                             normalize_text(found.distinctive_features)), 2
    )

    # Missing optional attributes leave the numerator AND denominator.
    used = dict(WEIGHTS)
    for attr in OPTIONAL_ATTRIBUTES:
        lost_value = getattr(lost, attr, "") or ""
        found_value = getattr(found, attr, "") or ""
        if not lost_value.strip() or not found_value.strip():
            used.pop(attr, None)
            attribute_scores[attr] = None

    text_weight_sum = sum(used.values())
    weighted = sum(
        attribute_scores[attr] * weight
        for attr, weight in used.items()
    )
    text_score = weighted / text_weight_sum if text_weight_sum else 0.0

    photo_score = image_service.calculate_photo_similarity(lost, found)
    attribute_scores["photo"] = photo_score
    if photo_score is not None:
        final_score = max(
            text_score, 0.75 * text_score + 0.25 * photo_score
        )
    else:
        final_score = text_score
    final_score = max(0.0, min(100.0, final_score))

    return {
        "attribute_scores": attribute_scores,
        "description_score": description_score,
        "text_score": round(text_score, 2),
        "photo_score": photo_score,
        "final_score": round(final_score, 2),
    }


def _level_for(score):
    if score >= LEVEL_STRONG:
        return Match.LEVEL_STRONG
    if score >= LEVEL_POSSIBLE:
        return Match.LEVEL_POSSIBLE
    return Match.LEVEL_REVIEW


def _build_reasons(lost, found, scores):
    """Dynamically generate human-readable matching reasons."""
    reasons = []
    reasons.append(
        f"Same item category: {lost.get_category_display()}."
    )
    brand = scores["attribute_scores"]["brand_model"]
    if brand is not None and brand >= 70:
        reasons.append(
            f"Brand/model text is highly similar ({brand}%)."
        )
    color = scores["attribute_scores"]["color"]
    if color is not None and color >= 70:
        reasons.append(f"Colour descriptions agree ({color}%).")
    location = scores["attribute_scores"]["location"]
    if location >= 70:
        reasons.append(f"Both reports mention the same location ({location}%).")
    desc = scores["attribute_scores"]["description"]
    reasons.append(f"Description similarity {desc}%.")
    distinctive = scores["attribute_scores"]["distinctive_features"]
    if distinctive is not None and distinctive >= 70:
        reasons.append(
            f"Distinctive features overlap ({distinctive}%)."
        )
    if scores["photo_score"] is not None:
        reasons.append(
            f"Both reports include photographs (photo similarity "
            f"{scores['photo_score']}%)."
        )
    if found.verification_question:
        reasons.append(
            "Finder left a private verification question to confirm ownership."
        )
    return reasons


def _confidence_note(lost, found, scores):
    # Mandatory attributes (category, description, location) always counted.
    textual = 3 + sum(
        1 for attr in OPTIONAL_ATTRIBUTES
        if scores["attribute_scores"].get(attr) is not None
    )
    if scores["photo_score"] is not None:
        photo_part = "both reports included photographs"
    else:
        photo_part = "no photo comparison (one or both photos missing)"
    note = (
        f"Compared {textual} of 6 textual attributes; {photo_part}."
    )
    return note[:100]


def generate_matches_for_report(report):
    """Generate, persist and announce ranked match suggestions.

    Idempotent: re-running never duplicates Match rows.  Returns the
    current SUGGESTED matches for this report, best first.  Errors are
    logged and re-raised so callers can report a matching failure.
    """
    try:
        return _generate(report)
    except Exception:
        logger.exception(
            "Matching failed for report %s", getattr(report, "pk", None)
        )
        raise


def _generate(report):
    if report.pk is None:
        return []
    report = Report.objects.get(pk=report.pk)

    if report.status != Report.STATUS_OPEN:
        return []
    if _is_high_fraud_uncleared(report):
        return []

    if report.report_type == Report.TYPE_LOST:
        new_is_lost = True
    else:
        new_is_lost = False

    if new_is_lost:
        candidates = Report.objects.filter(
            report_type=Report.TYPE_FOUND,
            status=Report.STATUS_OPEN,
            category=report.category,
        ).exclude(reporter=report.reporter)
    else:
        candidates = Report.objects.filter(
            report_type=Report.TYPE_LOST,
            status=Report.STATUS_OPEN,
            category=report.category,
        ).exclude(reporter=report.reporter)

    scored = []
    for candidate in candidates:
        if _is_high_fraud_uncleared(candidate):
            continue
        if new_is_lost:
            pair_lost, pair_found = report, candidate
        else:
            pair_lost, pair_found = candidate, report

        # Event date ordering: the item must be found after it was lost.
        if pair_found.event_datetime < pair_lost.event_datetime:
            continue

        # Never re-store an existing pair, in any state.
        if Match.objects.filter(
            Q(lost_report=pair_lost, found_report=pair_found)
        ).exists():
            continue

        scores = score_pair(pair_lost, pair_found)
        if scores["description_score"] < DESCRIPTION_GATE:
            continue
        if scores["final_score"] < MIN_SCORE:
            continue

        scored.append((scores["final_score"], candidate, scores, pair_lost, pair_found))

    scored.sort(key=lambda item: (-item[0], item[1].created_at))

    created_matches = []
    for final_score, _candidate, scores, pair_lost, pair_found in scored[:MAX_SUGGESTIONS]:
        match, created = Match.objects.get_or_create(
            lost_report=pair_lost,
            found_report=pair_found,
            defaults={
                "score": final_score,
                "match_level": _level_for(final_score),
                "attribute_scores": scores["attribute_scores"],
                "matching_reasons": _build_reasons(
                    pair_lost, pair_found, scores
                ),
                "confidence_note": _confidence_note(
                    pair_lost, pair_found, scores
                ),
                "status": Match.STATUS_SUGGESTED,
            },
        )
        if created:
            created_matches.append(match)
            notification_service.create_notification(
                recipient=pair_lost.reporter,
                match=match,
                notification_type="MATCH_FOUND",
                title="Potential match for your lost item",
                message=(
                    f"A found report may match your lost item "
                    f"\"{pair_lost.title}\" "
                    f"(similarity {final_score:.0f}%)."
                ),
            )

    # Return all current suggestions for this report, best first.
    return list(
        Match.objects.filter(
            status=Match.STATUS_SUGGESTED
        ).filter(
            Q(lost_report=report) | Q(found_report=report)
        ).order_by("-score", "created_at")
    )
