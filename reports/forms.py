"""Website forms: input validation only, no business logic."""

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone

from reports.models import Report
from reports.services import images as image_service


class RegisterForm(forms.Form):
    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    password1 = forms.CharField(
        label="Password", widget=forms.PasswordInput, strip=False
    )
    password2 = forms.CharField(
        label="Confirm password", widget=forms.PasswordInput, strip=False
    )

    def clean_username(self):
        username = self.cleaned_data["username"]
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("A user with that username already exists.")
        return username

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError(
                "A user with that email address already exists."
            )
        return email

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        elif p1:
            candidate = User(
                username=cleaned.get("username", ""),
                email=cleaned.get("email", ""),
            )
            try:
                password_validation.validate_password(p1, candidate)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned

    def save(self):
        data = self.cleaned_data
        return User.objects.create_user(
            username=data["username"],
            email=data["email"],
            password=data["password1"],
        )


class ReportForm(forms.ModelForm):
    event_datetime = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
        ),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"],
        label="When did it happen?",
    )

    class Meta:
        model = Report
        fields = [
            "report_type", "title", "description", "category",
            "brand_model", "color", "distinctive_features", "location",
            "event_datetime", "image", "verification_question",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "distinctive_features": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "report_type": "I have...",
            "verification_question": "Private verification question",
        }
        help_texts = {
            "verification_question": (
                "Found items only. Ask something only the real owner can "
                "answer. Never put the answer in the public description."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["report_type"].choices = [
            ("LOST", "Lost an item"), ("FOUND", "Found an item"),
        ]
        for name, field in self.fields.items():
            css = (
                "form-select"
                if isinstance(field.widget, forms.Select)
                else "form-control"
            )
            field.widget.attrs.setdefault("class", css)

    def clean_event_datetime(self):
        value = self.cleaned_data["event_datetime"]
        if timezone.is_naive(value):
            value = timezone.make_aware(value)
        if value > timezone.now():
            raise ValidationError("The date and time cannot be in the future.")
        return value

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if image and hasattr(image, "seek"):
            try:
                image_service.validate_uploaded_image(image)
            except ValidationError as exc:
                raise ValidationError(exc.messages) from exc
            image.seek(0)
        return image

    def clean(self):
        cleaned = super().clean()
        rtype = cleaned.get("report_type")
        question = (cleaned.get("verification_question") or "").strip()
        if rtype == Report.TYPE_FOUND and not question:
            self.add_error(
                "verification_question",
                "A found report requires a private verification question.",
            )
        if rtype == Report.TYPE_LOST:
            cleaned["verification_question"] = ""
        return cleaned
