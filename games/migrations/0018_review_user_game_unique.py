from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("games", "0017_steam_product"),
    ]

    operations = [
        migrations.RunSQL(
            # SQLite enforces uniqueness with the index and keeps the existing table and ID sequence.
            sql='CREATE UNIQUE INDEX "unique_review_user_game" ON "games_review" ("user_id", "game_id")',
            reverse_sql='DROP INDEX "unique_review_user_game"',
            state_operations=[
                migrations.AddConstraint(
                    model_name="review",
                    constraint=models.UniqueConstraint(
                        fields=("user", "game"),
                        name="unique_review_user_game",
                        violation_error_message="This user already has a review for this game.",
                    ),
                ),
            ],
        ),
    ]
