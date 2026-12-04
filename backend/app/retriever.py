"""Hybrid, access-controlled retrieval over Postgres.

1. The set of searchable chunks ("live") is computed in SQL: documents the user may read
   (app_readable_document_ids), only their current version, and only versions in force on
   the "as on" date. Every candidate query joins on it, so nothing the user may not read is
   scored, and nothing from a replaced version is ever returned. RLS on chunks/chunk_terms
   enforces the same rule a second time.
2. Keyword candidates: BM25 (k1=1.2, b=0.75) over our inverted index (chunk_terms), with
   N, avgdl and df computed over the live set.
3. Semantic candidates: cosine similarity with multilingual-e5-large embeddings (pgvector).
4. Exact clause candidates: chunks containing a clause number named in the question, and
   circulars that amend that clause.
5. Fusion: 0.55 * normalised semantic + 0.45 * normalised BM25, plus clause/table boosts.
   A clause named in the question boosts that unit and, slightly less, its sub-units.
6. Amendment linking (latest rule wins; amending 4.12 also supersedes 4.12.x) and
   same-rank disagreement detection.
7. Small-to-big expansion for the answer (within a budget): the other parts of a unit that
   was split at a page break, the whole subtree of a clause named in the question, and the
   parent unit when two or more of its sub-units were hit. Expanded passages come after the
   ranked ones and are marked expanded=True.
"""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from app import embeddings, pg
from app.auth import UserContext
from app.pdf_processor import extract_query_clauses
from app.textproc import analyze

BM25_K1 = 1.2
BM25_B = 0.75
SEMANTIC_WEIGHT = 0.55
KEYWORD_WEIGHT = 0.45
KEYWORD_CANDIDATES = 200
SEMANTIC_CANDIDATES = 50
EXPANSION_BUDGET_CHARS = 24_000   # ~6k tokens of excerpt text per answer

STOPWORDS = {
    "the", "is", "are", "was", "were", "a", "an", "of", "to", "in", "for", "on", "at",
    "by", "with", "from", "as", "it", "this", "that", "these", "those", "be", "or",
    "and", "not", "do", "does", "did", "what", "which", "who", "when", "where", "how",
    "can", "could", "should", "would", "will", "about", "tell", "me", "say", "says",
    "explain", "give", "show", "under", "per", "any", "all", "have", "has", "had",
}





@dataclass
class RetrievedPassage:
    chunk_id: int
    doc_id: int
    version_id: int
    doc_title: str
    doc_type: str
    package: str
    date_of_issue: str
    effective_date: str
    page_number: int
    chunk_type: str
    clause_numbers: List[str]
    content: str
    score: float
    keyword_score: float = 0.0
    semantic_score: float = 0.0
    # Clauses this passage's document (a circular) amends: [{"doc_id": target, "clause": "4.12.3"}]
    amendments: List[dict] = field(default_factory=list)
    amended_by: List[dict] = field(default_factory=list)
    is_latest_amendment: bool = False
    is_superseded: bool = False
    disagrees_with: List[dict] = field(default_factory=list)
    coverage: float = 1.0  # share of the question (weighted by word rarity) found in this passage
    # Structure
    chunk_index: int = 0
    node_ord: int = 0
    node_number: Optional[str] = None
    node_numbers: List[str] = field(default_factory=list)  # unit + numbered ancestors
    heading_path: str = ""
    part_no: int = 1
    part_count: int = 1
    expanded: bool = False  # added by small-to-big expansion, not ranked

    @property
    def amends_doc_id(self) -> Optional[int]:
        return self.amendments[0]["doc_id"] if self.amendments else None

    @property
    def amends_clause(self) -> Optional[str]:
        return self.amendments[0]["clause"] if self.amendments else None

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "version_id": self.version_id,
            "doc_title": self.doc_title,
            "doc_type": self.doc_type,
            "package": self.package,
            "date_of_issue": self.date_of_issue,
            "effective_date": self.effective_date,
            "page_number": self.page_number,
            "chunk_type": self.chunk_type,
            "clause_numbers": self.clause_numbers,
            "content": self.content,
            "score": round(float(self.score), 4),
            "keyword_score": round(float(self.keyword_score), 4),
            "semantic_score": round(float(self.semantic_score), 4),
            "coverage": round(float(self.coverage), 3),
            "amends_doc_id": self.amends_doc_id,
            "amends_clause": self.amends_clause,
            "amended_by": self.amended_by,
            "is_latest_amendment": self.is_latest_amendment,
            "is_superseded": self.is_superseded,
            "disagrees_with": self.disagrees_with,
            "heading_path": self.heading_path,
            "node_number": self.node_number,
            "part_no": self.part_no,
            "part_count": self.part_count,
            "expanded": self.expanded,
        }



