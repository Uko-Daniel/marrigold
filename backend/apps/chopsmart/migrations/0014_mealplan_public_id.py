"""Add MealPlan.public_id as a unique UUID.

3-step pattern from Django docs (migrations-that-add-unique-fields):
1. Add nullable, non-unique
2. Populate per-row
3. Tighten to non-null + unique
"""
import uuid

import django.db.models.deletion
from django.db import migrations, models


def _populate_public_id(apps, schema_editor):
    MealPlan = apps.get_model("chopsmart", "MealPlan")
    for plan in MealPlan.objects.filter(public_id__isnull=True).only("id"):
        plan.public_id = uuid.uuid4()
        plan.save(update_fields=["public_id"])


class Migration(migrations.Migration):

    dependencies = [
        # replace with the actual latest chopsmart migration name
        ("chopsmart", "0013_mealplan_mealvote_planmeal_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="mealplan",
            name="public_id",
            field=models.UUIDField(null=True, editable=False),
        ),
        migrations.RunPython(_populate_public_id, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="mealplan",
            name="public_id",
            field=models.UUIDField(
                default=uuid.uuid4, editable=False, unique=True,
            ),
        ),
    ]