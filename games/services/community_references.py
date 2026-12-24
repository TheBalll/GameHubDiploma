from django.db import connections
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import ProtectedError, SET_NULL


MIGRATION = "0022_city_gaming_communities"
RELATED_DISCUSSIONS_MIGRATION = "0023_community_post_game"


def community_tables(using):
    connection = connections[using]
    return frozenset(connection.introspection.table_names())


def has_community_table(model, using, tables):
    return has_migrated_table(model, using, tables, MIGRATION, "The installed Community schema is incomplete.")


def has_migrated_table(model, using, tables, migration, error_message):
    if model._meta.db_table in tables:
        return True
    key = model._meta.app_label, migration
    if key in MigrationRecorder(connections[using]).applied_migrations():
        raise RuntimeError(error_message)
    return False


def has_game_column(model, using, tables, migration, label):
    if not has_community_table(model, using, tables):
        return False
    connection = connections[using]
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, model._meta.db_table)
    if any(column.name == "game_id" for column in columns):
        return True
    if ("games", migration) in MigrationRecorder(connection).applied_migrations():
        raise RuntimeError(f"The installed {label} schema is incomplete.")
    return False


def has_discussion_game(model, using, tables):
    return has_game_column(model, using, tables, RELATED_DISCUSSIONS_MIGRATION, "Related Discussions")


def has_community_game(model, using, tables):
    return has_game_column(model, using, tables, "0025_game_communities", "Game Communities")


def protect_community_game(collector, field, sub_objs, using):
    """Existing city tables on 0022–0024 do not have a game_id column."""
    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_community_game(field.model, using, collector.community_tables):
        protect_existing_parents(field, sub_objs, using)


protect_community_game.lazy_sub_objs = True


def protect_community_reference(collector, field, sub_objs, using):
    """Protect existing parents on both the 0021 and 0022 schemas."""
    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_community_table(field.model, using, collector.community_tables):
        protect_existing_parents(field, sub_objs, using)


def protect_existing_parents(field, sub_objs, using):
    parent_ids = sub_objs.order_by().values_list(field.attname, flat=True).distinct()
    parents = list(field.related_model._base_manager.using(using).filter(pk__in=parent_ids))
    if parents:
        raise ProtectedError("This record has protected dependencies.", parents)


protect_community_reference.lazy_sub_objs = True


def detach_discussion_game(collector, field, sub_objs, using):
    """Keep discussions when their optional game is deleted."""
    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_discussion_game(field.model, using, collector.community_tables):
        SET_NULL(collector, field, sub_objs, using)


detach_discussion_game.lazy_sub_objs = True


def clear_leadership_notice(collector, field, sub_objs, using):
    """Allow deletes on older schemas where notices do not exist yet."""
    from django.db.models import CASCADE
    if field.model._meta.db_table in community_tables(using):
        CASCADE(collector, field, sub_objs, using)


clear_leadership_notice.lazy_sub_objs = True


def clear_rating_permissions(collector, field, sub_objs, using):
    """Cascade normally after 0028, including when a friendship is deleted."""
    from django.db.models import CASCADE

    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_migrated_table(
        field.model, using, collector.community_tables, "0028_rating_permission",
        "The installed rating permission schema is incomplete.",
    ):
        CASCADE(collector, field, sub_objs, using)


# The queryset itself references the optional table. Check before evaluating it.
clear_rating_permissions.lazy_sub_objs = True


def clear_pulse_records(collector, field, sub_objs, using):
    """Allow deleting legacy parents before the 0031 tables are installed."""
    from django.db.models import CASCADE

    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_migrated_table(field.model, using, collector.community_tables,
                          "0031_community_pulse", "The installed Pulse schema is incomplete."):
        CASCADE(collector, field, sub_objs, using)


clear_pulse_records.lazy_sub_objs = True
