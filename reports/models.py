"""Data models for the Trackify platform: Report, Match and Notification."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models


class Report(models.Model):
    """A lost or found item report filed by a user."""

    TYPE_LOST = "LOST"
    TYPE_FOUND = "FOUND"
    REPORT_TYPES = [
        (TYPE_LOST, "Lost"),
        (TYPE_FOUND, "Found"),
    ]

    CATEGORY_ELECTRONICS = "ELECTRONICS"
    CATEGORY_BAGS = "BAGS"
    CATEGORY_CLOTHING = "CLOTHING"
    CATEGORY_DOCUMENTS = "DOCUMENTS"
    CATEGORY_KEYS = "KEYS"
    CATEGORY_ACCESSORIES = "ACCESSORIES"
    CATEGORY_BOOKS = "BOOKS"
    CATEGORY_JEWELRY = "JEWELRY"
    CATEGORY_OTHER = "OTHER"
    CATEGORIES = [
        (CATEGORY_ELECTRONICS, "Electronics"),
        (CATEGORY_BAGS, "Bags"),
        (CATEGORY_CLOTHING, "Clothing"),
        (CATEGORY_DOCUMENTS, "Documents"),
        (CATEGORY_KEYS, "Keys"),
        (CATEGORY_ACCESSORIES, "Accessories"),
        (CATEGORY_BOOKS, "Books"),
        (CATEGORY_JEWELRY, "Jewelry"),
        (CATEGORY_OTHER, "Other"),
    ]

    STATUS_OPEN = "OPEN"
    STATUS_CLAIM_PENDING = "CLAIM_PENDING"
    STATUS_RESOLVED = "RESOLVED"
    STATUSES = [
        (STATUS_OPEN, "Open"),
        (STATUS_CLAIM_PENDING, "Claim pending"),
        (STATUS_RESOLVED, "Resolved"),
    ]

    FRAUD_LOW = "LOW"
    FRAUD_MEDIUM = "MEDIUM"
    FRAUD_HIGH = "HIGH"
    FRAUD_LEVELS = [
        (FRAUD_LOW, "Low"),
        (FRAUD_MEDIUM, "Medium"),
        (FRAUD_HIGH, "High"),
    ]

    reporter = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="reports"
    )
    report_type = models.CharField(max_length=5, choices=REPORT_TYPES)
    title = models.CharField(max_length=150)
    description = models.TextField()
    category = models.CharField(max_length=20, choices=CATEGORIES)
    brand_model = models.CharField(max_length=120, blank=True)
    color = models.CharField(max_length=80, blank=True)
    distinctive_features = models.TextField(blank=True)
    location = models.CharField(max_length=200)
    event_datetime = models.DateTimeField()
    image = models.ImageField(upload_to="reports/", blank=True)
    verification_question = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=15, choices=STATUSES, default=STATUS_OPEN)
    image_hash = models.CharField(max_length=16, blank=True)
    image_hist = models.JSONField(blank=True, null=True)
    fraud_score = models.PositiveIntegerField(default=0)
    fraud_level = models.CharField(
        max_length=10, choices=FRAUD_LEVELS, default=FRAUD_LOW
    )
    fraud_reasons = models.JSONField(default=list, blank=True)
    fraud_reviewed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["report_type"]),
            models.Index(fields=["status"]),
            models.Index(fields=["category"]),
            models.Index(fields=["reporter"]),
            models.Index(fields=["event_datetime"]),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.report_type}] {self.title}"

    def clean(self):
        super().clean()
        if self.report_type == self.TYPE_FOUND and not self.verification_question:
            raise ValidationError(
                {"verification_question": "A found report requires a verification question."}
            )
        if self.report_type == self.TYPE_LOST:
            self.verification_question = ""


class Match(models.Model):
    """A potential pairing between one lost report and one found report."""

    LEVEL_STRONG = "STRONG"
    LEVEL_POSSIBLE = "POSSIBLE"
    LEVEL_REVIEW = "REVIEW"
    MATCH_LEVELS = [
        (LEVEL_STRONG, "Strong"),
        (LEVEL_POSSIBLE, "Possible"),
        (LEVEL_REVIEW, "Review"),
    ]

    STATUS_SUGGESTED = "SUGGESTED"
    STATUS_CLAIM_REQUESTED = "CLAIM_REQUESTED"
    STATUS_APPROVED = "APPROVED"
    STATUS_CONTACT_SHARED = "CONTACT_SHARED"
    STATUS_HANDOVER_PENDING = "HANDOVER_PENDING"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_REJECTED_BY_OWNER = "REJECTED_BY_OWNER"
    STATUS_REJECTED_BY_FINDER = "REJECTED_BY_FINDER"
    STATUS_CANCELLED = "CANCELLED"
    STATUSES = [
        (STATUS_SUGGESTED, "Suggested"),
        (STATUS_CLAIM_REQUESTED, "Claim requested"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_CONTACT_SHARED, "Contact shared"),
        (STATUS_HANDOVER_PENDING, "Handover pending"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_REJECTED_BY_OWNER, "Rejected by owner"),
        (STATUS_REJECTED_BY_FINDER, "Rejected by finder"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    ACTIVE_CLAIM_STATUSES = [
        STATUS_CLAIM_REQUESTED,
        STATUS_APPROVED,
        STATUS_CONTACT_SHARED,
        STATUS_HANDOVER_PENDING,
    ]

    FRAUD_LOW = "LOW"
    FRAUD_MEDIUM = "MEDIUM"
    FRAUD_HIGH = "HIGH"
    FRAUD_LEVELS = [
        (FRAUD_LOW, "Low"),
        (FRAUD_MEDIUM, "Medium"),
        (FRAUD_HIGH, "High"),
    ]

    lost_report = models.ForeignKey(
        Report, on_delete=models.CASCADE, related_name="lost_matches"
    )
    found_report = models.ForeignKey(
        Report, on_delete=models.CASCADE, related_name="found_matches"
    )
    score = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("0.00")
    )
    match_level = models.CharField(max_length=10, choices=MATCH_LEVELS)
    attribute_scores = models.JSONField(default=dict)
    matching_reasons = models.JSONField(default=list)
    confidence_note = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=25, choices=STATUSES, default=STATUS_SUGGESTED
    )
    claim_answer = models.TextField(blank=True)
    claim_requested_at = models.DateTimeField(null=True, blank=True)
    claim_fraud_score = models.PositiveIntegerField(default=0)
    claim_fraud_level = models.CharField(
        max_length=10, choices=FRAUD_LEVELS, default=FRAUD_LOW
    )
    claim_fraud_reasons = models.JSONField(default=list, blank=True)
    claim_fraud_reviewed = models.BooleanField(default=False)
    owner_contact_consent = models.BooleanField(default=False)
    finder_contact_consent = models.BooleanField(default=False)
    owner_contact_note = models.TextField(blank=True)
    finder_contact_note = models.TextField(blank=True)
    finder_handed_over_at = models.DateTimeField(null=True, blank=True)
    owner_received_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["lost_report", "found_report"],
                name="unique_lost_found_pair",
            ),
            models.CheckConstraint(
                condition=models.Q(score__gte=0) & models.Q(score__lte=100),
                name="match_score_between_0_and_100",
            ),
        ]
        indexes = [
            models.Index(fields=["lost_report"]),
            models.Index(fields=["found_report"]),
            models.Index(fields=["status"]),
        ]
        ordering = ["-score", "created_at"]

    def __str__(self):
        return (
            f"Match {self.lost_report_id}->{self.found_report_id} "
            f"({self.score}%, {self.match_level})"
        )


class Notification(models.Model):
    """A database-backed in-app notification tied to a match."""

    TYPE_MATCH_FOUND = "MATCH_FOUND"
    TYPE_CLAIM_REQUESTED = "CLAIM_REQUESTED"
    TYPE_CLAIM_ACCEPTED = "CLAIM_ACCEPTED"
    TYPE_CLAIM_REJECTED = "CLAIM_REJECTED"
    TYPE_CONTACT_CONSENT_RECEIVED = "CONTACT_CONSENT_RECEIVED"
    TYPE_CONTACT_SHARED = "CONTACT_SHARED"
    TYPE_HANDOVER_MARKED = "HANDOVER_MARKED"
    TYPE_RECOVERY_COMPLETED = "RECOVERY_COMPLETED"
    TYPE_CLAIM_CANCELLED = "CLAIM_CANCELLED"
    NOTIFICATION_TYPES = [
        (TYPE_MATCH_FOUND, "Match found"),
        (TYPE_CLAIM_REQUESTED, "Claim requested"),
        (TYPE_CLAIM_ACCEPTED, "Claim accepted"),
        (TYPE_CLAIM_REJECTED, "Claim rejected"),
        (TYPE_CONTACT_CONSENT_RECEIVED, "Contact consent received"),
        (TYPE_CONTACT_SHARED, "Contact shared"),
        (TYPE_HANDOVER_MARKED, "Handover marked"),
        (TYPE_RECOVERY_COMPLETED, "Recovery completed"),
        (TYPE_CLAIM_CANCELLED, "Claim cancelled"),
    ]

    recipient = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="notifications"
    )
    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="notifications"
    )
    notification_type = models.CharField(max_length=30, choices=NOTIFICATION_TYPES)
    title = models.CharField(max_length=180)
    message = models.TextField(blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "match", "notification_type"],
                name="unique_recipient_match_notification_type",
            ),
        ]
        indexes = [
            models.Index(fields=["recipient"]),
            models.Index(fields=["match"]),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.notification_type} -> {self.recipient}"
