"""Recovery workflow state machine.

Every transition validates the authenticated user, ownership, match
status, report statuses and active-claim exclusivity, runs inside a
short transaction.atomic(), stores timestamps and emits notifications.
Both the website and the REST API call these functions - no business
logic may live in views or serializers.
"""

import logging

from django.db import transaction
from django.utils import timezone

from reports.models import Match, Report
from reports.services import fraud as fraud_service
from reports.services import images as image_service
from reports.services import matching as matching_service
from reports.services import notifications as notification_service

logger = logging.getLogger(__name__)


class WorkflowError(Exception):
    """Raised when a workflow transition is invalid or forbidden."""

    def __init__(self, message, code="invalid_transition"):
        super().__init__(message)
        self.message = message
        self.code = code


def _require(user, condition, message, code="forbidden"):
    if not condition:
        raise WorkflowError(message, code)


def _is_lost_owner(match, user):
    return match.lost_report.reporter_id == user.id


def _is_found_owner(match, user):
    return match.found_report.reporter_id == user.id


def _is_participant(match, user):
    return _is_lost_owner(match, user) or _is_found_owner(match, user)


def _has_active_claim_elsewhere(match):
    """True if either report already has a different active claim."""
    from django.db.models import Q

    return Match.objects.filter(
        status__in=Match.ACTIVE_CLAIM_STATUSES
    ).exclude(
        pk=match.pk
    ).filter(
        Q(lost_report__in=[match.lost_report, match.found_report])
        | Q(found_report__in=[match.lost_report, match.found_report])
    ).exists()


# ------------------------------------------------------------------ report
def process_new_report(report, image_file=None):
    """Full pipeline for a newly submitted report.

    Validates and normalizes the image (hash + histogram), runs fraud
    evaluation, saves, then runs matching.  HIGH-fraud reports are
    saved but excluded from matching.  If matching itself fails the
    report is NOT deleted - the caller is told matching did not run.

    Returns a dict: {report, matches, fraud_level, fraud_score,
    fraud_reasons, awaiting_review, matching_failed}.
    """
    processed = None
    if image_file is not None:
        # Never store the raw upload (it may carry EXIF data); only the
        # re-encoded copy saved below is kept.
        report.image = None
    if image_file is not None or (report.image and report.image.name):
        source = image_file if image_file is not None else report.image
        try:
            processed = image_service.validate_uploaded_image(source)
        except Exception as exc:  # noqa: BLE001 - re-raised as clean error
            logger.warning("Image validation failed: %s", exc)
            raise

    if processed is not None:
        report.image_hash = image_service.calculate_dhash(processed)
        report.image_hist = image_service.calculate_color_histogram(processed)

    score, level, reasons = fraud_service.evaluate_report_fraud(report)
    report.fraud_score = score
    report.fraud_level = level
    report.fraud_reasons = reasons
    report.fraud_reviewed = False

    with transaction.atomic():
        report.save()
        if processed is not None:
            # Re-save the processed (EXIF-stripped) image bytes.
            from django.core.files.base import ContentFile
            fmt = getattr(processed, "format", None) or "JPEG"
            if fmt.upper() not in image_service.ALLOWED_FORMATS:
                fmt = "JPEG"
            data = image_service.image_to_bytes(processed, fmt=fmt.upper())
            report.image.save(
                f"report_{report.pk}.{fmt.lower()}",
                ContentFile(data),
                save=True,
            )

    awaiting_review = fraud_service.is_excluded_from_matching(report)

    matching_failed = False
    matches = []
    if not awaiting_review:
        try:
            matches = matching_service.generate_matches_for_report(report)
        except Exception:  # noqa: BLE001
            matching_failed = True
            logger.exception(
                "Matching could not complete for report %s (report was "
                "saved).", report.pk
            )

    return {
        "report": report,
        "matches": matches,
        "fraud_score": score,
        "fraud_level": level,
        "fraud_reasons": reasons,
        "awaiting_review": awaiting_review,
        "matching_failed": matching_failed,
    }


