"""Website views.  Thin HTTP layer: all business logic is in services."""

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from reports.forms import RegisterForm, ReportForm
from reports.models import Match, Notification, Report
from reports.services import notifications as notification_service
from reports.services import workflow


def home(request):
    return render(request, "home.html")


def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Welcome to Trackify! Your account is ready.")
        return redirect("dashboard")
    return render(request, "registration/register.html", {"form": form})


def _visible_matches(user):
    """Matches the user may see.  FOUND owners never see SUGGESTED."""
    if user.is_staff:
        return Match.objects.all()
    return Match.objects.filter(
        Q(lost_report__reporter=user)
        | (
            Q(found_report__reporter=user)
            & ~Q(status=Match.STATUS_SUGGESTED)
        )
    )


@login_required
def dashboard(request):
    user = request.user
    reports = Report.objects.filter(reporter=user)
    matches = Match.objects.filter(
        lost_report__reporter=user, status=Match.STATUS_SUGGESTED
    )
    awaiting = Match.objects.filter(
        found_report__reporter=user, status=Match.STATUS_CLAIM_REQUESTED
    )
    completed = Match.objects.filter(
        Q(lost_report__reporter=user) | Q(found_report__reporter=user),
        status=Match.STATUS_COMPLETED,
    )
    context = {
        "stats": {
            "total": reports.count(),
            "lost": reports.filter(report_type=Report.TYPE_LOST).count(),
            "found": reports.filter(report_type=Report.TYPE_FOUND).count(),
            "potential": matches.count(),
            "awaiting": awaiting.count(),
            "completed": completed.count(),
        },
        "recent_reports": reports[:5],
        "activity": notification_service.notifications_for(user)[:6],
    }
    return render(request, "dashboard.html", context)


@login_required
def report_create(request):
    form = ReportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        report = form.save(commit=False)
        report.reporter = request.user
        report.status = Report.STATUS_OPEN
        try:
            result = workflow.process_new_report(
                report, form.cleaned_data.get("image") or None
            )
        except Exception as exc:  # noqa: BLE001 - invalid image etc.
            form.add_error("image", getattr(exc, "messages", [str(exc)]))
        else:
            return render(
                request,
                "reports/report_success.html",
                {"result": result, "report": result["report"]},
            )
    return render(request, "reports/report_form.html", {"form": form})


@login_required
def my_reports(request):
    reports = Report.objects.filter(reporter=request.user).order_by(
        "-created_at"
    )
    return render(request, "reports/report_list.html", {"reports": reports})


@login_required
def report_detail(request, pk):
    report = get_object_or_404(Report, pk=pk)
    if report.reporter_id != request.user.id and not request.user.is_staff:
        raise Http404
    return render(request, "reports/report_detail.html", {"report": report})


@login_required
def match_list(request):
    matches = _visible_matches(request.user).select_related(
        "lost_report", "found_report"
    ).order_by("-score", "created_at")
    return render(request, "matches/match_list.html", {"matches": matches})


def _get_visible_match(request, pk):
    match = get_object_or_404(
        Match.objects.select_related(
            "lost_report__reporter", "found_report__reporter"
        ),
        pk=pk,
    )
    if not _visible_matches(request.user).filter(pk=match.pk).exists():
        raise Http404
    return match


