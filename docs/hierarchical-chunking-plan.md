# Hierarchical (structure-aware) chunking: research and staged plan

Status: **implemented, except Stage 5 cross-references (deferred) and the Stage 6 outline panel.**

Decisions taken:
1. Split at page breaks into parts.
2. No LLM-written context.
3. Leaves up to 1,200 characters.
4. Expansion budget of about 6,000 tokens; merge to the parent when 2 or more siblings are hit.
5. Cross-references later.
6. Re-index in place.
7. Legal-style sample documents were added: a FIDIC-style General Conditions of Contract and a MoRTH-style Section 300.

## What we do today

- Chunks never cross a page boundary.
- Prose is cut at about 750 characters, preferring to split just before a line that starts with a clause number or at a blank line.
- Each table is one chunk. Tables that continue onto the next page now get their header and caption copied over (done in this change).
- A chunk only knows its document title and the clause numbers found inside it. It does not know which clause, section or part it belongs to.

Problems this causes on contract and specification text:

1. **A sub-clause loses its parents.** Text under `4.12.3` doesn't say it sits under "4 The Contractor" › "4.12 Retention Money". A question that uses the parent's words ("retention") can miss a sub-clause whose own text never repeats them.
2. **Clauses are cut by size, not meaning.** A long clause gets split mid-way, separating a condition from its consequence or a rule from its exception. Two short clauses can share one chunk, which blurs both embeddings.
3. **A clause that runs across a page break is two unrelated chunks.**
4. **"What does clause 4.12 say?" can't return 4.12 together with 4.12.1–4.12.3.** Nothing knows that those sub-clauses belong to 4.12.
5. **Amendments are matched by clause number in text,** not to the exact part of the document they amend. A circular amending 4.12 doesn't automatically cover 4.12.3.

## What the research says

