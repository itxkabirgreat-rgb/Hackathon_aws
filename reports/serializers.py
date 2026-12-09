"""DRF serializers for the Trackify REST API.

Serializers only validate input and shape output.  All business logic
lives in reports/services/ and both the website and this API call the
very same services.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from reports.models import Match, Notification, Report
from reports.services import images as image_service

User = get_user_model()

MAX_IMAGE_BYTES = image_service.MAX_UPLOAD_BYTES


def _not_future(value):
    if value and value > timezone.now():
        raise serializers.ValidationError(
            "event_datetime cannot be in the future."
        )
    return value


class UserSerializer(serializers.ModelSerializer):
    """Safe user data: never exposes password hashes."""

    class Meta:
        model = User
        fields = ("id", "username", "email", "first_name", "last_name")
        read_only_fields = ("id",)


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    first_name = serializers.CharField(max_length=150, required=False,
                                       allow_blank=True, default="")
    last_name = serializers.CharField(max_length=150, required=False,
                                      allow_blank=True, default="")

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("A user with that username "
                                              "already exists.")
        return value

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "A user with that email address already exists."
            )
        return value

    def validate_password(self, value):
        try:
            validate_password(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(list(exc.messages))
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data["username"],
            email=validated_data["email"].lower(),
            password=validated_data["password"],
            first_name=validated_data.get("first_name", ""),
            last_name=validated_data.get("last_name", ""),
        )


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)


# --------------------------------------------------------------- reports
class ReportSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Report
        fields = (
            "id", "report_type", "title", "description", "category",
            "brand_model", "color", "distinctive_features", "location",
            "event_datetime", "image", "image_url",
            "verification_question", "status",
            "fraud_score", "fraud_level", "fraud_reasons",
            "fraud_reviewed", "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "status", "fraud_score", "fraud_level", "fraud_reasons",
            "fraud_reviewed", "created_at", "updated_at",
        )

    def get_image_url(self, obj):
        request = self.context.get("request")
        if not obj.image or request is None:
            return None
        return request.build_absolute_uri(obj.image.url)

    def validate_event_datetime(self, value):
        return _not_future(value)

    def validate_image(self, value):
        if value is None:
            return value
        if value.size and value.size > MAX_IMAGE_BYTES:
            raise serializers.ValidationError(
                "Image file exceeds the 5 MB upload limit."
            )
        return value

    def validate(self, attrs):
        report_type = attrs.get("report_type")
        question = attrs.get("verification_question", "")
        if report_type == Report.TYPE_FOUND and not question:
            raise serializers.ValidationError(
                {"verification_question":
                 "A found report requires a verification question."}
            )
        if report_type == Report.TYPE_LOST:
            attrs["verification_question"] = ""
        return attrs


class ReportCreateResponseSerializer(serializers.Serializer):
    """Envelope returned after report creation: report + suggestions."""

    report = ReportSerializer(read_only=True)
    suggestions = serializers.SerializerMethodField()
    fraud_level = serializers.CharField(read_only=True)
    fraud_score = serializers.IntegerField(read_only=True)
    fraud_reasons = serializers.JSONField(read_only=True)
    awaiting_staff_review = serializers.BooleanField(read_only=True)
    matching_failed = serializers.BooleanField(read_only=True)
    message = serializers.CharField(read_only=True)

    def get_suggestions(self, obj):
        request = self.context.get("request")
        serializer = MatchListSerializer(
            obj.get("matches", []), many=True, context={"request": request}
        )
        return serializer.data


# --------------------------------------------------------------- matches
class ReportSummarySerializer(serializers.ModelSerializer):
    """Public-safe item summary (no contact data, no private answers)."""

    class Meta:
        model = Report
        fields = (
            "id", "report_type", "title", "category", "brand_model",
            "color", "location", "event_datetime", "status", "image_url",
        )

    image_url = serializers.SerializerMethodField()

    def get_image_url(self, obj):
        request = self.context.get("request")
        if not obj.image or request is None:
            return None
        return request.build_absolute_uri(obj.image.url)


class MatchListSerializer(serializers.ModelSerializer):
    lost_item = ReportSummarySerializer(source="lost_report", read_only=True)
    found_item = ReportSummarySerializer(source="found_report", read_only=True)

    class Meta:
        model = Match
        fields = (
            "id", "score", "match_level", "status",
            "matching_reasons", "confidence_note", "created_at",
            "lost_item", "found_item",
        )


class _MatchDetailBase(MatchListSerializer):
    attribute_scores = serializers.JSONField(read_only=True)


class MatchLostOwnerSerializer(_MatchDetailBase):
    """LOST owner view: safe found-item details + verification question."""

    verification_question = serializers.CharField(
        source="found_report.verification_question", read_only=True
    )
    my_role = serializers.SerializerMethodField()

    class Meta(_MatchDetailBase.Meta):
        fields = _MatchDetailBase.Meta.fields + (
            "verification_question", "my_role",
        )

    def get_my_role(self, _obj):
        return "LOST_OWNER"


class MatchFinderSerializer(_MatchDetailBase):
    """FINDER view: sees the owner's verification answer after submission."""

    verification_question = serializers.CharField(
        source="found_report.verification_question", read_only=True
    )
    claim_answer = serializers.SerializerMethodField()
    my_role = serializers.SerializerMethodField()

    class Meta(_MatchDetailBase.Meta):
        fields = _MatchDetailBase.Meta.fields + (
            "verification_question", "claim_answer", "my_role",
        )

    def get_claim_answer(self, obj):
        if obj.claim_requested_at:
            return obj.claim_answer
        return None

    def get_my_role(self, _obj):
        return "FINDER"