def rewrite_followup_query(query: str, history: List[dict]) -> str:
    """Expand short follow-up questions like 'and for DBM?' using the previous user turn."""
    q = query.strip()
    if not history:
        return q

    words = re.findall(r"[A-Za-z0-9.+-]+", q)
    followup_starters = ("and ", "what about", "how about", "for ", "also ", "same for", "in case of")
    is_short_followup = len(words) <= 6 or q.lower().startswith(followup_starters)
    if not is_short_followup:
        return q

    # Find the most recent user message
    prev_user = ""
    for msg in reversed(history):
        if msg.get("role") == "user" and msg.get("content"):
            prev_user = msg["content"].strip()
            break
    if not prev_user:
        return q

    # Keep topic terms from previous turn, dropping road layer names if the new query names a different layer
    layers = {"embankment", "subgrade", "gsb", "wmm", "dbm", "bc"}
    new_lower = {w.lower() for w in words}
    new_has_layer = bool(layers & new_lower)

    prev_tokens = re.findall(r"[A-Za-z0-9.+-]+", prev_user)
    kept = []
    for tok in prev_tokens:
        tl = tok.lower()
        if tl in STOPWORDS:
            continue
        if new_has_layer and tl in layers:
            continue
        if tl not in new_lower:
            kept.append(tok)

    if not kept:
        return q
    return f"{' '.join(kept[:8])} {q}"




# Readable, current, in-force chunks' versions. Parameters: uid, as_on.
_LIVE_CTE = """
live AS (
    SELECT d.id AS document_id, d.current_version_id AS version_id, d.title, d.doc_type,
           coalesce(d.package_code, 'all') AS package, v.date_of_issue, v.effective_date
    FROM documents d
    JOIN app_readable_document_ids(%(uid)s) r ON r.document_id = d.id
    JOIN document_versions v ON v.id = d.current_version_id
    WHERE d.current_version_id IS NOT NULL
      AND (%(as_on)s::date IS NULL OR v.effective_date <= %(as_on)s::date)
)
"""


def _iso(d) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def _row_to_passage(row: dict, amendments: Dict[int, List[dict]]) -> RetrievedPassage:
    return RetrievedPassage(
        chunk_id=row["chunk_id"],
        doc_id=row["doc_id"],
        version_id=row["version_id"],
        doc_title=row["title"],
        doc_type=row["doc_type"],
        package=row["package"],
        date_of_issue=_iso(row["date_of_issue"]),
        effective_date=_iso(row["effective_date"]),
        page_number=row["page_number"],
        chunk_type=row["chunk_type"],
        clause_numbers=list(row["clause_numbers"] or []),
        content=row["content"],
        score=0.0,
        amendments=amendments.get(row["doc_id"], []),
        chunk_index=row["chunk_index"],
        node_ord=row["node_ord"],
        node_number=row["node_number"],
        node_numbers=list(row["node_numbers"] or []),
        heading_path=row["heading_path"] or "",
        part_no=row["part_no"],
        part_count=row["part_count"],
    )


_CHUNK_COLUMNS = """
    c.id AS chunk_id, c.document_id AS doc_id, c.version_id, c.page_number, c.chunk_index,
    c.chunk_type, c.clause_numbers, c.content,
    c.node_ord, c.node_number, c.node_numbers, c.heading_path, c.part_no, c.part_count,
    l.title, l.doc_type, l.package, l.date_of_issue, l.effective_date
"""


class _Corpus:
    """Corpus statistics over the live set, for BM25 and coverage."""

    def __init__(self, n: int, avgdl: float, df: Dict[str, int]):
        self.n = n
        self.avgdl = avgdl or 1.0
        self.df = df

    def bm25_idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def coverage_idf(self, term: str) -> float:
        # Smoothed IDF; unseen words get the maximum weight, so a question about something
        # the documents never mention ("salary") cannot be covered by its common words.
        return math.log((1 + self.n) / (1 + self.df.get(term, 0))) + 1


def _corpus_stats(conn, params: dict, terms: List[str]) -> _Corpus:
    row = conn.execute(
        f"""WITH {_LIVE_CTE}
            SELECT count(*) AS n, coalesce(avg(c.token_count), 0)::float AS avgdl
            FROM chunks c JOIN live l ON l.version_id = c.version_id""",
        params,
    ).fetchone()
    df: Dict[str, int] = {}
    if terms:
        for r in conn.execute(
            f"""WITH {_LIVE_CTE}
                SELECT t.term, count(*) AS df
                FROM chunk_terms t
                JOIN chunks c ON c.id = t.chunk_id
                JOIN live l ON l.version_id = c.version_id
                WHERE t.term = ANY(%(terms)s)
                GROUP BY t.term""",
            {**params, "terms": terms},
        ):
            df[r["term"]] = r["df"]
    return _Corpus(row["n"], row["avgdl"], df)