# ------------------------------------------------------------------ decline
def decline_match(match, user):
    """LOST owner dismisses a suggestion.  Both reports stay OPEN."""
    _require(
        user, _is_lost_owner(match, user),
        "Only the owner of the lost report can decline a suggestion.",
    )
    _require(
        user, match.status == Match.STATUS_SUGGESTED,
        "Only fresh suggestions can be declined.",
    )
    with transaction.atomic():
        match.status = Match.STATUS_REJECTED_BY_OWNER
        match.save(update_fields=["status", "updated_at"])
        # Both reports intentionally stay OPEN.
    return match


# -------------------------------------------------------------------- claim
def claim_match(match, user, answer):
    """LOST owner submits the verification answer for a suggestion."""
    _require(
        user, _is_lost_owner(match, user),
        "Only the owner of the lost report can claim this match.",
    )
    _require(
        user, match.status == Match.STATUS_SUGGESTED,
        "Only a suggestion in SUGGESTED state can be claimed.",
    )
    lost = match.lost_report
    found = match.found_report
    # Fast-fail checks on current state; authoritative rechecks happen
    # inside the transaction below.
    _require(
        user, lost.status == Report.STATUS_OPEN and found.status == Report.STATUS_OPEN,
        "Both reports must be OPEN to start a claim.",
    )
    _require(
        user, answer and str(answer).strip(),
        "A verification answer is required.",
        code="answer_required",
    )
    _require(
        user, not _has_active_claim_elsewhere(match),
        "One of these reports is already part of an active recovery "
        "claim.",
    )

    score, level, reasons = fraud_service.evaluate_claim_fraud(
        user, match, answer
    )
    if level == "HIGH" and not match.claim_fraud_reviewed:
        with transaction.atomic():
            match.claim_fraud_score = score
            match.claim_fraud_level = level
            match.claim_fraud_reasons = reasons
            match.save(update_fields=[
                "claim_fraud_score", "claim_fraud_level",
                "claim_fraud_reasons", "updated_at",
            ])
        raise WorkflowError(
            "This claim was flagged for review and has been blocked: "
            + " ".join(reasons),
            code="claim_fraud_high",
        )

    with transaction.atomic():
        # Lock both reports, then validate against fresh state so two
        # overlapping claims cannot both pass.
        list(
            Report.objects.select_for_update()
            .filter(pk__in=[lost.pk, found.pk])
            .order_by("pk")
        )
        match.refresh_from_db()
        lost.refresh_from_db()
        found.refresh_from_db()
        if match.status != Match.STATUS_SUGGESTED:
            raise WorkflowError("The suggestion is no longer available.")
        _require(
            user,
            lost.status == Report.STATUS_OPEN
            and found.status == Report.STATUS_OPEN,
            "Both reports must be OPEN to start a claim.",
        )
        _require(
            user, not _has_active_claim_elsewhere(match),
            "One of these reports is already part of an active recovery "
            "claim.",
        )
        match.claim_answer = str(answer).strip()
        match.claim_requested_at = timezone.now()
        match.status = Match.STATUS_CLAIM_REQUESTED
        match.claim_fraud_score = score
        match.claim_fraud_level = level
        match.claim_fraud_reasons = reasons
        match.save()
        lost.status = Report.STATUS_CLAIM_PENDING
        found.status = Report.STATUS_CLAIM_PENDING
        lost.save(update_fields=["status", "updated_at"])
        found.save(update_fields=["status", "updated_at"])
        notification_service.create_notification(
            recipient=found.reporter,
            match=match,
            notification_type="CLAIM_REQUESTED",
            title="Someone claims your found item",
            message=(
                f"The owner of \"{lost.title}\" answered your verification "
                f"question. Please review the answer and accept or reject."
            ),
        )
    return match


