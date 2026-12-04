-- 0004: chunks, semantic index (pgvector) and the BM25 inverted index
--
-- Embeddings: intfloat/multilingual-e5-large, 1024 dimensions, L2-normalised by the
-- embedder, compared with cosine distance (<=>). Changing to a model with a different
-- dimension needs a new migration plus a re-embed of every ready version.
--
-- Keyword search is BM25 computed from our own inverted index:
--   chunks.token_count  document length |d| after preprocessing (for length normalisation)
--   chunk_terms         postings: (term, chunk) -> term frequency
-- Terms come from app/textproc.py (NFKC, lowercase, tokenise, stopwords, Snowball stemming
-- for English and Hindi). Corpus statistics (N, avgdl, df) are computed at query time over
-- the chunks the user may read, so replacing or rolling back a version never needs a
-- global statistics rebuild and statistics never reveal hidden documents.

CREATE TABLE chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id      bigint  NOT NULL,
    document_id     bigint  NOT NULL,        -- denormalised for access checks / RLS
    page_number     integer NOT NULL CHECK (page_number >= 1),
    chunk_index     integer NOT NULL CHECK (chunk_index >= 0),
    chunk_type      text    NOT NULL CHECK (chunk_type IN ('text', 'table', 'ocr')),
    clause_numbers  text[]  NOT NULL DEFAULT '{}',
    content         text    NOT NULL CHECK (length(content) > 0),
    token_count     integer NOT NULL CHECK (token_count >= 0),
    embedding       vector(1024) NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),

    UNIQUE (version_id, chunk_index),
    FOREIGN KEY (document_id, version_id)
        REFERENCES document_versions (document_id, id) ON DELETE CASCADE
);

CREATE INDEX chunks_version_idx   ON chunks (version_id);
CREATE INDEX chunks_document_idx  ON chunks (document_id);
CREATE INDEX chunks_clause_idx    ON chunks USING gin (clause_numbers);
CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE chunk_terms (
    term         text    NOT NULL CHECK (length(term) BETWEEN 1 AND 64),
    chunk_id     bigint  NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    document_id  bigint  NOT NULL,           -- denormalised for RLS
    tf           integer NOT NULL CHECK (tf >= 1),
    PRIMARY KEY (term, chunk_id)             -- term-first: the posting-list lookup
);

CREATE INDEX chunk_terms_chunk_idx ON chunk_terms (chunk_id);
