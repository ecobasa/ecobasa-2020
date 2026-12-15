from decimal import Decimal

import django.core.validators
import django.db.models.deletion
import django_countries.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("support", "0002_regulardonation_stripe"),
    ]

    operations = [
        # A regular donation becomes a supporting membership
        migrations.RenameModel(old_name="RegularDonation", new_name="Membership"),
        migrations.RenameField(model_name="membership", old_name="created_at", new_name="applied_at"),
        migrations.AlterModelOptions(name="membership", options={"ordering": ["-applied_at"]}),
        migrations.AlterField(
            model_name="membership", name="supporter",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE, related_name="memberships", to="support.supporter",
            ),
        ),
        migrations.AlterField(
            model_name="membership", name="amount",
            field=models.DecimalField(
                decimal_places=2, max_digits=8,
                validators=[django.core.validators.MinValueValidator(Decimal("1.00"))],
                verbose_name="Contribution in euros",
            ),
        ),
        migrations.AddField(
            model_name="membership", name="payment",
            field=models.CharField(
                choices=[("online", "Online: card or SEPA direct debit"), ("standing_order", "Standing order")],
                default="online", max_length=20, verbose_name="How you pay",
            ),
        ),
        migrations.AddField(
            model_name="membership", name="bank_details_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        # The address, for a membership and for donation receipts
        migrations.AddField(
            model_name="supporter", name="street",
            field=models.CharField(blank=True, max_length=100, verbose_name="Street and number"),
        ),
        migrations.AddField(
            model_name="supporter", name="postcode",
            field=models.CharField(blank=True, max_length=12, verbose_name="Postcode"),
        ),
        migrations.AddField(
            model_name="supporter", name="town",
            field=models.CharField(blank=True, max_length=80, verbose_name="Town"),
        ),
        migrations.AddField(
            model_name="supporter", name="country",
            field=django_countries.fields.CountryField(default="DE", max_length=2, verbose_name="Country"),
        ),
        migrations.AlterField(
            model_name="supporter", name="notes",
            field=models.TextField(blank=True, help_text="Only for the board."),
        ),
        # Donation receipts
        migrations.CreateModel(
            name="DonationReceipt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("year", models.PositiveSmallIntegerField()),
                ("number", models.CharField(max_length=20, unique=True)),
                ("total", models.DecimalField(decimal_places=2, max_digits=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                (
                    "supporter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="receipts", to="support.supporter",
                    ),
                ),
            ],
            options={"ordering": ["-year", "number"]},
        ),
        migrations.AddField(
            model_name="donation", name="kind",
            field=models.CharField(
                choices=[("fee", "Mitgliedsbeitrag"), ("donation", "Geldzuwendung")], default="fee", max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="donation", name="receipt",
            field=models.ForeignKey(
                blank=True, editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="donations", to="support.donationreceipt",
            ),
        ),
    ]