# ----------------------------------------------------------------- respond
def respond_to_claim(match, user, decision):
    """FOUND owner accepts or rejects the verification answer."""
    _require(
        user, _is_found_owner(match, user),
        "Only the finder who filed the found report can respond.",
    )
    _require(
        user, match.status == Match.STATUS_CLAIM_REQUESTED,
        "There is no claim waiting for your response.",
    )
    decision = str(decision).lower()
    _require(
        user, decision in ("accept", "reject"),
        "Decision must be 'accept' or 'reject'.",
    )

    lost = match.lost_report
    found = match.found_report
    with transaction.atomic():
        if decision == "accept":
            match.status = Match.STATUS_APPROVED
            match.save(update_fields=["status", "updated_at"])
            notification_service.create_notification(
                recipient=lost.reporter,
                match=match,
                notification_type="CLAIM_ACCEPTED",
                title="Your claim was accepted",
                message=(
                    "The finder accepted your verification answer. You "
                    "may now exchange contact consent."
                ),
            )
        else:
            match.status = Match.STATUS_REJECTED_BY_FINDER
            match.save(update_fields=["status", "updated_at"])
            lost.status = Report.STATUS_OPEN
            found.status = Report.STATUS_OPEN
            lost.save(update_fields=["status", "updated_at"])
            found.save(update_fields=["status", "updated_at"])
            notification_service.create_notification(
                recipient=lost.reporter,
                match=match,
                notification_type="CLAIM_REJECTED",
                title="Your claim was rejected",
                message=(
                    "The finder did not find your verification answer "
                    "convincing. Both reports are open again."
                ),
            )
    return match


# ------------------------------------------------------------------ consent
def give_contact_consent(match, user, consent, contact_note=""):
    """A participant agrees to share their registered contact details."""
    _require(
        user, _is_participant(match, user),
        "Only the two participants of this match can give consent.",
    )
    _require(
        user,
        match.status in (Match.STATUS_APPROVED, Match.STATUS_CONTACT_SHARED),
        "Contact consent requires an accepted claim.",
    )
    if not isinstance(consent, bool):
        raise WorkflowError("Consent must be a boolean.", code="invalid")

    is_owner = _is_lost_owner(match, user)
    with transaction.atomic():
        if is_owner:
            if match.owner_contact_consent:
                raise WorkflowError("You already gave your consent.")
            match.owner_contact_consent = bool(consent)
            match.owner_contact_note = contact_note or ""
            other = match.found_report.reporter
        else:
            if match.finder_contact_consent:
                raise WorkflowError("You already gave your consent.")
            match.finder_contact_consent = bool(consent)
            match.finder_contact_note = contact_note or ""
            other = match.lost_report.reporter
        match.save()

        if not consent:
            # Explicit refusal: no contact will be shared for now.
            notification_service.create_notification(
                recipient=other,
                match=match,
                notification_type="CONTACT_CONSENT_RECEIVED",
                title="Contact consent declined",
                message="The other participant declined to share contacts.",
            )
            return match

        if match.owner_contact_consent and match.finder_contact_consent:
            match.status = Match.STATUS_CONTACT_SHARED
            match.save(update_fields=["status", "updated_at"])
            for recipient in (
                match.lost_report.reporter, match.found_report.reporter
            ):
                notification_service.create_notification(
                    recipient=recipient,
                    match=match,
                    notification_type="CONTACT_SHARED",
                    title="Contact details shared",
                    message=(
                        "Both participants consented. Registered contact "
                        "details and notes are now visible to each other."
                    ),
                )
        else:
            notification_service.create_notification(
                recipient=other,
                match=match,
                notification_type="CONTACT_CONSENT_RECEIVED",
                title="Contact consent received",
                message="The other participant agreed to share contacts. "
                       "Give yours to unlock the exchange.",
                refresh=True,
            )
    return match