- **Chunks that follow the legal structure retrieve best.** A 2026 TU Munich study tested 21 chunking strategies on the German Civil Code (525 questions):
  - Splitting by subsection gave the best recall@10 (0.47), with whole sections close behind (0.46).
  - Fixed-size windows, semantic clustering, LLM-chosen boundaries and RAPTOR summary trees all did worse.
  - Methods that need an LLM call per chunk took 38 minutes to 11 hours to build, against about 1–3 minutes for structural splitting.
  - Source: [Chunking German Legal Code](https://arxiv.org/html/2605.19806).
- **Real heading paths help, but two-stage "route to a section first" search hurts.** A 2026 controlled study across two corpora found:
  - Chunks aligned to the structure, with their real heading path prepended, beat both fixed windows with LLM-written context and a placebo of shuffled headings. The gain comes from the heading content, not just from adding text.
  - Naively searching sections first and then chunks inside them lowered results, because the first step missed sections.
  - The effects were small but consistent.
  - Source: [Does Document Structure Help Dense Retrieval?](https://arxiv.org/html/2610.10170).
- **Anthropic's Contextual Retrieval** prepends an LLM-written summary of each chunk's place in the document before embedding and BM25 indexing. Anthropic reported 35% fewer retrieval failures from that alone and 49% when combined with BM25. It needs one LLM call per chunk at upload time.
  - Sources: [overview](https://dataaspirant.com/blog/contextual-retrieval/), [write-up](https://dev.to/kartikeyraj/free-contextual-chunk-headers-heading-aware-chunking-for-hybrid-retrieval-560).
  - The German law study found structural chunks did better than it on legal text.
- **Small-to-big / auto-merging retrieval:** search small units for precision, then give the model the parent unit, or merge sibling hits into their parent. Examples are LlamaIndex's AutoMergingRetriever, Haystack's auto-merging, and LangChain's ParentDocumentRetriever.
  - Sources: [LlamaIndex](https://developers.llamaindex.ai/python/framework/integrations/retrievers/auto_merging_retriever/), [Haystack](https://haystack.deepset.ai/blog/improve-retrieval-with-auto-merging), [LangChain](https://reference.langchain.com/python/langchain-classic/retrievers/parent_document_retriever/ParentDocumentRetriever).
- **Cross-references** ("subject to Clause 8.4") are widely named as the remaining gap. None of the studies above resolve them.
- **How legal formats model structure:** standards such as Akoma Ntoso represent a legal text as a tree of nested parts, sections, articles, paragraphs and points, each with a stable identifier. That is the model proposed below. Source: [Akoma Ntoso](https://en.wikipedia.org/wiki/Akoma_Ntoso).

*Content from these sources is paraphrased.*

**What this means for us:** build a real document tree from the clause numbering and the PDF's layout. Index leaf units, with their full heading path, through our existing BM25 and e5 search. At answer time, expand hits to their parent clause. Skip LLM-generated context and two-stage section routing.

## Target model

```
Document  "Contract Conditions"  (v3)
└─ Part     "General Conditions"
   └─ Clause   4      "The Contractor"
      └─ Sub-clause 4.12 "Retention Money"
         ├─ 4.12.1 ...                         ← leaf node
         ├─ 4.12.2 ...                         ← leaf node
         └─ 4.12.3 "Retention percentage"      ← leaf node
              (a) ... (b) ...  list items stay inside their leaf unless it is too long
```

Each node stores:
- its number (`4.12.3`) and heading
- its level and kind (part / section / clause / sub-clause / paragraph / list item / table / annex)
- its parent
- the pages it starts and ends on, with text spans per page
- its heading path ("Contract Conditions › 4 The Contractor › 4.12 Retention Money › 4.12.3")

A **chunk** is a leaf node. A leaf that's too long is split at paragraph or list-item boundaries, and every piece repeats the heading path. Short leaves are never merged with neighbours, so a clause boundary is never crossed.

## Stages

### Stage 1: Build the document tree
1. Read text in spans, not blocks, so font size, bold and indentation are available along with position.
2. Find headings and numbers:
   - Decimal numbers (`4`, `4.12`, `4.12.3`). Depth = number of parts.
   - Section codes used in specifications (`505` sits under section `500`, and `505.4` under `505`).
   - Labelled forms: "Clause n", "Article n", "Section n", "Part I/II", "Annex/Schedule/Appendix X".
   - List markers: `(a)`, `(i)`, `1)`.
   - Headings without numbers, recognised by larger or bold font.
3. Reject false headings:
   - Reuse the existing clause filter for decimals and measurements (`0.45`, `2.5 mm`).
   - Require the numbering to make sense in order: `4.12.3` must come after `4.12` or `4.12.2` in the same parent. A number that doesn't fit becomes body text.
4. Remove running headers and footers (lines repeated in the same place on most pages, page numbers). Join a clause's text across page breaks while keeping each page's span.
5. Place each table and each OCR'd page inside the node it falls in. OCR text runs through the same heading detection.
6. Fallback: if a document shows no usable numbering (most minutes of meetings), use headings by font, then the current paragraph splitting.
7. Tests: generated PDFs with nested clauses, clauses spanning pages, list items, a decimal that looks like a clause number, running headers, a section that skips a number, and a document with no numbering at all.

### Stage 2: Store the tree
- Migration `0008_doc_nodes`:
  - a `doc_nodes` table per version (id, version_id, parent_id, ord, level, kind, number, heading, path, start_page, end_page, page_spans as JSON)
  - new chunk columns: `node_id`, `heading_path`, `part_no` / `part_count`
  - indexes on `(version_id, number)` and the parent
- Row-level security on `doc_nodes`, using the same readable-document rule.
- Versions and rollback are unaffected, because nodes belong to a version.
- A **re-index command** (`python -m app.reindex [--document N]`) re-runs ingestion on current versions in place, without creating a new version. Everything already uploaded needs re-chunking.

### Stage 3: Index with heading paths
- The BM25 terms and the e5 passage text become `title › heading path` plus the chunk text, instead of only `title` plus the text.
- The stored chunk text and the PDF highlight stay the original text only.
- Clause numbers are taken from the node tree instead of being guessed from the text.

### Stage 4: Retrieval from small to big
- Search stays the same: BM25 + e5 + exact clause match on leaf chunks. No section-first routing, which the research found harmful.
- **Expansion for the answer:**
  - each hit brings in the other pieces of the same leaf, so a split clause is shown whole
  - if two or more sibling leaves of the same parent are hit, the parent node is shown instead
  - this runs under a token budget per answer
- **Asking for a clause by number** returns that node and its whole subtree, word for word: "clause 4.12" gives 4.12 plus 4.12.1–4.12.3.
- **Citations stay page-exact:** `[Doc, p. 3]`, or `[Doc, pp. 3–4]` for a clause that spans pages, built from the page spans. The highlight covers every page of the clause.

### Stage 5: Amendments and cross-references at node level
- `document_amendments` points to a node (by number) as well as the document. A circular that amends 4.12 marks the whole 4.12 subtree as superseded; one that amends 4.12.3 marks only that leaf.
- Find references in clause text ("subject to Clause 8.4", "as per 505.4", "in accordance with Sub-Clause 4.12") and store them as edges.
- When a retrieved clause refers to another clause, include the referenced clause as supporting context, one hop, within the budget.

### Stage 6: Interface
- Citations and the retrieved-passages panel show the heading path.
- The document viewer gets an optional outline (tree) panel; clicking a node opens its first page.

### Stage 7: Measure
- Add questions to `eval/questions.json` that need the hierarchy:
  - a parent clause with sub-clauses
  - a clause split across a page break
  - a question worded only like the parent heading
  - a list item
  - a cross-reference
  - an amendment of a parent clause
- Extend the sample PDFs to include these features.
- Report recall@5, citation accuracy and mean reciprocal rank, flat chunking against hierarchical, on the same database. The change is only accepted if it is at least as good on the existing 25 questions and better on the new ones.
- Measuring against the real Rodic PDFs matters most, since numbering styles vary between documents.

## Decisions needed

1. **Page boundaries.**
   - (a) Recommended: leaf chunks are split at page breaks into "part 1/2" and "part 2/2". Expansion rejoins them for the answer, and citations stay single-page.
   - (b) Chunks span pages, and citations show page ranges `pp. 3–4`.
   - Option (a) keeps the assignment's "[document, page]" citation exact.
2. **LLM-written context per chunk (Anthropic style).**
   - Recommended: no. Heading paths are free and deterministic.
   - An LLM call per chunk would need an API key at upload time, cost money, slow indexing, and the legal-text study found structure did better.
   - It could be added later as an option.
3. **Leaf size.** The deepest numbered unit is the leaf. List items `(a)(b)` stay inside it unless it's over about 1,200 characters. Is that cut-off acceptable, or do you want list items as separate leaves?
4. **Context budget for expansion.** Default about 6,000 tokens of excerpts per answer. Parent merging happens when 2 or more siblings are hit.
5. **Cross-references (Stage 5)** in this round, or later?
6. **Re-indexing** existing documents in place (no new version) is required. Is that fine?
7. **Real documents.** Can you share one or two of the real PDFs, or describe their numbering style (FIDIC "Sub-Clause 4.12", MoRTH "Section 500 / 505.4", Roman-numeral parts)? Stage 1's rules depend on it.
