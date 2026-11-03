from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cloudsync", "0002_domainasset_business_version_domainasset_importance_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="cloudaccount",
            name="provider",
            field=models.CharField(
                choices=[("aliyun", "阿里云"), ("tencent", "腾讯云")],
                default="aliyun",
                max_length=16,
            ),
        ),
    ]
