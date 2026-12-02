from django.db import migrations


def drop_overdue_calls(apps, schema_editor):
    """Calls logged against loans in the earlier overdue-customer design have no lead and no meaning in the LOS design (UAT test data only: the
    Marketing module was never released to Production)."""
    apps.get_model("marketing", "MarketingCall").objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [("marketing", "0002_los_lead")]

    operations = [migrations.RunPython(drop_overdue_calls, migrations.RunPython.noop)]
