from concurrent.futures import CancelledError
import threading
from zipfile import ZIP_DEFLATED, ZipFile

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

from core.course_materials import CourseMaterials


def pdf_with_pages(path, texts):
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for text in texts:
        page = writer.add_blank_page(width=600, height=800)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


def test_follows_office_order_and_objects_without_inventing_word_pages(tmp_path):
    folder = tmp_path / "Week 2"
    folder.mkdir()
    with ZipFile(folder / "Case.docx", "w") as z:
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        z.writestr("word/document.xml",
                   f'<w:document xmlns:w="{w}"><w:body><w:tbl><w:tr><w:tc><w:p>'
                   '<w:r><w:t>Bud</w:t></w:r><w:r><w:t>geted depreciation</w:t></w:r>'
                   '</w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
    with ZipFile(folder / "Lecture.pptx", "w") as z:
        p = "http://schemas.openxmlformats.org/presentationml/2006/main"
        r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        a = "http://schemas.openxmlformats.org/drawingml/2006/main"
        pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
        z.writestr("ppt/presentation.xml", f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst>'
                   '<p:sldId r:id="rId45"/><p:sldId r:id="rId8"/></p:sldIdLst></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{pkg}">'
                   f'<Relationship Id="rId45" Type="{r}/slide" Target="slides/slide42.xml"/>'
                   f'<Relationship Id="rId8" Type="{r}/slide" Target="/ppt/slides/slide1.xml"/>'
                   '</Relationships>')
        for number, text in [(42, "hospital operations"), (1, "Kalman filter")]:
            z.writestr(f"ppt/slides/slide{number}.xml",
                       f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><a:p><a:r><a:t>{text}</a:t>'
                       '</a:r></a:p></p:sld>')
    pdf_with_pages(folder / "Handout.pdf", ["break even", "An inflection point"])
    index = CourseMaterials.build(tmp_path)
    assert (index.file_count, index.skipped_count) == (3, 0)
    assert index.search(["What is the Kalman filter?"]) == [
        {"source": "Week 2/Lecture.pptx · 幻灯片 2", "text": "Kalman filter"}
    ]
    assert index.search(["Explain depreciation"]) == [
        {"source": "Week 2/Case.docx · 文本段 1", "text": "Budgeted depreciation"}
    ]
    assert index.search(["inflection"])[0]["source"] == "Week 2/Handout.pdf · 第 2 页"


def test_folder_skips_hidden_corrupt_and_scanned_files(tmp_path):
    (tmp_path / "notes.md").write_text("unique glacier material", encoding="utf-8-sig")
    (tmp_path / ".private").mkdir()
    (tmp_path / ".private" / "unseen.md").write_text("unique unseen")
    (tmp_path / "~$autodraft.docx").touch()
    (tmp_path / "broken.pdf").write_text("invalid")
    (tmp_path / "broken.docx").write_text("invalid")
    (tmp_path / "empty.txt").touch()
    (tmp_path / "ignored.mp3").touch()
    pdf_with_pages(tmp_path / "scanned.pdf", [""])
    result = CourseMaterials.build(tmp_path)
    assert result.file_count == 1
    assert result.skipped_count == 4
    assert not result.search(["What should we do?"])
    assert not result.search(["unseen"])


def test_query_prioritizes_question_and_uses_context_on_followup(tmp_path):
    (tmp_path / "Earlier.md").write_text("Orchid petals are delicate. Orchids grow slowly.")
    (tmp_path / "Later.txt").write_text("Hysteresis describes how past states affect present states.")
    idx = CourseMaterials.build(tmp_path)
    assert idx.search(["Let's discuss orchid petals.", "What is hysteresis?"])[0]["source"].startswith("Later")
    assert idx.search(["We are discussing hysteresis.", "Why does that matter?"])[0]["source"].startswith("Later")
    assert idx.search(["Please give us an example."]) == []
    assert idx.search(["What is pharmacokinetics?"]) == []
    assert idx.search(["We were discussing orchid petals.", "What is pharmacokinetics?"]) == []
    assert idx.search(["We were discussing hysteresis.", "Why does it persist?"])


def test_chinese_text_and_bounded_results(tmp_path):
    (tmp_path / "课件.txt").write_bytes(("什么是蝴蝶效应？蝴蝶效应描述初始条件的影响。" * 100).encode("utf-16"))
    index = CourseMaterials.build(tmp_path)
    result = index.search(["请问蝴蝶效应是什么？"])
    assert 1 <= len(result) <= 3
    assert all("蝴蝶效应" in item["text"] and len(item["text"]) <= 1000 for item in result)


def test_rebuilding_does_not_mix_results(tmp_path):
    (tmp_path / "a.md").write_text("glaciers")
    (tmp_path / "b.md").write_text("oceans")
    old = CourseMaterials.build(tmp_path)
    assert old.file_count == 2
    (tmp_path / "a.md").unlink()
    fresh = CourseMaterials.build(tmp_path)
    assert fresh.file_count == 1
    assert old.search(["glaciers"]) and not fresh.search(["glaciers"])


def test_large_text_and_final_file_survive_former_index_limits(tmp_path):
    manual = tmp_path / "manual.md"
    # Whitespace grows the file past 64 MiB without creating extra postings.
    # Long words keep the >12,000-passage regression inexpensive to tokenize.
    padding = b" " * (1024 * 1024)
    content = (b"geoscience" * 20 + b" ") * 1024
    with manual.open("wb") as output:
        for _ in range(54):
            output.write(padding)
        for _ in range(75):
            output.write(content)
        output.write(b" basalt tailmarker")
    assert manual.stat().st_size > 64 * 1024 * 1024
    (tmp_path / "z-final.txt").write_text("zephyr sentinel", encoding="utf-8")

    index = CourseMaterials.build(tmp_path)
    assert (index.file_count, index.skipped_count) == (2, 0)
    assert index.passage_count > 12_000
    assert "basalt tailmarker" in index.search(["tailmarker"])[0]["text"]
    assert index.search(["zephyr"])[0]["source"].startswith("z-final.txt")


def test_large_office_xml_preserves_final_paragraph(tmp_path):
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with ZipFile(tmp_path / "outline.docx", "w", compression=ZIP_DEFLATED) as archive:
        with archive.open("word/document.xml", "w") as xml:
            xml.write(f'<w:document xmlns:w="{w}"><w:body>'.encode())
            padding = b" " * (1024 * 1024)
            for _ in range(13):
                xml.write(padding)
            xml.write(b"<w:p><w:r><w:t>terminal epidote</w:t></w:r></w:p></w:body></w:document>")
    index = CourseMaterials.build(tmp_path)
    assert (index.file_count, index.skipped_count) == (1, 0)
    assert index.search(["epidote"])[0]["text"] == "terminal epidote"


@pytest.mark.parametrize("encoding", ["utf-8", "gb18030"])
def test_multibyte_text_survives_read_block_boundary(tmp_path, encoding):
    text = "轨道倾角与轨道周期"
    (tmp_path / "lecture.txt").write_bytes(b" " * 65535 + text.encode(encoding))
    index = CourseMaterials.build(tmp_path)
    assert index.search(["轨道倾角"])[0]["text"] == text


def test_late_parse_error_rolls_back_only_the_damaged_file(tmp_path, monkeypatch):
    from core import course_materials

    (tmp_path / "a-broken.txt").write_text("invalidated fragment")
    (tmp_path / "z-valid.txt").write_text("preserved fragment")
    original = course_materials._sections

    def fail_after_first_chunk(path, cancel_event):
        yield from original(path, cancel_event)
        if path.name == "a-broken.txt":
            raise ValueError("malformed end of document")

    monkeypatch.setattr(course_materials, "_sections", fail_after_first_chunk)
    index = CourseMaterials.build(tmp_path)
    assert (index.file_count, index.skipped_count, index.passage_count) == (1, 1, 1)
    assert not index.search(["invalidated"])
    assert index.search(["preserved"])[0]["source"].startswith("z-valid.txt")


def test_cancel_while_indexing_one_file(tmp_path, monkeypatch):
    from core import course_materials

    (tmp_path / "long.txt").touch()
    stop = threading.Event()

    def cancel_between_chunks(path, cancel_event):
        yield "", "first paragraph"
        stop.set()
        yield "", "last paragraph"

    monkeypatch.setattr(course_materials, "_sections", cancel_between_chunks)
    with pytest.raises(CancelledError):
        CourseMaterials.build(tmp_path, stop)


def test_cancel_no_folder_and_symlink(tmp_path):
    stop = threading.Event()
    stop.set()
    with pytest.raises(CancelledError):
        CourseMaterials.build(tmp_path, stop)
    with pytest.raises(OSError):
        CourseMaterials.build(tmp_path / "missing")
    selected = tmp_path / "selected"
    selected.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "outside.md").write_text("secret")
    try:
        (selected / "linked").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links not enabled")
    assert not CourseMaterials.build(selected).search(["secret"])
