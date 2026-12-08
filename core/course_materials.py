"""Read course materials locally and select passages for a classroom question."""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from dataclasses import dataclass
import math
from pathlib import Path
import posixpath
import re
import stat
from types import MappingProxyType
from typing import Mapping
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile


_FORMATS = {".pdf", ".docx", ".pptx", ".md", ".txt"}
_FILE_LIMIT = 64 * 1024 * 1024
_XML_LIMIT = 12 * 1024 * 1024
_MAX_CHUNKS = 12_000
_CHUNK_SIZE = 1000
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


def _chunks(text):
    text = " ".join(text.split())
    start = 0
    while len(text) - start > _CHUNK_SIZE:
        high = start + _CHUNK_SIZE
        low = start + _CHUNK_SIZE // 2
        boundary = max(text.rfind(mark, low, high)
                       for mark in (". ", "。", "! ", "? ", "；"))
        if boundary < 0:
            boundary = text.rfind(" ", low, high)
        end = boundary + 1 if boundary >= 0 else high
        yield text[start:end].strip()
        start = end - 100
    if start < len(text):
        yield text[start:].strip()


def _xml(archive, name):
    if archive.getinfo(name).file_size > _XML_LIMIT:
        raise ValueError("Oversized XML part")
    return ET.fromstring(archive.read(name))


def _office_text(root, ns):
    paragraphs = []
    for paragraph in root.iter(ns + "p"):
        words = []
        for node in paragraph.iter():
            if node.tag == ns + "t":
                words.append(node.text or "")
            elif node.tag in {ns + "tab", ns + "br", ns + "cr"}:
                words.append(" ")
        if words:
            paragraphs.append("".join(words))
    return "\n".join(paragraphs)


def _sections(path, cancel_event):
    ext = path.suffix.lower()
    if ext in {".txt", ".md"}:
        if path.stat().st_size > _XML_LIMIT:
            raise ValueError("Oversized text file")
        data = path.read_bytes()
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("gb18030")
        yield "", text
    elif ext == ".pdf":
        from pypdf import PdfReader

        with path.open("rb") as stream:
            reader = PdfReader(stream)
            for number, page in enumerate(reader.pages, 1):
                _check(cancel_event)
                yield f"第 {number} 页", page.extract_text() or ""
    else:
        with ZipFile(path) as archive:
            if ext == ".docx":
                yield "", _office_text(_xml(archive, "word/document.xml"), _W)
                return
            presentation = _xml(archive, "ppt/presentation.xml")
            rels = _xml(archive, "ppt/_rels/presentation.xml.rels")
            targets = {rel.get("Id"): rel.get("Target") for rel in rels
                       if rel.get("Type", "").endswith("/slide") and rel.get("TargetMode") != "External"}
            for number, slide in enumerate(presentation.findall(f"{_P}sldIdLst/{_P}sldId"), 1):
                _check(cancel_event)
                target = targets[slide.attrib[_R + "id"]]
                part = posixpath.normpath(posixpath.join("ppt", target)).lstrip("/")
                yield f"幻灯片 {number}", _office_text(_xml(archive, part), _A)


def _excluded(path, info):
    attrs = getattr(info, "st_file_attributes", 0)
    return (path.name.startswith((".", "~", "#")) or path.name.endswith(("~", "#"))
            or stat.S_ISLNK(info.st_mode)
            or bool(attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
                             | stat.FILE_ATTRIBUTE_REPARSE_POINT)))


@dataclass(frozen=True, slots=True)
class _Passage:
    source: str
    text: str
    length: int


@dataclass(frozen=True, slots=True)
class CourseMaterials:
    _passages: tuple[_Passage, ...]
    _postings: Mapping[str, tuple[tuple[int, int], ...]]
    file_count: int
    skipped_count: int
    truncated: bool

    @classmethod
    def build(cls, folder: Path, cancel_event=None) -> CourseMaterials:
        folder = Path(folder)
        _check(cancel_event)
        if not folder.is_dir() or _excluded(folder, folder.lstat()):
            raise NotADirectoryError(f"无法读取课程资料文件夹：{folder}")
        passages = []
        postings = defaultdict(list)
        directories = [folder]
        files = skipped = 0
        truncated = False
        while directories and not truncated:
            _check(cancel_event)
            directory = directories.pop()
            try:
                entries = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                if directory == folder:
                    raise
                skipped += 1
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
                    if info.st_size > _FILE_LIMIT:
                        skipped += 1
                        continue
                    prefix = path.relative_to(folder).as_posix()
                    title = Counter(set(_terms(path.stem)))
                    new_passages = []
                    for location, section in _sections(path, cancel_event):
                        for index, chunk in enumerate(_chunks(section), 1):
                            _check(cancel_event)
                            tokens = Counter(_terms(chunk))
                            if not tokens:
                                continue
                            if len(new_passages) + len(passages) >= _MAX_CHUNKS:
                                truncated = True
                                break
                            locator = location or f"文本段 {index}"
                            passage = _Passage(f"{prefix} · {locator}", chunk, sum(tokens.values()))
                            new_passages.append((passage, tokens + title))
                        if truncated:
                            break
                except CancelledError:
                    raise
                except Exception:
                    # Parser failures are local to one source. Do not index a
                    # broken file partially or prevent the remaining files loading.
                    skipped += 1
                    continue
                if new_passages:
                    files += 1
                    for passage, counts in new_passages:
                        n = len(passages)
                        passages.append(passage)
                        for term, count in counts.items():
                            postings[term].append((n, min(count, 10)))
                elif not truncated:
                    skipped += 1
                if truncated:
                    break
            directories.extend(reversed(subdirs))
        return cls(tuple(passages), MappingProxyType({k: tuple(v) for k, v in postings.items()}),
                   files, skipped, truncated)

    def search(self, transcript: list[str]) -> list[dict[str, str]]:
        if not transcript:
            return []
        latest_terms = set(_terms(transcript[-1]))
        if (latest_terms and latest_terms.isdisjoint(self._postings)
                and not _REFERS_BACK.search(transcript[-1])):
            # A new named topic with no match must not retrieve the previous topic.
            return []
        weights = {}
        direct = set()
        for index, line in enumerate(reversed(transcript[-5:])):
            for term in _terms(line):
                if term not in self._postings:
                    continue
                if index == 0:
                    direct.add(term)
                weights.setdefault(term, (4, 1.4, 1, .7, .45)[index])
        scores = Counter()
        direct_hits = set()
        for term, weight in weights.items():
            hits = self._postings[term]
            rarity = math.log1p((len(self._passages) - len(hits) + .5) / (len(hits) + .5))
            for n, count in hits:
                length = self._passages[n].length
                scores[n] += weight * rarity * count / (count + 1.1 + .004 * length)
                if term in direct:
                    direct_hits.add(n)
        candidates = [n for n in scores if not direct_hits or n in direct_hits]
        candidates.sort(key=scores.__getitem__, reverse=True)
        results = []
        seen = set()
        for n in candidates:
            if scores[n] < scores[candidates[0]] * .40:
                break
            passage = self._passages[n]
            if passage.text not in seen:
                seen.add(passage.text)
                results.append({"source": passage.source, "text": passage.text})
                if len(results) == 3:
                    break
        return results
