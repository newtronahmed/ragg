"""Unit metadata tests for document, chunk, and entity models."""

from sqlalchemy import Text

from app.models import ATTEMPT_STATUSES, DOCUMENT_STATUSES, Base


def _check_sql(table_name: str, constraint_name: str) -> str:
    table = Base.metadata.tables[table_name]
    for constraint in table.constraints:
        if getattr(constraint, "name", None) == constraint_name:
            return str(constraint.sqltext)
    raise AssertionError(f"constraint {constraint_name} not found on {table_name}")


def test_document_and_attempt_constraints() -> None:
    tables = Base.metadata.tables
    assert {"documents", "document_attempts", "document_chunks", "chunk_entities"} <= set(tables)

    documents = tables["documents"]
    assert DOCUMENT_STATUSES == ("pending", "processing", "indexed", "failed", "deleting")
    status_sql = _check_sql("documents", "ck_documents_status")
    for status in DOCUMENT_STATUSES:
        assert status in status_sql
    unique_constraints = [
        constraint
        for constraint in documents.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    ]
    assert any(
        constraint.name == "uq_documents_tenant_content_sha256"
        and [column.name for column in constraint.columns] == ["tenant_id", "content_sha256"]
        for constraint in unique_constraints
    )
    assert any(
        constraint.name == "uq_documents_tenant_id_id"
        and [column.name for column in constraint.columns] == ["tenant_id", "id"]
        for constraint in unique_constraints
    )
    assert "idx_documents_tenant_status" in {index.name for index in documents.indexes}

    attempts = tables["document_attempts"]
    attempt_sql = _check_sql("document_attempts", "ck_document_attempts_status")
    for status in ATTEMPT_STATUSES:
        assert status in attempt_sql
    assert "idx_document_attempts_tenant_document" in {index.name for index in attempts.indexes}
    assert {fk.target_fullname for fk in attempts.foreign_keys} == {
        "tenants.id",
        "documents.tenant_id",
        "documents.id",
    }
    attempt_doc_fk = next(
        constraint
        for constraint in attempts.constraints
        if getattr(constraint, "name", None) == "fk_document_attempts_document_tenant"
    )
    assert [column.name for column in attempt_doc_fk.columns] == ["tenant_id", "document_id"]
    assert {element.target_fullname for element in attempt_doc_fk.elements} == {
        "documents.tenant_id",
        "documents.id",
    }
    assert attempt_doc_fk.ondelete == "CASCADE"


def test_document_chunks_partitioning_and_columns() -> None:
    chunks = Base.metadata.tables["document_chunks"]

    assert chunks.dialect_options["postgresql"]["partition_by"] == "LIST (tenant_id)"
    assert {"tenant_id", "id"} == {column.name for column in chunks.primary_key.columns}
    assert chunks.c.page_number.nullable
    assert chunks.c.locator.type.__class__.__name__ == "JSONB"
    assert chunks.c.entities.type.__class__.__name__ == "JSONB"
    assert isinstance(chunks.c.content.type, Text)
    assert isinstance(chunks.c.embedding_text.type, Text)
    assert chunks.c.embedding.type.dim == 384
    assert not chunks.c.embedding.nullable
    assert {fk.target_fullname for fk in chunks.foreign_keys} == {
        "tenants.id",
        "documents.tenant_id",
        "documents.id",
    }
    chunk_doc_fk = next(
        constraint
        for constraint in chunks.constraints
        if getattr(constraint, "name", None) == "fk_document_chunks_document_tenant"
    )
    assert [column.name for column in chunk_doc_fk.columns] == ["tenant_id", "document_id"]
    assert {element.target_fullname for element in chunk_doc_fk.elements} == {
        "documents.tenant_id",
        "documents.id",
    }
    assert chunk_doc_fk.ondelete == "CASCADE"
    assert "idx_document_chunks_tenant_document" in {index.name for index in chunks.indexes}


def test_chunk_entities_columns_and_indexes() -> None:
    entities = Base.metadata.tables["chunk_entities"]

    assert {
        "chunk_id",
        "tenant_id",
        "type",
        "raw_text",
        "normalized",
        "start_offset",
        "end_offset",
    } <= set(entities.c.keys())
    assert not entities.c.raw_text.nullable
    assert entities.c.normalized.nullable
    assert entities.c.normalized.type.__class__.__name__ == "JSONB"
    index_by_name = {index.name: index for index in entities.indexes}
    assert "idx_chunk_entities_tenant_type" in index_by_name
    assert (
        index_by_name["idx_chunk_entities_normalized_gin"].dialect_options["postgresql"]["using"]
        == "gin"
    )
    assert "ck_chunk_entities_offsets" == next(
        constraint.name
        for constraint in entities.constraints
        if getattr(constraint, "name", None) == "ck_chunk_entities_offsets"
    )
    assert any(
        constraint.__class__.__name__ == "ForeignKeyConstraint"
        and constraint.name == "fk_chunk_entities_chunk"
        and constraint.column_keys == ["tenant_id", "chunk_id"]
        for constraint in entities.constraints
    )
