"""Donation receipts: once the tax office's notice is set, every January one collective
receipt per supporter for what arrived the year before (send_donation_receipts). After
the official template (Sammelbestätigung über Geldzuwendungen/Mitgliedsbeiträge), always
in German, as the tax office reads it."""

from datetime import date
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import Donation, DonationReceipt

FONTS = Path(__file__).resolve().parent / "fonts"
NOTICE_60A = "60a"
NOTICE_EXEMPTION = "exemption"


def notice_date():
    value = settings.SUPPORTERS_TAX_NOTICE_DATE
    return date.fromisoformat(value) if value else None


def enabled():
    """Whether receipts may be made: the tax office's notice and the association's
    address are set."""
    needed = [settings.ASSOCIATION_ADDRESS, notice_date(), settings.SUPPORTERS_TAX_OFFICE,
              settings.SUPPORTERS_TAX_NUMBER, settings.SUPPORTERS_PURPOSES]
    if settings.SUPPORTERS_TAX_NOTICE == NOTICE_EXEMPTION:
        needed.append(settings.SUPPORTERS_TAX_PERIOD)
    return settings.SUPPORTERS_TAX_NOTICE in (NOTICE_60A, NOTICE_EXEMPTION) and all(needed)


def receiptable(year):
    """The donations of `year` no receipt covers yet, from the notice's date on. Only who
    gave their address gets one: a receipt names it."""
    return Donation.objects.filter(
        received_on__year=year, received_on__gte=notice_date(), receipt=None,
    ).exclude(supporter__street="").exclude(supporter__town="")


def make_receipts(year):
    """A receipt per supporter with donations of `year` not confirmed yet. Returns the new ones."""
    made = []
    supporter_ids = receiptable(year).values_list("supporter", flat=True).distinct()
    for supporter_id in supporter_ids:
        with transaction.atomic():
            donations = receiptable(year).select_for_update().filter(supporter_id=supporter_id)
            total = donations.aggregate(total=Sum("amount"))["total"]
            if not total:
                continue
            count = DonationReceipt.objects.filter(year=year).count()
            receipt = DonationReceipt.objects.create(
                supporter_id=supporter_id, year=year, number=f"{year}-{count + 1:04d}", total=total,
            )
            donations.update(receipt=receipt)
        made.append(receipt)
    return made


# Amounts in words, as the receipt needs them

_ONES = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf",
         "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"]
_TENS = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]


def _below_thousand(n):
    hundreds, rest = divmod(n, 100)
    text = (("ein" if hundreds == 1 else _ONES[hundreds]) + "hundert") if hundreds else ""
    if rest >= 20:
        tens, ones = divmod(rest, 10)
        text += (("ein" if ones == 1 else _ONES[ones]) + "und" if ones else "") + _TENS[tens]
    elif rest:
        text += _ONES[rest]
    return text


def number_words(n):
    """A whole number below a million in German words, as one word: 1021 → eintausendeinundzwanzig."""
    if n == 0:
        return "null"
    thousands, rest = divmod(n, 1000)
    text = ""
    if thousands:
        prefix = _below_thousand(thousands)
        text = (prefix[:-1] if prefix.endswith("eins") else prefix) + "tausend"
    return text + _below_thousand(rest)


def amount_words(amount):
    euros = int(amount)
    cents = int((amount - euros) * 100)
    text = f"{number_words(euros)} Euro"
    return f"{text} und {number_words(cents)} Cent" if cents else text


def euro(amount):
    return f"{amount:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _date(day):
    return day.strftime("%d.%m.%Y")


# The PDF

