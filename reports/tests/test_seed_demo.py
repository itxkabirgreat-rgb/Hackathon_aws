"""seed_demo runs through the real services and is safe to rerun."""

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command

from reports.models import Match, Report


@pytest.mark.django_db
def test_seed_demo_is_idempotent(capsys):
    call_command("seed_demo")
    first_reports = Report.objects.count()
    first_matches = Match.objects.count()
    assert User.objects.filter(username__in=["demo_owner", "demo_finder"]).count() == 2
    assert first_reports == 9
    assert first_matches >= 1
    assert Report.objects.filter(fraud_level="HIGH").exists()

    call_command("seed_demo")
    assert Report.objects.count() == first_reports
    assert Match.objects.count() == first_matches
    out = capsys.readouterr().out
    assert "demo_owner /" in out
