-- Enable required extensions for Vector Search and BM25 Search
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_search CASCADE;

-- Master storage table for document chunks
CREATE TABLE IF NOT EXISTS public.document_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id VARCHAR(64) NOT NULL,
    document_id UUID NOT NULL,
    document_name VARCHAR(255) NOT NULL,
    page_number INT NOT NULL,
    entities JSONB DEFAULT '{}'::jsonb,
    content TEXT NOT NULL,
    embedding vector(384) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Indexing for multi-tenant scalar filtering
CREATE INDEX idx_document_chunks_tenant ON public.document_chunks (tenant_id);

-- Cosine distance HNSW index configuration via pgvector
CREATE INDEX idx_chunks_vector_hnsw ON public.document_chunks
USING hnsw (embedding vector_cosine_ops)
WITH (m = 16, ef_construction = 64);

-- Tantivy BM25 Full-Text Indexing via ParadeDB pg_search
CALL pg_search.create_bm25(
    index_name => 'idx_chunks_bm25',
    table_name => 'public.document_chunks',
    key_field => 'id',
    text_fields => '{content: {tokenizer: {type: "en_stem"}}}'
);