def _bm25(conn, params: dict, corpus: _Corpus, terms: List[str]) -> Dict[int, float]:
    if not terms or corpus.n == 0:
        return {}
    idfs = [corpus.bm25_idf(t) for t in terms]
    rows = conn.execute(
        f"""WITH {_LIVE_CTE},
            q AS (SELECT * FROM unnest(%(terms)s::text[], %(idfs)s::float8[]) AS q(term, idf))
            SELECT t.chunk_id,
                   sum(q.idf * t.tf * (%(k1)s + 1)
                       / (t.tf + %(k1)s * (1 - %(b)s + %(b)s * c.token_count / %(avgdl)s))) AS score
            FROM chunk_terms t
            JOIN q ON q.term = t.term
            JOIN chunks c ON c.id = t.chunk_id
            JOIN live l ON l.version_id = c.version_id
            GROUP BY t.chunk_id
            ORDER BY score DESC
            LIMIT %(limit)s""",
        {**params, "terms": terms, "idfs": idfs, "k1": BM25_K1, "b": BM25_B,
         "avgdl": corpus.avgdl, "limit": KEYWORD_CANDIDATES},
    )
    return {r["chunk_id"]: float(r["score"]) for r in rows}


def _semantic(conn, params: dict, qvec) -> Dict[int, float]:
    conn.execute("SET LOCAL hnsw.ef_search = 100")
    conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")  # keep results under filters
    rows = conn.execute(
        f"""WITH {_LIVE_CTE}
            SELECT c.id AS chunk_id, 1 - (c.embedding <=> %(qvec)s) AS sim
            FROM chunks c JOIN live l ON l.version_id = c.version_id
            ORDER BY c.embedding <=> %(qvec)s
            LIMIT %(limit)s""",
        {**params, "qvec": qvec, "limit": SEMANTIC_CANDIDATES},
    )
    return {r["chunk_id"]: float(r["sim"]) for r in rows}


def _similarities(conn, ids: List[int], qvec) -> Dict[int, float]:
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id, 1 - (embedding <=> %s) AS sim FROM chunks WHERE id = ANY(%s)", [qvec, ids]
    )
    return {r["id"]: float(r["sim"]) for r in rows}


def _clause_candidates(conn, params: dict, clauses: List[str]) -> Tuple[set, set, set]:
    """(chunks of / mentioning a named clause, chunks of its sub-units, chunks of circulars amending it)."""
    if not clauses:
        return set(), set(), set()
    p = {**params, "clauses": clauses}
    direct = {
        r["chunk_id"] for r in conn.execute(
            f"""WITH {_LIVE_CTE}
                SELECT c.id AS chunk_id FROM chunks c JOIN live l ON l.version_id = c.version_id
                WHERE c.clause_numbers && %(clauses)s::text[]""",
            p,
        )
    }
    subtree = {
        r["chunk_id"] for r in conn.execute(
            f"""WITH {_LIVE_CTE}
                SELECT c.id AS chunk_id FROM chunks c JOIN live l ON l.version_id = c.version_id
                WHERE c.node_numbers && %(clauses)s::text[]""",
            p,
        )
    } - direct
    amending = {
        r["chunk_id"] for r in conn.execute(
            f"""WITH {_LIVE_CTE}
                SELECT c.id AS chunk_id FROM chunks c JOIN live l ON l.version_id = c.version_id
                WHERE EXISTS (SELECT 1 FROM document_amendments a
                              WHERE a.circular_document_id = c.document_id AND a.clause = ANY(%(clauses)s))""",
            p,
        )
    }
    return direct, subtree, amending


def _amendments_for(conn, doc_ids: List[int]) -> Dict[int, List[dict]]:
    out: Dict[int, List[dict]] = {}
    if not doc_ids:
        return out
    for r in conn.execute(
        """SELECT circular_document_id, target_document_id, clause FROM document_amendments
           WHERE circular_document_id = ANY(%s) ORDER BY id""",
        [doc_ids],
    ):
        out.setdefault(r["circular_document_id"], []).append(
            {"doc_id": r["target_document_id"], "clause": r["clause"]}
        )
    return out


