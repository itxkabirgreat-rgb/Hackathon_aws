"""REST API views for Trackify.

Thin HTTP wrappers.  Every state transition is delegated to
reports/services/workflow.py - there is zero duplicated business logic
here.
"""

from django.contrib.auth import authenticate
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from reports import permissions as app_permissions
from reports import serializers as app_serializers
from reports.models import Match, Notification, Report
from reports.services import notifications as notification_service
from reports.services import workflow


def _client_token(user):
    token, _created = Token.objects.get_or_create(user=user)
    return token.key


def _error(exc):
    """Map a WorkflowError to 403 (permission) or 400 (invalid state)."""
    http = (
        status.HTTP_403_FORBIDDEN
        if exc.code == "forbidden"
        else status.HTTP_400_BAD_REQUEST
    )
    return Response({"detail": exc.message, "code": exc.code}, status=http)


def _workflow_response(request, match):
    """Serialize a match after an action, honouring the caller's role."""
    user = request.user
    if user.is_staff:
        serializer = app_serializers.MatchStaffSerializer
    elif match.lost_report.reporter_id == user.id:
        serializer = app_serializers.MatchLostOwnerSerializer
    else:
        serializer = app_serializers.MatchFinderSerializer
    return serializer(match, context={"request": request}).data


# ------------------------------------------------------------------ auth
class RegisterView(APIView):
    """Create an account and return a DRF token + safe user data."""

    permission_classes = [AllowAny]

    @extend_schema(
        request=app_serializers.RegisterSerializer,
        responses={201: None, 400: None},
    )
    def post(self, request):
        serializer = app_serializers.RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            {
                "token": _client_token(user),
                "user": app_serializers.UserSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    """Exchange credentials for a DRF token."""

    permission_classes = [AllowAny]

    @extend_schema(
        request=app_serializers.LoginSerializer,
        responses={200: None, 400: None},
    )
    def post(self, request):
        serializer = app_serializers.LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
        if user is None:
            return Response(
                {"detail": "Invalid username or password."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {
                "token": _client_token(user),
                "user": app_serializers.UserSerializer(user).data,
            }
        )


class LogoutView(APIView):
    """Delete the caller's DRF token."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        if request.auth is not None:
            request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------- reports
class ReportListCreateView(APIView):
    """GET: the authenticated user's reports.  POST: create a report.

    Creation runs the real pipeline: image validation (hash, histogram,
    EXIF strip), fraud evaluation and immediate matching.  The response
    includes the freshly generated suggestions, or an explanation when
    the report was flagged for staff review.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: app_serializers.ReportSerializer(many=True)})
    def get(self, request):
        reports = Report.objects.filter(reporter=request.user)
        return Response(
            app_serializers.ReportSerializer(
                reports, many=True, context={"request": request}
            ).data
        )

    @extend_schema(
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {},
            }
        },
        responses={201: app_serializers.ReportCreateResponseSerializer,
                   400: None},
    )
    def post(self, request):
        serializer = app_serializers.ReportSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)

        image_file = request.FILES.get("image")
        data = dict(serializer.validated_data)
        data.pop("image", None)
        report = Report(reporter=request.user, **data)
        try:
            result = workflow.process_new_report(
                report, image_file=image_file
            )
        except DjangoValidationError as exc:
            return Response(
                {"image": exc.messages},
                status=status.HTTP_400_BAD_REQUEST,
            )

        awaiting = result["awaiting_review"]
        if awaiting:
            message = (
                "Your report was saved, but it was flagged for staff "
                "review (risk level HIGH). It will be excluded from "
                "matching until staff clears it."
            )
        elif result["matching_failed"]:
            message = (
                "Your report was saved, but the matching engine could "
                "not complete right now. Please retry matching later."
            )
        else:
            message = (
                f"Your report was saved and "
                f"{len(result['matches'])} potential match(es) were found."
            )

        # SUGGESTED matches are hidden from the finder, so only the
        # LOST owner receives them.
        suggestions = []
        if result["report"].report_type == Report.TYPE_LOST:
            suggestions = app_serializers.MatchListSerializer(
                result["matches"], many=True, context={"request": request}
            ).data

        return Response(
            {
                "report": app_serializers.ReportSerializer(
                    result["report"], context={"request": request}
                ).data,
                "suggestions": suggestions,
                "fraud_level": result["fraud_level"],
                "fraud_score": result["fraud_score"],
                "fraud_reasons": result["fraud_reasons"],
                "awaiting_staff_review": awaiting,
                "matching_failed": result["matching_failed"],
                "message": message,
            },
            status=status.HTTP_201_CREATED,
        )