class MatchStaffSerializer(_MatchDetailBase):
    """Staff view: full match internals for review."""

    claim_answer = serializers.CharField(read_only=True)
    claim_requested_at = serializers.DateTimeField(read_only=True)
    claim_fraud_score = serializers.IntegerField(read_only=True)
    claim_fraud_level = serializers.CharField(read_only=True)
    claim_fraud_reasons = serializers.JSONField(read_only=True)
    claim_fraud_reviewed = serializers.BooleanField(read_only=True)
    owner_contact_consent = serializers.BooleanField(read_only=True)
    finder_contact_consent = serializers.BooleanField(read_only=True)
    owner_contact_note = serializers.CharField(read_only=True)
    finder_contact_note = serializers.CharField(read_only=True)
    finder_handed_over_at = serializers.DateTimeField(read_only=True)
    owner_received_at = serializers.DateTimeField(read_only=True)
    lost_reporter = serializers.CharField(
        source="lost_report.reporter.username", read_only=True
    )
    found_reporter = serializers.CharField(
        source="found_report.reporter.username", read_only=True
    )

    class Meta(_MatchDetailBase.Meta):
        fields = _MatchDetailBase.Meta.fields + (
            "claim_answer", "claim_requested_at",
            "claim_fraud_score", "claim_fraud_level",
            "claim_fraud_reasons", "claim_fraud_reviewed",
            "owner_contact_consent", "finder_contact_consent",
            "owner_contact_note", "finder_contact_note",
            "finder_handed_over_at", "owner_received_at",
            "lost_reporter", "found_reporter",
        )


class ContactSerializer(serializers.Serializer):
    """Shared contact payload, only valid after mutual consent."""

    owner = serializers.DictField(read_only=True)
    finder = serializers.DictField(read_only=True)


# ---------------------------------------------------------- notifications
class NotificationSerializer(serializers.ModelSerializer):
    match_id = serializers.IntegerField(source="match.id", read_only=True)
    match_title = serializers.CharField(
        source="match.lost_report.title", read_only=True
    )

    class Meta:
        model = Notification
        fields = (
            "id", "notification_type", "title", "message",
            "is_read", "created_at", "match_id", "match_title",
        )
