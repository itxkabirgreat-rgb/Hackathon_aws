"""Rule-based fraud detection heuristics.

Every triggered rule is stored as a human-readable reason.  These are
risk signals only - no user is ever automatically labelled a fraudster
and no report is ever auto-deleted.
"""

import logging
import re
from datetime import timedelta

from django.utils import timezone
from rapidfuzz import fuzz

from reports.models import Match, Report
from reports.services import images as image_service

logger = logging.getLogger(__name__)

LEVEL_LOW = "LOW"
LEVEL_MEDIUM = "MEDIUM"
LEVEL_HIGH = "HIGH"

MAX_SCORE = 100
DHASH_REUSE_TOLERANCE = 4

PHONE_RE = re.compile(
    r"(\+?\d[\d\s\-().]{7,}\d)"  # phone-number-like sequences
)
URL_RE = re.compile(r"(https?://|www\.)", re.IGNORECASE)
MESSENGER_RE = re.compile(r"whatsapp|telegram|signal|viber", re.IGNORECASE)


def _level_for(score):
    if score >= 60:
        return LEVEL_HIGH
    if score >= 30:
        return LEVEL_MEDIUM
    return LEVEL_LOW


def _others_of(user, report):
    """Queryset of the user's other reports (current report excluded)."""
    qs = Report.objects.filter(reporter=user)
    if report.pk is not None:
        qs = qs.exclude(pk=report.pk)
    return qs


def _count_own_reports_last_hour(user, report):
    window_start = timezone.now() - timedelta(hours=1)
    qs = Report.objects.filter(
        reporter=user, created_at__gte=window_start
    )
    if report.pk is None:
        # The report under evaluation is about to be saved.
        return qs.count() + 1
    return qs.count()


def _contact_bait_in_public_description(report):
    public_text = " ".join(
        part for part in [report.description] if part
    )
    if not public_text:
        return False
    if URL_RE.search(public_text):
        return True
    if MESSENGER_RE.search(public_text):
        return True
    for match in PHONE_RE.finditer(public_text):
        digits = re.sub(r"\D", "", match.group(1))
        if len(digits) >= 8:
            return True
    return False


def _near_duplicate_description(report):
    if not report.description:
        return False
    earlier = _others_of(report.reporter, report).values_list(
        "description", flat=True
    )
    new_desc = report.description
    for old in earlier:
        if old and fuzz.token_set_ratio(new_desc, old) >= 95:
            return True
    return False


def _photo_reuse_across_users(report):
    if not report.image_hash:
        return []
    others = Report.objects.filter(
        report_type=report.report_type, image_hash__gt=""
    ).exclude(reporter=report.reporter)
    if report.pk is not None:
        others = others.exclude(pk=report.pk)
    reused = [
        other for other in others
        if image_service.hamming_distance(
            report.image_hash, other.image_hash
        ) <= DHASH_REUSE_TOLERANCE
    ]
    return reused


def _own_photo_reuse_count(report):
    if not report.image_hash:
        return 0
    own = _others_of(report.reporter, report).filter(image_hash__gt="")
    return sum(
        1 for other in own
        if image_service.hamming_distance(
            report.image_hash, other.image_hash
        ) <= DHASH_REUSE_TOLERANCE
    )


def evaluate_report_fraud(report):
    """Evaluate fraud rules for a (saved or unsaved) report.

    Returns (score, level, reasons).  Must be called AFTER image
    processing so the dHash is available.
    """
    reasons = []
    score = 0

    # Rule 1: same photo reused across different users, same report
    # type (never LOST vs FOUND).
    if _photo_reuse_across_users(report):
        score += 50
        reasons.append(
            "This photograph closely matches one already used by a "
            "different user for the same report type."
        )

    # Rule 2: the same user reused this photo in >= 2 other own reports.
    if _own_photo_reuse_count(report) >= 2:
        score += 40
        reasons.append(
            "This photograph has been reused in multiple other reports "
            "by the same user."
        )

    # Rule 3: contact bait in the PUBLIC description only.
    if _contact_bait_in_public_description(report):
        score += 25
        reasons.append(
            "Public description contains phone-number-like patterns, a "
            "URL or a messenger reference (contact bait)."
        )

    # Rule 4: report burst (>= 5 reports in the previous hour).
    if _count_own_reports_last_hour(report.reporter, report) >= 5:
        score += 30
        reasons.append(
            "Unusually high reporting rate: 5 or more reports within "
            "the last hour."
        )

    # Rule 5: near-duplicate description of an earlier own report.
    if _near_duplicate_description(report):
        score += 20
        reasons.append(
            "Description is nearly identical to an earlier report by "
            "the same user."
        )

    # Rule 6: brand new account.
    joined = report.reporter.date_joined
    if timezone.now() - joined < timedelta(minutes=10):
        score += 10
        reasons.append(
            "Account was created less than 10 minutes ago."
        )

    score = min(score, MAX_SCORE)
    return score, _level_for(score), reasons


def evaluate_claim_fraud(user, match, answer):
    """Evaluate fraud rules for a claim.  Returns (score, level, reasons)."""
    reasons = []
    score = 0

    since = timezone.now() - timedelta(hours=24)
    recent_claims = Match.objects.filter(
        lost_report__reporter=user,
        claim_requested_at__gte=since,
    ).exclude(pk=match.pk).count()
    if recent_claims >= 5:
        score += 40
        reasons.append(
            f"{recent_claims} claims filed in the last 24 hours."
        )
    elif recent_claims >= 3:
        score += 25
        reasons.append(
            f"{recent_claims} claims filed in the last 24 hours."
        )

    finder_rejected = Match.objects.filter(
        lost_report__reporter=user,
        status=Match.STATUS_REJECTED_BY_FINDER,
    ).count()
    if finder_rejected >= 2:
        score += 25
        reasons.append(
            f"{finder_rejected} previous claims were rejected by finders."
        )

    if not answer or len(str(answer).strip()) < 3:
        score += 30
        reasons.append(
            "Verification answer is too short to evaluate."
        )

    if timezone.now() - user.date_joined < timedelta(minutes=10):
        score += 15
        reasons.append(
            "Claim filed from an account created less than 10 minutes ago."
        )

    score = min(score, MAX_SCORE)
    return score, _level_for(score), reasons


def is_excluded_from_matching(report):
    """HIGH and not yet staff-reviewed reports are excluded."""
    return report.fraud_level == LEVEL_HIGH and not report.fraud_reviewed