class MyReportsView(APIView):
    """The user's own reports, newest first."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: app_serializers.ReportSerializer(many=True)})
    def get(self, request):
        reports = Report.objects.filter(reporter=request.user).order_by(
            "-created_at"
        )
        return Response(
            app_serializers.ReportSerializer(
                reports, many=True, context={"request": request}
            ).data
        )


class ReportDetailView(APIView):
    """Private report detail: reporter or staff only."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: app_serializers.ReportSerializer})
    def get(self, request, pk):
        try:
            report = Report.objects.get(pk=pk)
        except Report.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        checker = app_permissions.IsReporterOrStaff()
        if not checker.has_object_permission(request, self, report):
            return Response(
                {"detail": checker.message},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(
            app_serializers.ReportSerializer(
                report, context={"request": request}
            ).data
        )


# --------------------------------------------------------------- matches
class MatchListView(APIView):
    """Matches visible to the caller.

    LOST owners see their SUGGESTED matches (and every later state of
    their own matches).  FOUND owners do NOT see a match while it is
    still SUGGESTED - it only appears once a claim is REQUESTED.  Staff
    see everything.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={200: app_serializers.MatchListSerializer(many=True)}
    )
    def get(self, request):
        user = request.user
        if user.is_staff:
            queryset = Match.objects.all()
        else:
            lost_visible = Q(lost_report__reporter=user)
            found_visible = (
                Q(found_report__reporter=user)
                & ~Q(status=Match.STATUS_SUGGESTED)
            )
            queryset = Match.objects.filter(
                lost_visible | found_visible
            )
        queryset = queryset.select_related(
            "lost_report", "found_report"
        ).order_by("-score", "created_at")
        return Response(
            app_serializers.MatchListSerializer(
                queryset, many=True, context={"request": request}
            ).data
        )


def _get_match_or_404(request, pk, require_participant=True):
    try:
        match = Match.objects.select_related(
            "lost_report__reporter", "found_report__reporter"
        ).get(pk=pk)
    except Match.DoesNotExist:
        return None, None
    if require_participant:
        checker = app_permissions.IsMatchParticipant()
        if not checker.has_object_permission(request, None, match):
            return match, "forbidden"
    return match, None


class MatchDetailView(APIView):
    """Role-separated match detail.

    LOST owner / FINDER / staff each get a different serializer, so
    nobody sees data they must not see (no contact details before
    mutual consent, verification answer only for the finder).
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: app_serializers.MatchStaffSerializer})
    def get(self, request, pk):
        match, error = _get_match_or_404(request, pk)
        if match is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if error:
            return Response(
                {"detail": "Only the participants of this match can view it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        user = request.user
        if (
            not user.is_staff
            and match.found_report.reporter_id == user.id
            and match.status == Match.STATUS_SUGGESTED
        ):
            # Finders only learn about a match once a claim exists.
            return Response(status=status.HTTP_404_NOT_FOUND)
        if user.is_staff:
            serializer_cls = app_serializers.MatchStaffSerializer
        elif match.lost_report.reporter_id == user.id:
            serializer_cls = app_serializers.MatchLostOwnerSerializer
        else:
            serializer_cls = app_serializers.MatchFinderSerializer
        return Response(
            serializer_cls(match, context={"request": request}).data
        )


class _MatchActionView(APIView):
    """Base for all match workflow endpoints."""

    permission_classes = [IsAuthenticated]

    def load_match(self, request, pk):
        return _get_match_or_404(request, pk)

    def forbidden_or_missing(self, match, error):
        if match is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if error:
            return Response(
                {"detail": "Only the participants of this match can "
                           "perform this action."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return None


class ClaimView(_MatchActionView):
    """LOST owner submits the verification answer (POST {"answer": ...})."""

    @extend_schema(request={"type": "object", "properties": {}}, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        answer = request.data.get("answer", "")
        try:
            workflow.claim_match(match, request.user, answer)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class DeclineView(_MatchActionView):
    """LOST owner dismisses a suggestion."""

    @extend_schema(request=None, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        try:
            workflow.decline_match(match, request.user)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class RespondView(_MatchActionView):
    """FINDER accepts or rejects (POST {"decision": "accept"|"reject"})."""

    @extend_schema(request={"type": "object", "properties": {}}, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        decision = request.data.get("decision", "")
        try:
            workflow.respond_to_claim(match, request.user, decision)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class ContactConsentView(_MatchActionView):
    """A participant gives contact consent
    (POST {"consent": true, "contact_note": "..."})."""

    @extend_schema(request={"type": "object", "properties": {}}, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        consent = request.data.get("consent")
        note = request.data.get("contact_note", "") or ""
        if not isinstance(consent, bool):
            return Response(
                {"detail": "consent must be a boolean.", "code": "invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            workflow.give_contact_consent(match, request.user, consent, note)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class ContactsView(_MatchActionView):
    """GET shared contacts.  Requires mutual consent."""

    @extend_schema(responses={200: app_serializers.ContactSerializer})
    def get(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        try:
            contacts = workflow.get_shared_contacts(match, request.user)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(contacts)


class HandoverMarkView(_MatchActionView):
    """Finder marks the item as physically handed over."""

    @extend_schema(request=None, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        try:
            workflow.mark_handover(match, request.user)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class HandoverConfirmView(_MatchActionView):
    """Owner confirms receipt: recovery completed."""

    @extend_schema(request=None, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        try:
            workflow.confirm_receipt(match, request.user)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


class CancelView(_MatchActionView):
    """Either participant cancels an in-flight claim (pre-handover)."""

    @extend_schema(request=None, responses=None)
    def post(self, request, pk):
        match, error = self.load_match(request, pk)
        early = self.forbidden_or_missing(match, error)
        if early is not None:
            return early
        try:
            workflow.cancel_match(match, request.user)
        except workflow.WorkflowError as exc:
            return _error(exc)
        return Response(_workflow_response(request, match))


# ---------------------------------------------------------- notifications
class NotificationListView(APIView):
    """The caller's own notifications (only own records, ever)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={200: app_serializers.NotificationSerializer(many=True)}
    )
    def get(self, request):
        notifications = notification_service.notifications_for(request.user)
        return Response(
            app_serializers.NotificationSerializer(
                notifications, many=True
            ).data
        )


class NotificationReadView(APIView):
    """Mark one of the caller's own notifications as read."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: None, 403: None, 404: None})
    def post(self, request, pk):
        try:
            notification = Notification.objects.get(pk=pk)
        except Notification.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        checker = app_permissions.IsNotificationRecipient()
        if not checker.has_object_permission(request, self, notification):
            return Response(
                {"detail": checker.message},
                status=status.HTTP_403_FORBIDDEN,
            )
        notification_service.mark_read(notification, request.user)
        return Response(
            app_serializers.NotificationSerializer(notification).data
        )


class NotificationReadAllView(APIView):
    """Mark all of the caller's notifications as read."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: None})
    def post(self, request):
        count = notification_service.mark_all_read(request.user)
        return Response({"marked_read": count})
