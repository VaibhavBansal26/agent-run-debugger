import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

CREDENTIALS_FILE = Path(settings.BASE_DIR) / ".dev-credentials"


class Command(BaseCommand):
    help = "Create (or reset) a local sign-in named 'dev' and save its password to .dev-credentials."

    def handle(self, *args, **options):
        password = secrets.token_urlsafe(12)
        user, _ = get_user_model().objects.get_or_create(username="dev")
        user.set_password(password)
        user.save()
        CREDENTIALS_FILE.write_text(f"username: dev\npassword: {password}\n")
        CREDENTIALS_FILE.chmod(0o600)
        self.stdout.write(f"Sign-in details written to {CREDENTIALS_FILE.name} (not committed).")