def _load_passages(conn, params: dict, ids: List[int]) -> List[RetrievedPassage]:
    if not ids:
        return []
    rows = conn.execute(
        f"""WITH {_LIVE_CTE}
            SELECT {_CHUNK_COLUMNS}
            FROM chunks c JOIN live l ON l.version_id = c.version_id
            WHERE c.id = ANY(%(ids)s)""",
        {**params, "ids": ids},
    ).fetchall()
    amendments = _amendments_for(conn, sorted({r["doc_id"] for r in rows}))
    return [_row_to_passage(r, amendments) for r in rows]


def _normalise(values: Dict[int, float], floor: Optional[float] = None) -> Dict[int, float]:
    if not values:
        return {}
    top = max(values.values())
    low = min(values.values()) if floor is None else floor
    span = top - low
    if span <= 1e-9:
        return {k: (1.0 if v > 0 else 0.0) for k, v in values.items()}
    return {k: max(0.0, min(1.0, (v - low) / span)) for k, v in values.items()}


def retrieve_passages(
    query: str,
    user: UserContext,
    top_k: int = 5,
    as_on_date: Optional[str] = None,
    history: Optional[List[dict]] = None,
    conn=None,
) -> Tuple[List[RetrievedPassage], str]:
    if conn is None:
        with pg.session(user.id) as c:
            return retrieve_passages(query, user, top_k, as_on_date, history, conn=c)

    effective_query = rewrite_followup_query(query, history or [])
    query_clauses = extract_query_clauses(effective_query)
    params = {"uid": user.id, "as_on": as_on_date or None}
    terms = list(dict.fromkeys(analyze(effective_query)))

    corpus = _corpus_stats(conn, params, terms)
    if corpus.n == 0:
        return [], effective_query

    bm25 = _bm25(conn, params, corpus, terms)
    qvec = embeddings.embed_query(effective_query)
    sem = _semantic(conn, params, qvec)
    clause_direct, clause_subtree, clause_amending = _clause_candidates(conn, params, query_clauses)

    ids = set(bm25) | set(sem) | clause_direct | clause_subtree | clause_amending
    sims = dict(sem)
    sims.update(_similarities(conn, [i for i in ids if i not in sims], qvec))

    # BM25 normalised by the best hit; similarity normalised between the weakest semantic
    # candidate and the best one (e5 similarities sit in a narrow band, e.g. 0.75-0.9).
    kw_norm = _normalise({i: bm25.get(i, 0.0) for i in ids}, floor=0.0)
    sem_floor = min(sem.values()) if sem else None
    sem_norm = _normalise({i: sims.get(i, 0.0) for i in ids}, floor=sem_floor)

    q_lower = effective_query.lower()
    wants_table = any(w in q_lower for w in ("table", "frequency", "test", "limit", "requirement", "layer"))
    scored = []
    for p in _load_passages(conn, params, list(ids)):
        p.keyword_score = bm25.get(p.chunk_id, 0.0)
        p.semantic_score = sims.get(p.chunk_id, 0.0)
        score = SEMANTIC_WEIGHT * sem_norm.get(p.chunk_id, 0.0) + KEYWORD_WEIGHT * kw_norm.get(p.chunk_id, 0.0)
        if p.chunk_id in clause_direct:
            score += 0.75  # Variant A: a named clause wins even if vector search ranks it low
        elif p.chunk_id in clause_subtree:
            score += 0.6   # its sub-units ("clause 4.12" -> 4.12.1, 4.12.2, ...)
        if p.chunk_id in clause_amending:
            score += 0.85
        if p.chunk_type == "table" and wants_table:
            score += 0.12
        p.score = score
        scored.append(p)

    scored.sort(key=lambda p: (p.score, -p.chunk_id), reverse=True)
    candidates = scored[: max(top_k * 2, 12)]
    top_passages = candidates[:top_k]

    top_passages = _attach_amendments(conn, params, top_passages, top_k=top_k)

    pool_by_id = {p.chunk_id: p for p in top_passages}
    for c in candidates:
        pool_by_id.setdefault(c.chunk_id, c)
    _score_coverage(list(pool_by_id.values()), effective_query, corpus)

    top_passages = _attach_same_rank_conflicts(
        top_passages, candidates, effective_query, query_clauses, top_k=top_k
    )
    top_passages = _expand(conn, params, top_passages, query_clauses)
    return top_passages, effective_query



GENERIC_QUERY_WORDS = {
    "need", "needed", "required", "require", "requirement", "allowed", "permitted", "mean", "means",
    "according", "mentioned", "specified", "given", "used", "use", "current", "latest", "new",
    "old", "rule", "rules", "say", "says", "clause", "document", "documents", "project",
}




