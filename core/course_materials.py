"""Read course materials locally and select passages for a classroom question."""
from __future__ import annotations

import codecs
import io
from collections import Counter
from concurrent.futures import CancelledError
import json
import math
from pathlib import Path
import posixpath
import re
import sqlite3
import stat
import threading
import unicodedata
import weakref
from xml.etree import ElementTree as ET
from zipfile import ZipFile


_FORMATS = {".pdf", ".docx", ".pptx", ".md", ".txt"}
_CHUNK_SIZE = 1000
_READ_SIZE = 64 * 1024
_SPACE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_REFERS_BACK = re.compile(r"\b(?:it|its|this|that|these|those|them|their|they|former|latter)\b"
                          r"|这个|那个|这些|那些|刚才|上述", re.IGNORECASE)
_STOP = set("""a an and are as at be been before being but by can could did do does for from had has have
how i if in into is it its me of on or our should so some than that the their them then there these they
this those to us was we were what when where which who why will with would you your about according again
also answer anyone anything class compare describe difference different discuss does example explain first
further give idea ideas just know like mean means more most one please question really say second someone
something such take tell think thought thoughts today two using use used want way whether work works would
actually approach approaches considering discussed here might now right said same seen still stuff talked
talking tell thing things too well yes okay matter matters apply
一个 什么 为什么 怎么 如何 这个 那个 这些 那些 我们 你们 可以 刚才 意思 请问 一下 哪些 一些 举个 例子
觉得 认为 关于 介绍 解释""".split())
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def _check(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()


def _terms(text):
    for token in _TOKEN_RE.findall(unicodedata.normalize("NFKC", text).casefold()):
        if token.isascii():
            if len(token) < 2 or token in _STOP:
                continue
            if len(token) > 4 and token.endswith("ies"):
                token = token[:-3] + "y"
            elif len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
                token = token[:-1]
            if token not in _STOP:
                yield token
        else:
            # Character bigrams let Chinese text match without a language model.
            for i in range(len(token) - 1):
                pair = token[i:i + 2]
                if pair not in _STOP:
                    yield pair


def _chunks(blocks):
    """Make overlapping passages without breaking a word at an input-block boundary."""
    pending = ""
    space_due = False
    for block in blocks:
        normalized = _SPACE.sub(" ", block)
        body = normalized.strip(" ")
        if not body:
            space_due = space_due or bool(block)
            continue
        if pending and (space_due or normalized.startswith(" ")):
            pending += " "
        pending += body
        space_due = normalized.endswith(" ")
        start = 0
        while len(pending) - start > _CHUNK_SIZE:
            high = start + _CHUNK_SIZE
            low = start + _CHUNK_SIZE // 2
            boundary = max(pending.rfind(mark, low, high)
                           for mark in (". ", "。", "! ", "? ", "；"))
            if boundary < 0:
                boundary = pending.rfind(" ", low, high)
            end = boundary + 1 if boundary >= 0 else high
            yield pending[start:end].strip()
            start = end - 100
        pending = pending[start:]
    if pending:
        yield pending.strip()


def _xml(archive, name):
    with archive.open(name) as stream:
        return ET.parse(stream).getroot()


class _OfficeText:
    """XMLParser target: collect visible text runs in the current read buffer."""

    def __init__(self, ns):
        self.text_tag = ns + "t"
        self.space_tags = {ns + tag for tag in ("p", "tab", "br", "cr")}
        self.in_text = False
        self.parts = []

    def start(self, tag, attrs):
        if tag == self.text_tag:
            self.in_text = True

    def data(self, text):
        if self.in_text:
            self.parts.append(text)

    def end(self, tag):
        if tag == self.text_tag:
            self.in_text = False
        elif tag in self.space_tags:
            self.parts.append(" ")


def _office_blocks(archive, name, ns, cancel_event):
    target = _OfficeText(ns)
    parser = ET.XMLParser(target=target)
    with archive.open(name) as stream:
        while block := stream.read(_READ_SIZE):
            _check(cancel_event)
            parser.feed(block)
            yield "".join(target.parts)
            target.parts.clear()
        parser.close()
        yield "".join(target.parts)


def _text_blocks(path, cancel_event):
    with path.open("rb") as stream:
        if stream.peek(3).startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        else:
            # GB18030 files may start with many pages of ASCII before the
            # first non-UTF-8 byte. Validate incrementally before publishing text.
            encoding = "utf-8-sig"
            decoder = codecs.getincrementaldecoder(encoding)()
            try:
                while block := stream.read(_READ_SIZE):
                    _check(cancel_event)
                    decoder.decode(block)
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                encoding = "gb18030"
            stream.seek(0)
        with io.TextIOWrapper(stream, encoding=encoding) as reader:
            while block := reader.read(_READ_SIZE):
                _check(cancel_event)
                yield block


def _sections(path, cancel_event):
    ext = path.suffix.lower()
    if ext in {".txt", ".md"}:
        for chunk in _chunks(_text_blocks(path, cancel_event)):
            yield "", chunk
    elif ext == ".pdf":
        from pypdf import PdfReader

        with path.open("rb") as stream:
            reader = PdfReader(stream)
            for number, page in enumerate(reader.pages, 1):
                _check(cancel_event)
                for chunk in _chunks((page.extract_text() or "",)):
                    yield f"第 {number} 页", chunk
    else:
        with ZipFile(path) as archive:
            if ext == ".docx":
                for chunk in _chunks(_office_blocks(archive, "word/document.xml", _W, cancel_event)):
                    yield "", chunk
                return
            presentation = _xml(archive, "ppt/presentation.xml")
            rels = _xml(archive, "ppt/_rels/presentation.xml.rels")
            targets = {rel.get("Id"): rel.get("Target") for rel in rels
                       if rel.get("Type", "").endswith("/slide") and rel.get("TargetMode") != "External"}
            for number, slide in enumerate(presentation.findall(f"{_P}sldIdLst/{_P}sldId"), 1):
                _check(cancel_event)
                target = targets[slide.attrib[_R + "id"]]
                part = posixpath.normpath(posixpath.join("ppt", target)).lstrip("/")
                for chunk in _chunks(_office_blocks(archive, part, _A, cancel_event)):
                    yield f"幻灯片 {number}", chunk


def _excluded(path, info):
    attrs = getattr(info, "st_file_attributes", 0)
    return (path.name.startswith((".", "~", "#")) or path.name.endswith(("~", "#"))
            or stat.S_ISLNK(info.st_mode)
            or bool(attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
                             | stat.FILE_ATTRIBUTE_REPARSE_POINT)))


