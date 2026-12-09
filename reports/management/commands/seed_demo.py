"""Seed demo users and reports through the real fraud and matching services."""

import io
import secrets
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from django.utils import timezone
from PIL import Image, ImageDraw

from reports.models import Match, Report
from reports.services import workflow

OWNER = "demo_owner"
FINDER = "demo_finder"


def make_photo(variant=0, base=(25, 25, 30)):
    """Generate a small phone-like picture; ``variant`` adds slight noise."""
    img = Image.new("RGB", (160, 220), (210, 210, 205))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((35, 15, 125, 205), radius=12, fill=base)
    draw.rectangle((45, 40, 115, 170), fill=(70, 90, 140))
    draw.ellipse((72, 178, 88, 194), fill=(120, 120, 125))
    draw.rectangle((50, 45, 80, 70), fill=(200, 160, 60))
    if variant:
        draw.rectangle((100, 100 + variant, 108, 108 + variant), fill=(90, 110, 160))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def make_other_photo():
    img = Image.new("RGB", (160, 220), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 150, 60), fill=(200, 30, 30))
    draw.ellipse((40, 90, 120, 200), fill=(30, 160, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class Command(BaseCommand):
    help = "Create demo users and reports using the real matching and fraud services."

    def _user(self, username):
        password = secrets.token_urlsafe(12)
        user, created = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@example.com"}
        )
        if not user.email:
            user.email = f"{username}@example.com"
        user.set_password(password)
        user.save()
        return user, password, created

    def _report(self, user, report_type, photo=None, **fields):
        existing = Report.objects.filter(reporter=user, title=fields["title"]).first()
        if existing:
            self.stdout.write(f"  skipped (exists): {fields['title']}")
            return existing, None
        now = timezone.now()
        report = Report(
            reporter=user,
            report_type=report_type,
            event_datetime=now - timedelta(hours=fields.pop("hours_ago")),
            **fields,
        )
        upload = None
        if photo:
            upload = SimpleUploadedFile("demo.jpg", photo, content_type="image/jpeg")
            report.image = upload
        result = workflow.process_new_report(report, image_file=upload)
        self.stdout.write(
            f"  created {report_type} '{report.title}': fraud "
            f"{result['fraud_level']} ({result['fraud_score']}), "
            f"{len(result['matches'])} suggestion(s)"
        )
        return result["report"], result

    def handle(self, *args, **options):
        owner, owner_pw, _ = self._user(OWNER)
        finder, finder_pw, _ = self._user(FINDER)

        self.stdout.write("1. Strong smartphone pair (with similar photos)")
        self._report(
            owner, "LOST", make_photo(0),
            title="Lost black Samsung Galaxy phone in library",
            description="Black Samsung Galaxy smartphone with a cracked corner "
            "and a blue protective case, lost while studying on the second floor.",
            category="ELECTRONICS", brand_model="Samsung Galaxy S21",
            color="black", distinctive_features="blue case, small crack on top corner, space sticker",
            location="Main Library second floor", hours_ago=48,
        )
        self._report(
            finder, "FOUND", make_photo(2),
            title="Found black Samsung smartphone near library",
            description="Black Samsung smartphone in a blue case found on a desk "
            "on the second floor of the library, small crack on the corner.",
            category="ELECTRONICS", brand_model="Samsung Galaxy",
            color="black", distinctive_features="blue case, crack on corner",
            location="Library second floor",
            verification_question="What sticker is on the back of the phone case?",
            hours_ago=24,
        )

        self.stdout.write("2. Weaker text-only pair")
        self._report(
            owner, "LOST",
            title="Lost brown leather wallet",
            description="Brown leather wallet with student card inside, lost "
            "around the cafeteria during lunch.",
            category="ACCESSORIES", color="brown",
            location="Cafeteria", hours_ago=30,
        )
        self._report(
            finder, "FOUND",
            title="Found leather wallet",
            description="Wallet with a few cards inside, found on a table in the "
            "food court after lunch hour.",
            category="ACCESSORIES",
            location="Student center food court",
            verification_question="Which card is at the front of the wallet?",
            hours_ago=20,
        )

        self.stdout.write("3. Different categories (must not match)")
        self._report(
            owner, "LOST",
            title="Lost house keys with red keychain",
            description="Set of three keys on a red keychain lost near the gym entrance.",
            category="KEYS", color="red", location="Gym entrance", hours_ago=26,
        )
        self._report(
            finder, "FOUND", make_other_photo(),
            title="Found calculus textbook",
            description="Calculus textbook with a red cover found near the gym entrance.",
            category="BOOKS", color="red", location="Gym entrance",
            verification_question="Whose name is written inside the cover?",
            hours_ago=10,
        )

        self.stdout.write("4. Found event earlier than lost event (excluded)")
        self._report(
            owner, "LOST",
            title="Lost grey laptop backpack",
            description="Grey backpack with a laptop compartment lost on the shuttle bus.",
            category="BAGS", color="grey", location="Shuttle bus stop", hours_ago=12,
        )
        self._report(
            finder, "FOUND",
            title="Found grey backpack at bus stop",
            description="Grey backpack with a laptop compartment found at the shuttle bus stop.",
            category="BAGS", color="gray", location="Shuttle bus stop",
            verification_question="What is clipped to the zipper?",
            hours_ago=72,
        )

        self.stdout.write("5. Copied photo scenario (fraud rules)")
        self._report(
            owner, "FOUND", make_photo(2),
            title="Found black phone (copied photo)",
            description="Black phone found somewhere on campus. Message me on "
            "WhatsApp +1 555 010 7788 to claim it.",
            category="ELECTRONICS", color="black", location="Campus",
            verification_question="What colour is the case?", hours_ago=5,
        )

        self.stdout.write("\nMatches in the database:")
        for m in Match.objects.select_related("lost_report", "found_report").order_by("id"):
            self.stdout.write(
                f"  #{m.pk} {m.score} {m.match_level} {m.status}: "
                f"'{m.lost_report.title}' <-> '{m.found_report.title}'"
            )
        flagged = Report.objects.filter(
            fraud_level=Report.FRAUD_HIGH, fraud_reviewed=False
        ).count()
        self.stdout.write(f"Reports awaiting staff fraud review: {flagged}")

        self.stdout.write(self.style.SUCCESS("\nDemo credentials (regenerated on every run):"))
        self.stdout.write(f"  {OWNER} / {owner_pw}")
        self.stdout.write(f"  {FINDER} / {finder_pw}")