def _amend_map(conn, params: dict) -> Dict[Tuple[int, str], List[dict]]:
    out: Dict[Tuple[int, str], List[dict]] = {}
    for c in conn.execute(
        f"""WITH {_LIVE_CTE}
            SELECT a.circular_document_id AS id, l.title, l.effective_date, a.target_document_id, a.clause
            FROM document_amendments a JOIN live l ON l.document_id = a.circular_document_id
            ORDER BY l.effective_date DESC, a.circular_document_id DESC""",
        params,
    ):
        out.setdefault((c["target_document_id"], c["clause"]), []).append(
            {"doc_id": c["id"], "title": c["title"], "effective_date": _iso(c["effective_date"]),
             "amends_clause": c["clause"]}
        )
    return out


def _expand(conn, params: dict, passages: List[RetrievedPassage], query_clauses: List[str]) -> List[RetrievedPassage]:
    """Small-to-big: give the model whole units, not fragments, within EXPANSION_BUDGET_CHARS."""
    if not passages:
        return passages
    have = {p.chunk_id for p in passages}
    used = sum(len(p.content) for p in passages)
    extra: List[RetrievedPassage] = []
    amends = None

    def add(where: str, args: dict, flags_from: Optional[RetrievedPassage] = None) -> None:
        nonlocal used, amends
        rows = conn.execute(
            f"""WITH {_LIVE_CTE}
                SELECT {_CHUNK_COLUMNS}
                FROM chunks c JOIN live l ON l.version_id = c.version_id
                WHERE {where}
                ORDER BY c.chunk_index""",
            {**params, **args},
        ).fetchall()
        new = [r for r in rows if r["chunk_id"] not in have]
        if not new:
            return
        amendments = _amendments_for(conn, sorted({r["doc_id"] for r in new}))
        for r in new:
            if used + len(r["content"]) > EXPANSION_BUDGET_CHARS:
                return
            p = _row_to_passage(r, amendments)
            p.expanded = True
            if flags_from is not None:   # another part of the same unit: same status
                p.is_superseded, p.amended_by = flags_from.is_superseded, list(flags_from.amended_by)
                p.is_latest_amendment = flags_from.is_latest_amendment
            else:                        # a sub-unit: check its own amendment status
                if amends is None:
                    amends = _amend_map(conn, params)
                for num in p.node_numbers + p.clause_numbers:
                    circs = amends.get((p.doc_id, num))
                    if circs:
                        p.is_superseded, p.amended_by = True, circs
                        break
            have.add(p.chunk_id)
            used += len(p.content)
            extra.append(p)

    # 1. The rest of a unit that was split at a page break or by size
    for p in passages:
        if p.part_count > 1:
            add("c.version_id = %(v)s AND c.node_ord = %(n)s", {"v": p.version_id, "n": p.node_ord}, flags_from=p)
    # 2. A clause named in the question: the clause and all its sub-units
    for qc in query_clauses:
        for v in dict.fromkeys(p.version_id for p in passages if qc in p.node_numbers):
            add("c.version_id = %(v)s AND %(num)s = ANY(c.node_numbers)", {"v": v, "num": qc})
    # 3. Two or more sub-units of one parent were hit: give the parent unit whole
    siblings: Dict[Tuple[int, str], set] = {}
    for p in passages:
        if len(p.node_numbers) >= 2:
            siblings.setdefault((p.version_id, p.node_numbers[-2]), set()).add(p.node_ord)
    for (v, parent), ords in siblings.items():
        if len(ords) >= 2:
            add("c.version_id = %(v)s AND %(num)s = ANY(c.node_numbers)", {"v": v, "num": parent})
    return passages + extra


_GENERIC_TERMS = None


def _generic_terms() -> set:
    global _GENERIC_TERMS
    if _GENERIC_TERMS is None:
        _GENERIC_TERMS = {t for w in GENERIC_QUERY_WORDS for t in analyze(w)}
    return _GENERIC_TERMS


def _score_coverage(passages: List[RetrievedPassage], query: str, corpus: _Corpus) -> None:
    """
    How much of the question each passage contains, weighted by how rare each word is.
    "Salary of the project director" matches a clause mentioning the Project Director,
    but "salary" (the word that matters) is missing, so coverage stays low.
    Uses the same preprocessing as the BM25 index, so "cubes"/"cube" and "%"/"percent" match.
    """
    generic = _generic_terms()
    terms = [t for t in dict.fromkeys(analyze(query)) if t not in generic]
    weights = {t: corpus.coverage_idf(t) for t in terms}
    total = sum(weights.values())
    if not total:
        return
    for p in passages:
        present = set(analyze(f"{p.doc_title} {p.content}"))
        p.coverage = sum(w for t, w in weights.items() if t in present) / total


