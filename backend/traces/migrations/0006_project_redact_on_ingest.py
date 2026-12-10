from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("traces", "0005_multi_agent")]

    operations = [
        # Projects that already exist keep storing what they are sent, so an
        # upgrade does not silently change their data. New projects redact.
        migrations.AddField(
            model_name="project",
            name="redact_on_ingest",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="project",
            name="redact_on_ingest",
            field=models.BooleanField(default=True),
        ),
    ]
