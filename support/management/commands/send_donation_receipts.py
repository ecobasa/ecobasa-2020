from django.core.management.base import BaseCommand
from django.utils import timezone

from support import emails, receipts


class Command(BaseCommand):
    help = (
        "Make and send the donation receipts of a year, last year by default (run in January). "
        "Nothing until the tax office's notice is set."
    )

    def add_arguments(self, parser):
        parser.add_argument("--year", type=int, default=timezone.localdate().year - 1)

    def handle(self, *args, year, **options):
        if not receipts.enabled():
            self.stdout.write("Receipts are off: the tax office's notice is not set (see SUPPORTERS_TAX_* settings).")
            return
        made = receipts.make_receipts(year)
        for receipt in made:
            emails.send_receipt(receipt)
        self.stdout.write(f"Sent {len(made)} receipt(s) for {year}.")