class CourseMaterials:
    """Searchable snapshot backed by a private, disk-based temporary database."""

    def __init__(self):
        self._db = sqlite3.connect("", check_same_thread=False)
        self._lock = threading.Lock()
        # SQLite removes its temporary file after the last snapshot reader releases it.
        self._cleanup = weakref.finalize(self, self._db.close)
        self._db.executescript("""
            PRAGMA cache_size = -16384;
            CREATE TABLE passage (source TEXT, content TEXT, length INTEGER);
            CREATE TABLE hit (
                term TEXT, passage_id INTEGER, frequency INTEGER,
                PRIMARY KEY (term, passage_id)
            ) WITHOUT ROWID;
        """)
        self.file_count = 0
        self.skipped_count = 0
        self.passage_count = 0

    def close(self):
        with self._lock:
            self._cleanup()

    @classmethod
    def build(cls, folder: Path, cancel_event=None) -> CourseMaterials:
        folder = Path(folder)
        _check(cancel_event)
        if not folder.is_dir() or _excluded(folder, folder.lstat()):
            raise NotADirectoryError(f"无法读取课程资料文件夹：{folder}")
        index = cls()
        try:
            index._read_folder(folder, cancel_event)
            return index
        except BaseException:
            index.close()
            raise

    def _read_folder(self, folder, cancel_event):
        directories = [folder]
        while directories:
            _check(cancel_event)
            directory = directories.pop()
            try:
                entries = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                if directory == folder:
                    raise
                self.skipped_count += 1
                continue
            subdirs = []
            for path in entries:
                _check(cancel_event)
                try:
                    info = path.lstat()
                    if _excluded(path, info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        subdirs.append(path)
                        continue
                    if not stat.S_ISREG(info.st_mode) or path.suffix.lower() not in _FORMATS:
                        continue
                    count = self._read_file(path, path.relative_to(folder).as_posix(), cancel_event)
                except (CancelledError, sqlite3.Error, MemoryError):
                    raise
                except Exception:
                    # A failed parser rolls back this source's transaction.
                    self.skipped_count += 1
                    continue
                if count:
                    self.file_count += 1
                    self.passage_count += count
                else:
                    self.skipped_count += 1
            directories.extend(reversed(subdirs))
        _check(cancel_event)

    def _read_file(self, path, prefix, cancel_event):
        count = 0
        title = Counter(set(_terms(path.stem)))
        with self._db:
            for number, (location, chunk) in enumerate(_sections(path, cancel_event), 1):
                _check(cancel_event)
                tokens = Counter(_terms(chunk))
                if not tokens:
                    continue
                locator = location or f"文本段 {number}"
                row = self._db.execute("INSERT INTO passage VALUES (?, ?, ?)",
                                       (f"{prefix} · {locator}", chunk, sum(tokens.values())))
                tokens.update(title)
                self._db.executemany("INSERT INTO hit VALUES (?, ?, ?)",
                                     ((term, row.lastrowid, min(freq, 10)) for term, freq in tokens.items()))
                count += 1
        return count

    def search(self, transcript: list[str]) -> list[dict[str, str]]:
        if not transcript:
            return []
        latest_terms = set(_terms(transcript[-1]))
        weights = {}
        for line, weight in zip(reversed(transcript[-5:]), (4, 1.4, 1, .7, .45)):
            for term in _terms(line):
                weights.setdefault(term, weight)
        with self._lock:
            matches = {}
            for term, weight in weights.items():
                freq = self._db.execute("SELECT count(*) FROM hit WHERE term = ?", (term,)).fetchone()[0]
                if freq:
                    rarity = math.log1p((self.passage_count - freq + .5) / (freq + .5))
                    matches[term] = (weight * rarity, int(term in latest_terms))
            direct = not latest_terms.isdisjoint(matches)
            if not matches or (latest_terms and not direct and not _REFERS_BACK.search(transcript[-1])):
                return []

            # Rank on disk; read the full text only for the highest ranked IDs.
            ranked = self._db.execute("""
                SELECT h.passage_id,
                       sum(json_extract(q.value, '$[0]') * h.frequency
                           / (h.frequency + 1.1 + .004 * p.length)) AS score
                FROM json_each(?) AS q
                CROSS JOIN hit AS h ON h.term = q.key
                JOIN passage AS p ON p.rowid = h.passage_id
                GROUP BY h.passage_id
                HAVING ? = 0 OR max(json_extract(q.value, '$[1]')) = 1
                ORDER BY score DESC, h.passage_id
            """, (json.dumps(matches, ensure_ascii=False), int(direct)))
            results = []
            seen = set()
            best = 0
            for passage_id, score in ranked:
                best = max(best, score)
                if score < best * .40:
                    break
                source, text = self._db.execute("SELECT source, content FROM passage WHERE rowid = ?",
                                                (passage_id,)).fetchone()
                if text not in seen:
                    seen.add(text)
                    results.append({"source": source, "text": text})
                    if len(results) == 3:
                        break
            return results
