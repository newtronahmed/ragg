"""Pinned ingestion model identifiers, revisions, and fixed GLiNER schema."""

EMBEDDING_DIMENSION = 384

BGE_MODEL_ID = "BAAI/bge-small-en-v1.5"
# FastEmbed resolves BAAI/bge-small-en-v1.5 to this ONNX snapshot repository;
# BGE_MODEL_REVISION is a commit of this mirror repo, not of the BAAI repo.
BGE_ONNX_REPO = "Qdrant/bge-small-en-v1.5-onnx-Q"
BGE_MODEL_REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
BGE_ALLOW_PATTERNS = (
    "config.json",
    "model_optimized.onnx",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
)

GLINER_MODEL_ID = "onnx-community/gliner_small-v2.1"
GLINER_MODEL_REVISION = "8142fb00740ccea973e64b1272949ff48653df5e"
GLINER_ONNX_FILE = "onnx/model_int8.onnx"
GLINER_ALLOW_PATTERNS = (
    "*.json",
    "*.model",
    "onnx/model_int8.onnx",
)

# Fixed four-type schema. Model labels are singular natural-language prompts
# mapped deterministically to canonical schema types.
GLINER_MODEL_LABELS = ("organization", "date", "money", "reference id")
GLINER_LABEL_TO_TYPE = {
    "organization": "organizations",
    "date": "dates",
    "money": "monetary_values",
    "reference id": "reference_ids",
}
