"""PostgreSQL guard for the append-only `events` table, with one narrow, transaction-bound exception.

Events can never be updated. They can be deleted only inside `store.delete_interview`, which sets
`parakh.deleting_interview` to the interview's id with `set_config(..., is_local => true)`. The setting
disappears at COMMIT or ROLLBACK, and the trigger lets a delete through only for events whose session
belongs to exactly that interview. Anyone able to run `set_config` with database credentials could do
the same, so this limits mistakes and application bugs, not a hostile database role.
"""

DELETE_SETTING = "parakh.deleting_interview"

_BODY = """
BEGIN
    IF TG_OP = 'DELETE'
       AND coalesce(current_setting('{setting}', true), '') <> ''
       AND EXISTS (
            SELECT 1 FROM {schema}.sessions s
            WHERE s.id = OLD.session_id AND s.interview_id::text = current_setting('{setting}', true)
       )
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION '% on %.% is not allowed', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
END;
"""


def install_statements(schema: str) -> list[str]:
    """Replace the events trigger with the scoped guard."""
    body = _BODY.format(schema=schema, setting=DELETE_SETTING)
    return [
        f"DROP TRIGGER events_append_only ON {schema}.events",
        f"CREATE FUNCTION {schema}.events_guard() RETURNS trigger LANGUAGE plpgsql AS $guard$ {body} $guard$",
        f"CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON {schema}.events "
        f"FOR EACH ROW EXECUTE FUNCTION {schema}.events_guard()",
    ]


def uninstall_statements(schema: str) -> list[str]:
    """Back to the unconditional append-only trigger from revision 0001."""
    return [
        f"DROP TRIGGER events_append_only ON {schema}.events",
        f"CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON {schema}.events "
        f"FOR EACH ROW EXECUTE FUNCTION {schema}.reject_change()",
        f"DROP FUNCTION {schema}.events_guard()",
    ]
