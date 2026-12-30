"""Initial migration: upgrade, schema shape, downgrade and re-upgrade on a scratch database."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import Engine, make_url

from app.core.statuses import BodyOrigin, ItemStatus, OutputKind
from tests.integration.helpers import alembic_config, upgrade_head

APP_TABLES = {
    "sources",
    "items",
    "outputs",
    "publications",
    "google_news_links",
    "approval_notifications",
    "alert_states",
    "settings",
    "config_versions",
    "prompt_versions",
    "admins",
    "audit_log",
    "process_heartbeats",
    "pipeline_controls",
    "item_history",
    "manager_confirmations",
}


def _with_database(database_url: str, database: str) -> str:
    return make_url(database_url).set(database=database).render_as_string(hide_password=False)


def _enum_labels(engine: Engine, name: str) -> list[str]:
    query = sa.text(
        """
        SELECT e.enumlabel
        FROM pg_enum e
        JOIN pg_type t ON t.oid = e.enumtypid
        WHERE t.typname = :name
        ORDER BY e.enumsortorder
        """
    )
    with engine.connect() as connection:
        return list(connection.execute(query, {"name": name}).scalars())


@pytest.mark.integration
def test_initial_migration_upgrade_downgrade_roundtrip(database_url: str) -> None:
    scratch_name = f"pni_migration_{uuid.uuid4().hex[:10]}"
    admin_engine = sa.create_engine(
        _with_database(database_url, "postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin_engine.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{scratch_name}"'))

    scratch_url = _with_database(database_url, scratch_name)
    engine: Engine = sa.create_engine(scratch_url)
    try:
        upgrade_head(scratch_url)
        inspector = sa.inspect(engine)
        assert APP_TABLES <= set(inspector.get_table_names())
        with engine.connect() as connection:
            assert (
                connection.execute(
                    sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                ).scalar_one()
                == 1
            )

        # Enum labels come from the migration, in order, and match the Python enums.
        assert _enum_labels(engine, "item_status") == [s.value for s in ItemStatus]
        assert _enum_labels(engine, "body_origin") == [b.value for b in BodyOrigin]
        assert _enum_labels(engine, "output_kind") == [k.value for k in OutputKind]

        # Embedding column is a pgvector vector column.
        with engine.connect() as connection:
            embedding_type = connection.execute(
                sa.text(
                    "SELECT udt_name FROM information_schema.columns "
                    "WHERE table_name = 'items' AND column_name = 'embedding'"
                )
            ).scalar_one()
        assert embedding_type == "vector"

        # Columns from the PLAN data model are present.
        assert {column["name"] for column in inspector.get_columns("sources")} == {
            "id",
            "name",
            "type",
            "url",
            "language",
            "enabled",
            "fetch_interval",
            "fetch_pages",
            "last_success_at",
            "last_error",
        }
        assert {column["name"] for column in inspector.get_columns("items")} == {
            "id",
            "source_id",
            "canonical_url",
            "title",
            "body",
            "body_origin",
            "language",
            "published_at",
            "fetched_at",
            "status",
            "config_version_id",
            "duplicate_of",
            "importance",
            "category",
            "embedding",
            "embedding_tag",
            "attempts",
            "next_retry_at",
            "last_error",
        }
        assert {column["name"] for column in inspector.get_columns("outputs")} == {
            "id",
            "item_id",
            "kind",
            "language",
            "title_text",
            "body_text",
            "model",
            "prompt_version",
            "tokens_in",
            "tokens_out",
            "created_at",
        }
        assert {column["name"] for column in inspector.get_columns("publications")} == {
            "id",
            "output_id",
            "channel",
            "message_id",
            "approved_by",
            "sent_at",
        }
        assert {column["name"] for column in inspector.get_columns("google_news_links")} == {
            "google_url",
            "decoded_url",
            "error",
            "checked_at",
        }
        assert {column["name"] for column in inspector.get_columns("approval_notifications")} == {
            "id",
            "item_id",
            "approver_id",
            "message_id",
            "sent_at",
        }
        assert {column["name"] for column in inspector.get_columns("alert_states")} == {
            "alert_key",
            "chat_id",
            "last_sent_at",
        }
        assert {column["name"] for column in inspector.get_columns("settings")} == {
            "key",
            "value",
            "updated_at",
            "updated_by",
        }
        assert {column["name"] for column in inspector.get_columns("config_versions")} == {
            "id",
            "config",
            "is_active",
            "created_at",
            "created_by",
            "note",
            "reverted_from_id",
        }
        assert {column["name"] for column in inspector.get_columns("prompt_versions")} == {
            "id",
            "prompt_key",
            "version",
            "content",
            "is_active",
            "created_at",
            "created_by",
            "note",
        }
        assert {column["name"] for column in inspector.get_columns("admins")} == {
            "telegram_user_id",
            "role",
            "created_at",
            "created_by",
        }
        assert {column["name"] for column in inspector.get_columns("audit_log")} == {
            "id",
            "created_at",
            "actor",
            "action",
            "entity_type",
            "entity_id",
            "old_value",
            "new_value",
            "details",
        }
        assert {column["name"] for column in inspector.get_columns("process_heartbeats")} == {
            "process",
            "started_at",
            "last_seen_at",
            "last_cycle_at",
            "status",
            "last_error",
        }
        assert {column["name"] for column in inspector.get_columns("pipeline_controls")} == {
            "name",
            "paused",
            "updated_at",
            "updated_by",
        }
        assert {column["name"] for column in inspector.get_columns("item_history")} == {
            "id",
            "item_id",
            "created_at",
            "actor",
            "action",
            "from_status",
            "to_status",
            "details",
        }
        assert {column["name"] for column in inspector.get_columns("manager_confirmations")} == {
            "token",
            "action",
            "entity_type",
            "entity_id",
            "actor",
            "created_at",
            "expires_at",
            "used_at",
        }

        # Key constraints exist with their expected names.
        assert "uq_items_canonical_url" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("items")
        }
        assert "uq_publications_output_id_channel" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("publications")
        }
        assert "uq_outputs_item_id_kind_language" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("outputs")
        }
        assert "uq_approval_notifications_item_id_approver_id" in {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("approval_notifications")
        }
        assert "ix_items_status_next_retry_at" in {
            index["name"] for index in inspector.get_indexes("items")
        }
        assert "ix_outputs_created_at" in {
            index["name"] for index in inspector.get_indexes("outputs")
        }
        assert "uq_config_versions_active" in {
            index["name"] for index in inspector.get_indexes("config_versions")
        }
        assert "uq_prompt_versions_one_active_per_key" in {
            index["name"] for index in inspector.get_indexes("prompt_versions")
        }
        assert "fk_items_config_version_id_config_versions" in {
            fk["name"] for fk in inspector.get_foreign_keys("items")
        }
        assert "ck_admins_role_valid" in {
            check["name"] for check in inspector.get_check_constraints("admins")
        }
        assert "ck_pipeline_controls_name_valid" in {
            check["name"] for check in inspector.get_check_constraints("pipeline_controls")
        }
        assert "ix_item_history_item_id_id" in {
            index["name"] for index in inspector.get_indexes("item_history")
        }
        assert "fk_item_history_item_id_items" in {
            fk["name"] for fk in inspector.get_foreign_keys("item_history")
        }

        # Downgrade removes every app table and enum type.
        command.downgrade(alembic_config(scratch_url), "base")
        remaining_tables = set(sa.inspect(engine).get_table_names())
        assert remaining_tables.isdisjoint(APP_TABLES)
        with engine.connect() as connection:
            leftover_types = connection.execute(
                sa.text(
                    "SELECT count(*) FROM pg_type WHERE typname IN "
                    "('item_status', 'body_origin', 'output_kind')"
                )
            ).scalar_one()
        assert leftover_types == 0

        # And upgrading again from an empty database works.
        upgrade_head(scratch_url)
        assert APP_TABLES <= set(sa.inspect(engine).get_table_names())
        assert _enum_labels(engine, "item_status") == [s.value for s in ItemStatus]
    finally:
        engine.dispose()
        with admin_engine.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{scratch_name}" WITH (FORCE)'))
        admin_engine.dispose()