def _attach_amendments(conn, params: dict, passages: List[RetrievedPassage], top_k: int) -> List[RetrievedPassage]:
    """
    Link base clauses with their amending circulars (still enforcing access & as-on date:
    only circulars in the live set count). If a circular amends a retrieved clause, pull in
    the circular and mark it latest. If a circular was retrieved directly, also pull in the
    base clause so both are cited.
    """
    circular_rows = conn.execute(
        f"""WITH {_LIVE_CTE}
            SELECT a.circular_document_id AS id, l.title, l.date_of_issue, l.effective_date,
                   a.target_document_id AS amends_doc_id, a.clause AS amends_clause
            FROM document_amendments a
            JOIN live l ON l.document_id = a.circular_document_id
            ORDER BY l.effective_date DESC, l.date_of_issue DESC, a.circular_document_id DESC""",
        params,
    ).fetchall()
    if not circular_rows:
        return passages

    amend_map: Dict[Tuple[int, str], List[dict]] = {}
    for c in circular_rows:
        c = {**c, "date_of_issue": _iso(c["date_of_issue"]), "effective_date": _iso(c["effective_date"])}
        amend_map.setdefault((c["amends_doc_id"], c["amends_clause"]), []).append(c)

    by_chunk_id: Dict[int, RetrievedPassage] = {p.chunk_id: p for p in passages}
    extras: List[RetrievedPassage] = []
    doc_cache: Dict[int, List[RetrievedPassage]] = {}

    def doc_chunks(doc_id: int) -> List[RetrievedPassage]:
        if doc_id not in doc_cache:
            rows = conn.execute(
                f"""WITH {_LIVE_CTE}
                    SELECT {_CHUNK_COLUMNS}
                    FROM chunks c JOIN live l ON l.version_id = c.version_id
                    WHERE c.document_id = %(doc)s
                    ORDER BY c.page_number, c.chunk_index""",
                {**params, "doc": doc_id},
            ).fetchall()
            amendments = _amendments_for(conn, [doc_id])
            doc_cache[doc_id] = [_row_to_passage(r, amendments) for r in rows]
        return doc_cache[doc_id]

    def fetch_doc_chunks(doc_id: int, clause: Optional[str] = None) -> List[RetrievedPassage]:
        rows = doc_chunks(doc_id)
        matched = [
            r for r in rows
            if clause is None or clause in r.clause_numbers or clause in r.node_numbers or clause in r.content
        ]
        picked = matched[:2] if matched else rows[:1]
        # Fresh copies so flags set here don't leak between callers
        return [RetrievedPassage(**{**r.__dict__, "amended_by": [], "disagrees_with": []}) for r in picked]

    def meta(circs: List[dict]) -> List[dict]:
        return [
            {"doc_id": c["id"], "title": c["title"], "effective_date": c["effective_date"],
             "amends_clause": c["amends_clause"]}
            for c in circs
        ]

    def promote(chunk: RetrievedPassage, score: float) -> None:
        existing = by_chunk_id.get(chunk.chunk_id)
        if existing is None:
            chunk.score = score
            chunk.is_latest_amendment = True
            by_chunk_id[chunk.chunk_id] = chunk
            extras.append(chunk)
        else:
            existing.is_latest_amendment = True
            existing.score = max(existing.score, score)

    top_score = passages[0].score if passages else 0.0
    min_amend_score = max(0.22, top_score * 0.65)

    for p in list(passages):
        if p.score < min_amend_score:
            continue

        # Case A: base document clause that has amending circular(s). The unit's ancestors
        # count too: a circular amending 4.12 supersedes 4.12.3.
        for cl in dict.fromkeys(p.clause_numbers + p.node_numbers):
            circs = amend_map.get((p.doc_id, cl))
            if circs:
                p.amended_by = meta(circs)
                p.is_superseded = True
                for c_chunk in fetch_doc_chunks(circs[0]["id"]):
                    promote(c_chunk, p.score + 0.15)

        # Case B: the passage is itself a circular -> pull in the base clause(s)
        for am in p.amendments if p.doc_type == "circular" else []:
            circs = amend_map.get((am["doc_id"], am["clause"]), [])
            if not circs:
                continue  # circular not in force on the as-on date
            if circs[0]["id"] == p.doc_id:
                p.is_latest_amendment = True
            else:
                p.is_superseded = True
                for c_chunk in fetch_doc_chunks(circs[0]["id"]):
                    promote(c_chunk, p.score + 0.20)
            for b_chunk in fetch_doc_chunks(am["doc_id"], clause=am["clause"]):
                existing = by_chunk_id.get(b_chunk.chunk_id)
                if existing is None:
                    b_chunk.is_superseded = True
                    b_chunk.amended_by = meta(circs)
                    b_chunk.score = max(0.05, p.score - 0.05)
                    by_chunk_id[b_chunk.chunk_id] = b_chunk
                    extras.append(b_chunk)
                else:
                    existing.is_superseded = True
                    existing.amended_by = meta(circs)

    combined = list(by_chunk_id.values())
    combined.sort(key=lambda x: x.score, reverse=True)
    return combined[: max(top_k, 6)]


