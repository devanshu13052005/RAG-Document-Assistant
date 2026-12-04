-- 0008: document structure tree and structure-aware chunks
--
-- doc_nodes: one row per structural unit of a version (Part, Clause 4, Sub-Clause 4.12,
-- 4.12.3, unnumbered headings). ord 0 is the document root. Nodes belong to a version, so
-- replace / rollback keep working unchanged.
-- chunks gain the unit they belong to, its heading path (indexed with the text), and
-- part_no / part_count when a unit is split at a page break or by size.

CREATE TABLE doc_nodes (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id   bigint  NOT NULL,
    document_id  bigint  NOT NULL,
    ord          integer NOT NULL CHECK (ord >= 0),
    parent_ord   integer CHECK (parent_ord >= 0 AND parent_ord < ord),
    level        smallint NOT NULL CHECK (level >= 0),
    kind         text    NOT NULL CHECK (kind IN ('document', 'part', 'chapter', 'schedule', 'annex', 'annexure',
                                                  'appendix', 'section', 'clause', 'sub-clause', 'article',
                                                  'paragraph', 'regulation', 'rule', 'heading')),
    number       text,
    heading      text    NOT NULL DEFAULT '',
    path         text    NOT NULL DEFAULT '',
    start_page   integer NOT NULL CHECK (start_page >= 1),
    end_page     integer NOT NULL CHECK (end_page >= start_page),

    UNIQUE (version_id, ord),
    FOREIGN KEY (document_id, version_id) REFERENCES document_versions (document_id, id) ON DELETE CASCADE,
    CHECK ((ord = 0) = (parent_ord IS NULL))
);

CREATE INDEX doc_nodes_number_idx ON doc_nodes (version_id, number) WHERE number IS NOT NULL;

ALTER TABLE chunks
    ADD COLUMN node_ord      integer  NOT NULL DEFAULT 0,
    ADD COLUMN node_number   text,
    ADD COLUMN node_numbers  text[]   NOT NULL DEFAULT '{}',   -- the unit and its numbered ancestors
    ADD COLUMN heading_path  text     NOT NULL DEFAULT '',
    ADD COLUMN part_no       smallint NOT NULL DEFAULT 1 CHECK (part_no >= 1),
    ADD COLUMN part_count    smallint NOT NULL DEFAULT 1 CHECK (part_count >= 1),
    ADD CONSTRAINT chunks_part_range CHECK (part_no <= part_count);

CREATE INDEX chunks_node_idx         ON chunks (version_id, node_ord);
CREATE INDEX chunks_node_numbers_idx ON chunks USING gin (node_numbers);

-- Same read rule as chunks; only the worker writes the tree
ALTER TABLE doc_nodes ENABLE ROW LEVEL SECURITY;

CREATE POLICY doc_nodes_select_readable ON doc_nodes
    FOR SELECT
    USING (document_id IN (SELECT r.document_id FROM app_readable_document_ids(app_current_user_id()) r));

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'roaddoc_app') THEN
        GRANT SELECT ON doc_nodes TO roaddoc_app;
        REVOKE INSERT, UPDATE, DELETE ON doc_nodes FROM roaddoc_app;
    END IF;
END;
$$;
