WITH vector_search AS (
    SELECT
        id,
        tenant_id,
        document_name,
        page_number,
        entities,
        content,
        ROW_NUMBER() OVER (ORDER BY embedding <=> :query_vector ASC) AS rank
    FROM public.document_chunks
    WHERE tenant_id = :tenant_id
    ORDER BY embedding <=> :query_vector ASC
    LIMIT 30
),
bm25_search AS (
    SELECT
        id,
        tenant_id,
        document_name,
        page_number,
        entities,
        content,
        ROW_NUMBER() OVER (ORDER BY score DESC) AS rank
    FROM public.document_chunks
    WHERE tenant_id = :tenant_id
      AND id OPERATOR(pg_search.@@) idx_chunks_bm25(content => :sanitized_query)
    ORDER BY score DESC
    LIMIT 30
)
SELECT
    COALESCE(v.id, b.id) AS chunk_id,
    COALESCE(v.tenant_id, b.tenant_id) AS tenant_id,
    COALESCE(v.document_name, b.document_name) AS document_name,
    COALESCE(v.page_number, b.page_number) AS page_number,
    COALESCE(v.entities, b.entities) AS entities,
    COALESCE(v.content, b.content) AS content,
    COALESCE(1.0 / (60 + v.rank), 0.0) + COALESCE(1.0 / (60 + b.rank), 0.0) AS rrf_score
FROM vector_search v
FULL OUTER JOIN bm25_search b ON v.id = b.id
ORDER BY rrf_score DESC
LIMIT 25;
