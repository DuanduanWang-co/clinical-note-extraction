"""The ICD-10-CM library: finds codes by keyword. Read only; pipelines/prepare_icd10.py writes it."""
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE info (version TEXT NOT NULL);
CREATE TABLE codes (code TEXT PRIMARY KEY, title TEXT NOT NULL, extension INTEGER NOT NULL);
CREATE VIRTUAL TABLE wordings USING fts5 (code UNINDEXED, wording, tokenize = 'porter unicode61');
"""
# Words that say nothing about which disease it is
IGNORED = set("a an and as at both by for from in is of on or the to was were with".split())
SIDES = {"left": "left", "right": "right", "bilateral": "bilateral", "both": "bilateral"}
# Notes and the classification often use different words for the same thing
SAME = [group.split() for group in (
    "renal kidney nephro", "hepatic liver", "cardiac heart", "pulmonary lung", "cerebral brain",
    "gastric stomach", "ocular eye", "cutaneous skin", "vesical bladder", "osseous bone",
    "tumor neoplasm mass", "cancer carcinoma malignant",
    "metastasis metastases metastatic secondary", "lymphadenopathy adenopathy", "hemorrhage bleeding",
    "testicular testis testicle", "seizure epilepsy convulsion", "swelling edema",
    "chemotherapy antineoplastic", "arthralgia joint", "fever febrile pyrexia",
    "stenosis stricture narrowing",
    "rupture perforation", "dyspnea breathing")]
# "Secondary" is how the classification says metastatic, but in a note it usually means "caused by"
SYNONYMS = {word: group for group in SAME for word in group if word != "secondary"}
POOL = 300  # wordings ranked before they are grouped by code


@dataclass(frozen=True)
class Candidate:
    code: str
    title: str
    wording: str     # the wording that matched
    extension: bool  # the code still needs a 7th character


def write_library(path: Path, version: str, codes: list[tuple], wordings: list[tuple]) -> None:
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.executescript(SCHEMA)
            connection.execute("INSERT INTO info VALUES (?)", (version,))
            connection.executemany("INSERT INTO codes VALUES (?, ?, ?)", codes)
            connection.executemany("INSERT INTO wordings VALUES (?, ?)", wordings)
    finally:
        connection.close()


class CodeLibrary:
    def __init__(self, path: Path):
        if not path.is_file():
            raise FileNotFoundError(f"{path} not found. Run: python -m pipelines.prepare_icd10")
        self.uri = f"{path.resolve().as_uri()}?mode=ro"
        connection = self._connect()
        try:
            [self.version] = connection.execute("SELECT version FROM info").fetchone()
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.uri, uri=True)

    def find(self, code: str) -> Candidate | None:
        connection = self._connect()
        try:
            row = connection.execute("SELECT code, title, extension FROM codes WHERE code = ?",
                                     (code,)).fetchone()
        finally:
            connection.close()
        return Candidate(row[0], row[1], "", bool(row[2])) if row else None

    def has(self, code: str) -> bool:
        """Whether code is in this version, with or without its 7th character."""
        base = code[:7].rstrip("X").rstrip(".")
        connection = self._connect()
        try:
            return connection.execute("SELECT 1 FROM codes WHERE code = ? OR (code = ? AND extension)",
                                      (code, base)).fetchone() is not None
        finally:
            connection.close()

    def search(self, name: str, limit: int = 10) -> list[Candidate]:
        """Codes whose wording shares words with name, best match first."""
        words = re.findall(r"\w+", re.sub(r"\bsecondary to\b", " ", name.lower()))
        side = next((SIDES[word] for word in words if word in SIDES), None)
        wanted = dict.fromkeys(other for word in words if word not in IGNORED and word not in SIDES
                               for other in SYNONYMS.get(word, [word]))
        if not wanted:
            return []
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT w.code, c.title, w.wording, c.extension FROM wordings w "
                "JOIN codes c ON c.code = w.code WHERE wordings MATCH ? "
                "ORDER BY bm25(wordings), w.code LIMIT ?",
                (" OR ".join(f'"{word}"' for word in wanted), POOL)).fetchall()
            best: dict[str, Candidate] = {}
            for code, title, wording, extension in rows:
                candidate = Candidate(code, title, wording, bool(extension))
                for found in [*self._on_side(connection, candidate, side), candidate]:
                    best.setdefault(found.code, found)
                if len(best) >= limit:
                    break
        finally:
            connection.close()
        return list(best.values())[:limit]

    @staticmethod
    def _on_side(connection: sqlite3.Connection, candidate: Candidate, side: str | None) -> list[Candidate]:
        """The index names codes for an unspecified side only. Find the same title for the side asked for."""
        if not side:
            return []
        titles = [candidate.title[:match.start()] + side + candidate.title[match.end():]
                  for match in re.finditer(r"\bunspecified\b", candidate.title)]
        rows = connection.execute(
            "SELECT code, title, extension FROM codes WHERE substr(code, 1, 3) = ? "
            f"AND title COLLATE NOCASE IN ({', '.join('?' * len(titles))})", (candidate.code[:3], *titles))
        return [Candidate(code, title, candidate.wording, bool(extension)) for code, title, extension in rows]
