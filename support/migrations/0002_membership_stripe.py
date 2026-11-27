from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def split_memberships(apps, schema_editor):
    Supporter = apps.get_model("support", "Supporter")
    Membership = apps.get_model("support", "Membership")
    for supporter in Supporter.objects.all():
        membership = Membership.objects.create(
            supporter=supporter, amount=supporter.amount, interval=supporter.interval,
            # Our own direct debit is gone: who chose it pays by standing order until they switch
            payment="standing_order", confirmed_at=supporter.confirmed_at,
            bank_details_sent_at=supporter.bank_details_sent_at, cancelled_at=supporter.cancelled_at,
        )
        Membership.objects.filter(pk=membership.pk).update(applied_at=supporter.applied_at)


class Migration(migrations.Migration):

    dependencies = [
        ("support", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Membership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "amount",
                    models.DecimalField(
                        decimal_places=2, max_digits=8,
                        validators=[django.core.validators.MinValueValidator(Decimal("1.00"))],
                        verbose_name="Contribution in euros",
                    ),
                ),
                (
                    "interval",
                    models.PositiveSmallIntegerField(
                        choices=[(1, "monthly"), (3, "quarterly"), (12, "yearly")], default=1,
                        verbose_name="How often",
                    ),
                ),
                (
                    "payment",
                    models.CharField(
                        choices=[("online", "Online: card or SEPA direct debit"), ("standing_order", "Standing order")],
                        default="online", max_length=20, verbose_name="How you pay",
                    ),
                ),
                ("stripe_subscription", models.CharField(blank=True, max_length=255)),
                ("applied_at", models.DateTimeField(auto_now_add=True)),
                ("confirmed_at", models.DateTimeField(blank=True, null=True)),
                ("bank_details_sent_at", models.DateTimeField(blank=True, null=True)),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                (
                    "supporter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="memberships",
                        to="support.supporter",
                    ),
                ),
            ],
            options={"ordering": ["-applied_at"]},
        ),
        migrations.RunPython(split_memberships, migrations.RunPython.noop),
        migrations.RemoveField(model_name="supporter", name="amount"),
        migrations.RemoveField(model_name="supporter", name="interval"),
        migrations.RemoveField(model_name="supporter", name="payment"),
        migrations.RemoveField(model_name="supporter", name="account_holder"),
        migrations.RemoveField(model_name="supporter", name="iban"),
        migrations.RemoveField(model_name="supporter", name="mandate_signed_at"),
        migrations.RemoveField(model_name="supporter", name="confirmed_at"),
        migrations.RemoveField(model_name="supporter", name="bank_details_sent_at"),
        migrations.RemoveField(model_name="supporter", name="cancelled_at"),
        migrations.RenameField(model_name="supporter", old_name="applied_at", new_name="created_at"),
        migrations.AlterModelOptions(name="supporter", options={"ordering": ["-created_at"]}),
        migrations.AlterField(
            model_name="supporter", name="street",
            field=models.CharField(blank=True, max_length=100, verbose_name="Street and number"),
        ),
        migrations.AlterField(
            model_name="supporter", name="postcode",
            field=models.CharField(blank=True, max_length=12, verbose_name="Postcode"),
        ),
        migrations.AlterField(
            model_name="supporter", name="town",
            field=models.CharField(blank=True, max_length=80, verbose_name="Town"),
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