@login_required
def match_detail(request, pk):
    match = _get_visible_match(request, pk)
    user = request.user
    is_owner = match.lost_report.reporter_id == user.id
    is_finder = match.found_report.reporter_id == user.id
    status = match.status
    S = Match

    my_consent = None
    if is_owner:
        my_consent = match.owner_contact_consent
    elif is_finder:
        my_consent = match.finder_contact_consent
    both_consented = (
        match.owner_contact_consent and match.finder_contact_consent
    )
    contacts = None
    if (
        (is_owner or is_finder)
        and both_consented
        and status in (
            S.STATUS_CONTACT_SHARED, S.STATUS_HANDOVER_PENDING,
            S.STATUS_COMPLETED,
        )
    ):
        try:
            contacts = workflow.get_shared_contacts(match, user)
        except workflow.WorkflowError:
            contacts = None

    actions = {
        "claim": is_owner and status == S.STATUS_SUGGESTED,
        "decline": is_owner and status == S.STATUS_SUGGESTED,
        "respond": is_finder and status == S.STATUS_CLAIM_REQUESTED,
        "consent": (is_owner or is_finder)
        and status in (S.STATUS_APPROVED, S.STATUS_CONTACT_SHARED)
        and not my_consent,
        "mark_handover": is_finder and status == S.STATUS_CONTACT_SHARED,
        "confirm_receipt": is_owner and status == S.STATUS_HANDOVER_PENDING,
        "cancel": (is_owner or is_finder) and status in (
            S.STATUS_CLAIM_REQUESTED, S.STATUS_APPROVED,
            S.STATUS_CONTACT_SHARED,
        ),
    }
    context = {
        "match": match,
        "lost": match.lost_report,
        "found": match.found_report,
        "is_owner": is_owner,
        "is_finder": is_finder,
        "is_staff_view": user.is_staff and not (is_owner or is_finder),
        # Claim answer is for the finder (and staff) only.
        "show_claim_answer": (is_finder or user.is_staff)
        and bool(match.claim_answer),
        "show_question": is_owner or is_finder or user.is_staff,
        "contacts": contacts,
        "actions": actions,
        "attribute_scores": match.attribute_scores or {},
    }
    return render(request, "matches/match_detail.html", context)


def _run_action(request, pk, action):
    """Run a workflow call, translating WorkflowError into a message."""
    match = _get_visible_match(request, pk)
    try:
        action(match)
    except workflow.WorkflowError as exc:
        messages.error(request, exc.message)
        return redirect("match-detail", pk=pk)
    return None


@login_required
@require_POST
def match_claim(request, pk):
    answer = request.POST.get("answer", "")
    response = _run_action(
        request, pk,
        lambda m: workflow.claim_match(m, request.user, answer),
    )
    if response is None:
        messages.success(request, "Your answer was sent to the finder.")
    return response or redirect("match-detail", pk=pk)


@login_required
@require_POST
def match_decline(request, pk):
    response = _run_action(
        request, pk, lambda m: workflow.decline_match(m, request.user)
    )
    if response is None:
        messages.info(request, "Suggestion declined.")
        return redirect("match-list")
    return response


@login_required
@require_POST
def match_respond(request, pk):
    decision = request.POST.get("decision", "")
    response = _run_action(
        request, pk,
        lambda m: workflow.respond_to_claim(m, request.user, decision),
    )
    if response is None:
        past = {"accept": "accepted", "reject": "rejected"}.get(decision, "updated")
        messages.success(request, f"Claim {past}.")
    return response or redirect("match-detail", pk=pk)


@login_required
@require_POST
def match_consent(request, pk):
    note = request.POST.get("contact_note", "")
    response = _run_action(
        request, pk,
        lambda m: workflow.give_contact_consent(
            m, request.user, True, note
        ),
    )
    if response is None:
        messages.success(request, "Your consent to share contacts was saved.")
    return response or redirect("match-detail", pk=pk)


@login_required
@require_POST
def match_handover(request, pk):
    response = _run_action(
        request, pk, lambda m: workflow.mark_handover(m, request.user)
    )
    if response is None:
        messages.success(request, "Handover marked. The owner was notified.")
    return response or redirect("match-detail", pk=pk)


@login_required
@require_POST
def match_confirm(request, pk):
    response = _run_action(
        request, pk, lambda m: workflow.confirm_receipt(m, request.user)
    )
    if response is None:
        messages.success(request, "Recovery completed. Congratulations!")
    return response or redirect("match-detail", pk=pk)


@login_required
@require_POST
def match_cancel(request, pk):
    response = _run_action(
        request, pk, lambda m: workflow.cancel_match(m, request.user)
    )
    if response is None:
        messages.info(request, "The claim was cancelled.")
    return response or redirect("match-detail", pk=pk)


@login_required
def notification_list(request):
    items = notification_service.notifications_for(request.user)
    return render(
        request, "notifications/notification_list.html",
        {"notifications": items},
    )


@login_required
@require_POST
def notification_read(request, pk):
    notification = get_object_or_404(
        Notification, pk=pk, recipient=request.user
    )
    notification_service.mark_read(notification, request.user)
    return redirect("notification-list")


@login_required
@require_POST
def notification_read_all(request):
    notification_service.mark_all_read(request.user)
    return redirect("notification-list")
