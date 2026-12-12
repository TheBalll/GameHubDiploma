from .community_references import community_tables, has_migrated_table, protect_existing_parents


TEAMMATES_MIGRATION = "0024_demo_teammates"


def has_teammate_table(model, using, tables):
    return has_migrated_table(model, using, tables, TEAMMATES_MIGRATION, "The installed Teammates schema is incomplete.")


def protect_teammate_reference(collector, field, sub_objs, using):
    """Protect demo references while allowing existing records to be deleted on schema 0023."""
    if not hasattr(collector, "community_tables"):
        collector.community_tables = community_tables(using)
    if has_teammate_table(field.model, using, collector.community_tables):
        protect_existing_parents(field, sub_objs, using)


protect_teammate_reference.lazy_sub_objs = True
