from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("support", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="RegularDonation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "amount",
                    models.DecimalField(
                        decimal_places=2, max_digits=8,
                        validators=[django.core.validators.MinValueValidator(Decimal("1.00"))],
                        verbose_name="Amount in euros",
                    ),
                ),
                (
                    "interval",
                    models.PositiveSmallIntegerField(
                        choices=[(1, "monthly"), (3, "quarterly"), (12, "yearly")], default=1,
                        verbose_name="How often",
                    ),
                ),
                ("stripe_subscription", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("confirmed_at", models.DateTimeField(blank=True, null=True)),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                (
                    "supporter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="regular_donations",
                        to="support.supporter",
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddField(
            model_name="supporter", name="stripe_customer",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="donation", name="stripe_id",
            field=models.CharField(blank=True, editable=False, max_length=255),
        ),
        migrations.AddConstraint(
            model_name="donation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("stripe_id", ""), _negated=True), fields=("stripe_id",),
                name="donation_stripe_once",
            ),
        ),
        migrations.CreateModel(
            name="StripeEvent",
            fields=[
                ("id", models.CharField(max_length=255, primary_key=True, serialize=False)),
                ("received_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