def pdf(receipt):
    """The receipt as a PDF, in bytes."""
    from fpdf import FPDF

    supporter = receipt.supporter
    donations = list(receipt.donations.order_by("received_on"))
    purposes = settings.SUPPORTERS_PURPOSES
    office, number, day = settings.SUPPORTERS_TAX_OFFICE, settings.SUPPORTERS_TAX_NUMBER, _date(notice_date())

    doc = FPDF(format="A4")
    doc.set_margins(20, 18, 20)
    doc.set_auto_page_break(True, margin=18)
    doc.add_font("Lato", "", FONTS / "Lato-Regular.ttf")
    doc.add_font("Lato", "B", FONTS / "Lato-Bold.ttf")

    def text(content, size=10, style="", gap=2):
        doc.set_font("Lato", style, size)
        doc.multi_cell(0, size * 0.5, content, new_x="LMARGIN", new_y="NEXT")
        doc.ln(gap)

    def label(content):
        text(content, size=8, gap=1)

    doc.add_page()
    label("Aussteller (Bezeichnung und Anschrift der steuerbegünstigten Einrichtung)")
    text("\n".join([settings.ASSOCIATION_NAME, *settings.ASSOCIATION_ADDRESS]), gap=5)
    text("Sammelbestätigung über Geldzuwendungen/Mitgliedsbeiträge", size=14, style="B", gap=1)
    text(
        "im Sinne des § 10b des Einkommensteuergesetzes an eine der in § 5 Abs. 1 Nr. 9 des "
        "Körperschaftsteuergesetzes bezeichneten Körperschaften, Personenvereinigungen oder Vermögensmassen",
        size=9, gap=5,
    )
    label("Name und Anschrift des Zuwendenden")
    text("\n".join([supporter.name, *supporter.address_lines]), gap=5)

    doc.set_font("Lato", "", 9)
    with doc.table(col_widths=(25, 50, 25), text_align="LEFT", line_height=6) as table:
        table.row(["Gesamtbetrag der Zuwendung – in Ziffern –", "– in Buchstaben –", "Zeitraum der Sammelbestätigung"])
        table.row([euro(receipt.total), amount_words(receipt.total), f"01.01.{receipt.year} – 31.12.{receipt.year}"])
    doc.ln(5)

    if settings.SUPPORTERS_TAX_NOTICE == NOTICE_EXEMPTION:
        text(
            f"Wir sind wegen Förderung {purposes} nach dem Freistellungsbescheid bzw. nach der Anlage zum "
            f"Körperschaftsteuerbescheid des Finanzamtes {office}, StNr. {number}, vom {day} für den letzten "
            f"Veranlagungszeitraum {settings.SUPPORTERS_TAX_PERIOD} nach § 5 Abs. 1 Nr. 9 des "
            "Körperschaftsteuergesetzes von der Körperschaftsteuer und nach § 3 Nr. 6 des Gewerbesteuergesetzes "
            "von der Gewerbesteuer befreit."
        )
    else:
        text(
            "Die Einhaltung der satzungsmäßigen Voraussetzungen nach den §§ 51, 59, 60 und 61 AO wurde vom "
            f"Finanzamt {office}, StNr. {number}, mit Bescheid vom {day} nach § 60a AO gesondert festgestellt. "
            f"Wir fördern nach unserer Satzung die Förderung {purposes}."
        )
    text(f"Es wird bestätigt, dass die Zuwendung nur zur Förderung {purposes} verwendet wird.")
    text(
        "Es wird bestätigt, dass über die in der Gesamtsumme enthaltenen Zuwendungen keine weiteren "
        "Bestätigungen, weder formelle Zuwendungsbestätigungen noch Beitragsquittungen oder ähnliches "
        "ausgestellt wurden und werden."
    )
    text("Ob es sich um den Verzicht auf Erstattung von Aufwendungen handelt, ist der Anlage zur "
         "Sammelbestätigung zu entnehmen.", gap=8)

    town = settings.ASSOCIATION_ADDRESS[-1].split(" ", 1)[-1] if settings.ASSOCIATION_ADDRESS else ""
    text(f"{town}, {_date(timezone.localdate())}", gap=1)
    if settings.SUPPORTERS_SIGNER:
        text(settings.SUPPORTERS_SIGNER, gap=1)
    label("(Ort, Datum und Unterschrift des Zuwendungsempfängers) – Diese Bestätigung wurde maschinell "
          f"erstellt und ist ohne Unterschrift gültig. Nummer {receipt.number}")
    doc.ln(6)
    label(
        "Hinweis: Wer vorsätzlich oder grob fahrlässig eine unrichtige Zuwendungsbestätigung erstellt oder "
        "veranlasst, dass Zuwendungen nicht zu den in der Zuwendungsbestätigung angegebenen steuerbegünstigten "
        "Zwecken verwendet werden, haftet für die entgangene Steuer (§ 10b Abs. 4 EStG, § 9 Abs. 3 KStG, "
        "§ 9 Nr. 5 GewStG).\n"
        "Diese Bestätigung wird nicht als Nachweis für die steuerliche Berücksichtigung der Zuwendung "
        "anerkannt, wenn das Datum des Freistellungsbescheides länger als 5 Jahre bzw. das Datum der "
        "Feststellung der Einhaltung der satzungsmäßigen Voraussetzungen nach § 60a Abs. 1 AO länger als "
        "3 Jahre seit Ausstellung des Bescheides zurückliegt (§ 63 Abs. 5 AO)."
    )

    doc.add_page()
    text(f"Anlage zur Sammelbestätigung Nr. {receipt.number}", size=12, style="B", gap=4)
    doc.set_font("Lato", "", 9)
    with doc.table(col_widths=(18, 36, 28, 18), text_align=("LEFT", "LEFT", "LEFT", "RIGHT"), line_height=6) as table:
        table.row(["Datum der Zuwendung", "Art der Zuwendung (Geldzuwendung/Mitgliedsbeitrag)",
                   "Verzicht auf die Erstattung von Aufwendungen (ja/nein)", "Betrag"])
        for donation in donations:
            table.row([_date(donation.received_on), donation.get_kind_display(), "nein", euro(donation.amount)])
        table.row(["Gesamtsumme", "", "", euro(receipt.total)])
    return bytes(doc.output())
