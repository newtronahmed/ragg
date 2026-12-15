-- CORRECTED RRF. BM25 branch uses ||| (match-any-term) and pdb.score, tenant predicate indexed via pdb.literal.
-- Vector branch: LIMIT applied in the inner query, ranking applied outside.
-- Parameters: %(tenant_id)s, %(qv)s (text like '[0.1,...]'), %(q)s (raw user text, NOT escaped: ||| does not parse query syntax)
WITH vector_search AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY dist) AS rnk
    FROM (
        SELECT id, embedding <=> CAST(%(qv)s AS vector) AS dist
        FROM public.document_chunks
        WHERE tenant_id = %(tenant_id)s
        ORDER BY embedding <=> CAST(%(qv)s AS vector)
        LIMIT 30
    ) v
),
bm25_search AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY s DESC, id) AS rnk
    FROM (
        SELECT id, pdb.score(id) AS s
        FROM public.document_chunks
        WHERE content ||| %(q)s AND tenant_id = %(tenant_id)s
        ORDER BY pdb.score(id) DESC, id ASC
        LIMIT 30
    ) b
)
SELECT c.id, c.tenant_id, c.document_name, c.page_number, c.content,
       COALESCE(1.0/(60+v.rnk),0) + COALESCE(1.0/(60+b.rnk),0) AS rrf_score
FROM vector_search v
FULL OUTER JOIN bm25_search b USING (id)
JOIN public.document_chunks c ON c.id = COALESCE(v.id, b.id)
WHERE c.tenant_id = %(tenant_id)s
ORDER BY rrf_score DESC
LIMIT 25;