_UNIT_ALIASES = {
    "m": "m", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "km": "km", "kilometer": "km", "kilometers": "km",
    "mm": "mm", "cm": "cm",
    "km/h": "km/h", "kmph": "km/h", "kph": "km/h",
    "day": "days", "days": "days",
    "hr": "hours", "hrs": "hours", "hour": "hours", "hours": "hours",
    "month": "months", "months": "months",
    "year": "years", "years": "years",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "%": "%", "percent": "%", "pct": "%",
    "lux": "lux",
    "kg": "kg", "kn": "kn", "mt": "mt", "ton": "mt", "tons": "mt", "tonne": "mt", "tonnes": "mt",
    "lakh": "lakh", "lakhs": "lakh", "crore": "crore", "crores": "crore",
    "sqm": "sqm", "cum": "cum",
    "deg": "deg", "degree": "deg", "degrees": "deg",
    "hp": "hp",
}

_NOISE_MASK_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b\d+\+\d+\b"
    r"|\b(?:clause|sub-clause|cl\.?|section|table|item|mom|circular|page|fig\.?|no\.?)\s*\d+(?:\.\d+)*\b"
    r"|\b(?:nh|sh|is|irc|pkg)-?\s*\d+\b",
    re.IGNORECASE,
)
_NUM_UNIT_RE = re.compile(r"(?<!\d\.)\b(\d+(?:\.\d+)?)\s*(%|km/h|[a-zA-Z]+)?")
_GRADE_RE = re.compile(r"\b([a-zA-Z]{1,4})-?(\d{2,3})\b")
_NEG_RE = re.compile(
    r"\b(?:not|never|neither|prohibited|forbidden|banned|barred|disallowed|exempt|waived|rejected)\b"
    r"|\bno\s+(?:[a-z]+\s+){0,2}(?:permitted|allowed|required|work|laying|paving|use)\b",
    re.IGNORECASE,
)
_POS_RE = re.compile(r"\b(?:permitted|allowed|shall|must|mandatory|required|approved|compulsory)\b", re.IGNORECASE)
_NON_GRADE_PREFIXES = {"nh", "sh", "is", "irc", "pkg", "mom", "item", "page", "no", "fig", "cl", "p"}


def _topic_stems(text: str) -> set:
    words = re.findall(r"[a-zA-Z]{3,}", text.lower())
    return {w[:5] for w in words if w not in STOPWORDS and w not in GENERIC_QUERY_WORDS and w not in _UNIT_ALIASES}


def _extract_quantities(text: str) -> List[Tuple[float, str, set]]:
    cleaned = _NOISE_MASK_RE.sub(" ", text)
    items: List[Tuple[float, str, set]] = []

    for m in _NUM_UNIT_RE.finditer(cleaned):
        val = float(m.group(1))
        raw_u = (m.group(2) or "").lower()
        if raw_u in _UNIT_ALIASES:
            unit = _UNIT_ALIASES[raw_u]
        elif raw_u and raw_u not in STOPWORDS and len(raw_u) > 2:
            unit = raw_u.rstrip("s") if len(raw_u) > 3 else raw_u
        else:
            continue
        window = cleaned[max(0, m.start() - 75) : min(len(cleaned), m.end() + 75)]
        items.append((val, unit, _topic_stems(window)))

    for m in _GRADE_RE.finditer(cleaned):
        prefix = m.group(1).lower()
        if prefix in _NON_GRADE_PREFIXES or prefix in STOPWORDS:
            continue
        val = float(m.group(2))
        window = cleaned[max(0, m.start() - 75) : min(len(cleaned), m.end() + 75)]
        items.append((val, f"grade:{prefix}", _topic_stems(window)))

    return items


def _same_rank_non_amending(a: RetrievedPassage, b: RetrievedPassage) -> bool:
    if a.doc_id == b.doc_id or a.doc_type != b.doc_type:
        return False
    if a.is_superseded or b.is_superseded:
        return False
    if any(am["doc_id"] == b.doc_id for am in a.amendments) or any(am["doc_id"] == a.doc_id for am in b.amendments):
        return False
    # Two circulars amending the same clause form a chain (latest wins), not a disagreement
    if {(am["doc_id"], am["clause"]) for am in a.amendments} & {(am["doc_id"], am["clause"]) for am in b.amendments}:
        return False
    return True