def get_shared_contacts(match, user):
    """Return shared contacts.  Only after BOTH participants consented."""
    _require(
        user, _is_participant(match, user),
        "Only the participants of this match can view shared contacts.",
    )
    _require(
        user,
        match.owner_contact_consent and match.finder_contact_consent,
        "Contacts are hidden until both participants consent.",
        code="consent_required",
    )
    _require(
        user,
        match.status in (
            Match.STATUS_CONTACT_SHARED,
            Match.STATUS_HANDOVER_PENDING,
            Match.STATUS_COMPLETED,
        ),
        "Contacts are only available once the match reaches the "
        "contact-sharing stage.",
        code="consent_required",
    )
    return {
        "owner": {
            "username": match.lost_report.reporter.username,
            "email": match.lost_report.reporter.email,
            "contact_note": match.owner_contact_note,
        },
        "finder": {
            "username": match.found_report.reporter.username,
            "email": match.found_report.reporter.email,
            "contact_note": match.finder_contact_note,
        },
    }


# ----------------------------------------------------------------- handover
def mark_handover(match, user):
    """Finder hands the item over physically."""
    _require(
        user, _is_found_owner(match, user),
        "Only the finder can mark the handover.",
    )
    _require(
        user, match.status == Match.STATUS_CONTACT_SHARED,
        "Handover requires the contact-sharing stage.",
    )
    with transaction.atomic():
        match.finder_handed_over_at = timezone.now()
        match.status = Match.STATUS_HANDOVER_PENDING
        match.save()
        notification_service.create_notification(
            recipient=match.lost_report.reporter,
            match=match,
            notification_type="HANDOVER_MARKED",
            title="Item handed over",
            message=(
                "The finder marked the item as handed over. Please "
                "confirm receipt to complete the recovery."
            ),
        )
    return match


def confirm_receipt(match, user):
    """Owner confirms receipt: recovery completed, reports RESOLVED."""
    _require(
        user, _is_lost_owner(match, user),
        "Only the owner can confirm receipt.",
    )
    _require(
        user, match.status == Match.STATUS_HANDOVER_PENDING,
        "Receipt confirmation requires a pending handover.",
    )
    lost = match.lost_report
    found = match.found_report
    with transaction.atomic():
        match.owner_received_at = timezone.now()
        match.status = Match.STATUS_COMPLETED
        match.save()
        lost.status = Report.STATUS_RESOLVED
        found.status = Report.STATUS_RESOLVED
        lost.save(update_fields=["status", "updated_at"])
        found.save(update_fields=["status", "updated_at"])
        # Cancel every other outstanding suggestion involving either
        # report so the reports are truly closed.
        Match.objects.filter(status=Match.STATUS_SUGGESTED).filter(
            lost_report__in=[lost, found]
        ).update(status=Match.STATUS_CANCELLED)
        Match.objects.filter(status=Match.STATUS_SUGGESTED).filter(
            found_report__in=[lost, found]
        ).update(status=Match.STATUS_CANCELLED)
        notification_service.create_notification(
            recipient=found.reporter,
            match=match,
            notification_type="RECOVERY_COMPLETED",
            title="Recovery completed",
            message=(
                f"The owner confirmed receipt of \"{lost.title}\". "
                f"Recovery completed - thank you!"
            ),
        )
    return match


# ------------------------------------------------------------------ cancel
def cancel_match(match, user):
    """Either participant cancels an in-flight claim (before handover)."""
    _require(
        user, _is_participant(match, user),
        "Only the participants can cancel this match.",
    )
    _require(
        user,
        match.status in (
            Match.STATUS_CLAIM_REQUESTED,
            Match.STATUS_APPROVED,
            Match.STATUS_CONTACT_SHARED,
        ),
        "Only an active claim can be cancelled. After handover, staff "
        "intervention is required.",
    )
    lost = match.lost_report
    found = match.found_report
    other = (
        found.reporter if _is_lost_owner(match, user) else lost.reporter
    )
    with transaction.atomic():
        match.status = Match.STATUS_CANCELLED
        match.save(update_fields=["status", "updated_at"])
        lost.status = Report.STATUS_OPEN
        found.status = Report.STATUS_OPEN
        lost.save(update_fields=["status", "updated_at"])
        found.save(update_fields=["status", "updated_at"])
        notification_service.create_notification(
            recipient=other,
            match=match,
            notification_type="CLAIM_CANCELLED",
            title="Claim cancelled",
            message="The other participant cancelled the recovery "
                   "process. Both reports are open again.",
        )
    return match
