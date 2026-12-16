# A reconstruction of the second migration applied to the production database
# (django_migrations: vote/0002_auto_20160701_2022). It appends num_tokens and type to vote_poll,
# in this order, which is the column order of the production table. Keep name and contents.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vote', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='poll',
            name='num_tokens',
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='poll',
            name='type',
            field=models.CharField(default='simple_choice', max_length=20),
        ),
    ]