def _passages_disagree(a: RetrievedPassage, b: RetrievedPassage, query: str) -> bool:
    q_stems = _topic_stems(query)
    shared_clauses = set(a.clause_numbers) & set(b.clause_numbers)

    # 1. Numeric / unit / material-grade disagreement in shared topic context
    qa = _extract_quantities(a.content)
    qb = _extract_quantities(b.content)
    vals_by_unit_a: Dict[str, set] = {}
    vals_by_unit_b: Dict[str, set] = {}
    for v, u, _ in qa:
        vals_by_unit_a.setdefault(u, set()).add(v)
    for v, u, _ in qb:
        vals_by_unit_b.setdefault(u, set()).add(v)

    for va, ua, ctxa in qa:
        for vb, ub, ctxb in qb:
            if ua != ub or va == vb:
                continue
            # Ignore when both passages share that exact value elsewhere (e.g. multi-row table)
            if va in vals_by_unit_b.get(ua, set()) and vb in vals_by_unit_a.get(ub, set()):
                continue
            shared_ctx = ctxa & ctxb
            if shared_ctx and ((shared_ctx & q_stems) or shared_clauses):
                return True

    # 2. Opposite polarity (permitted/mandatory vs prohibited/not allowed) on shared sentences
    sents_a = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", a.content) if len(s.strip()) > 12]
    sents_b = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", b.content) if len(s.strip()) > 12]
    for sa in sents_a:
        stems_a = _topic_stems(sa)
        neg_a = bool(_NEG_RE.search(sa))
        pos_a = bool(_POS_RE.search(sa)) and not neg_a
        if not (neg_a or pos_a):
            continue
        for sb in sents_b:
            stems_b = _topic_stems(sb)
            neg_b = bool(_NEG_RE.search(sb))
            pos_b = bool(_POS_RE.search(sb)) and not neg_b
            if not ((pos_a and neg_b) or (neg_a and pos_b)):
                continue
            shared = stems_a & stems_b
            if len(shared) >= 2 and ((shared & q_stems) or shared_clauses):
                return True

    return False


def _attach_same_rank_conflicts(
    top_passages: List[RetrievedPassage],
    candidates: List[RetrievedPassage],
    query: str,
    query_clauses: List[str],
    top_k: int,
) -> List[RetrievedPassage]:
    """
    Variant D: if two relevant documents of the same rank disagree and neither amends the other,
    tag both and keep both at the top so the assistant presents both with dates without choosing.
    """
    if not top_passages:
        return top_passages

    by_id: Dict[int, RetrievedPassage] = {p.chunk_id: p for p in top_passages}
    for c in candidates:
        by_id.setdefault(c.chunk_id, c)

    top_score = top_passages[0].score
    relevant_pool = [
        p for p in by_id.values()
        if not p.is_superseded
        and p.score >= max(0.14, top_score * 0.45)
        and (
            p.coverage >= 0.45
            or (query_clauses and any(qc in p.clause_numbers for qc in query_clauses))
        )
    ]
    relevant_pool.sort(key=lambda p: p.score, reverse=True)

    conflict_ids = set()
    for i, pa in enumerate(relevant_pool):
        for pb in relevant_pool[i + 1 :]:
            if _same_rank_non_amending(pa, pb) and _passages_disagree(pa, pb, query):
                conflict_ids.add(pa.chunk_id)
                conflict_ids.add(pb.chunk_id)
                pa.disagrees_with.append({
                    "doc_id": pb.doc_id,
                    "title": pb.doc_title,
                    "date_of_issue": pb.date_of_issue,
                    "effective_date": pb.effective_date,
                    "page_number": pb.page_number,
                })
                pb.disagrees_with.append({
                    "doc_id": pa.doc_id,
                    "title": pa.doc_title,
                    "date_of_issue": pa.date_of_issue,
                    "effective_date": pa.effective_date,
                    "page_number": pa.page_number,
                })

    if not conflict_ids:
        return top_passages

    # Bring conflicting same-rank passages into the top slots (preserving chronological readability inside top)
    conflicts = [p for p in relevant_pool if p.chunk_id in conflict_ids]
    conflicts.sort(key=lambda p: (p.effective_date, p.date_of_issue, p.doc_id))
    others = [p for p in top_passages if p.chunk_id not in conflict_ids]
    return (conflicts + others)[: max(top_k, 6)]

