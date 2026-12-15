-- CORRECTED against the ParadeDB v0.24.1 documented API. Needs a real ParadeDB (pg_search) to run.
-- Sources: docs.paradedb.com/documentation/indexing (CREATE INDEX ... USING bm25 ... key_field),
--          docs.paradedb.com/documentation/filtering (text filter pushdown needs pdb.literal),
--          docs.paradedb.com/documentation/tokenizers (pdb.simple('stemmer=english')).
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_search;

DROP INDEX IF EXISTS public.idx_chunks_bm25;
CREATE INDEX idx_chunks_bm25 ON public.document_chunks
USING bm25 (id, (content::pdb.simple('stemmer=english')), (tenant_id::pdb.literal))
WITH (key_field = 'id');
