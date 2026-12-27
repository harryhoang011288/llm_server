"""What the server reads from a PowerPoint file: texts, tables, charts and SmartArt (office_tools/_mcp_ppt.py)."""
import datetime as dt
import io
import zipfile

import pytest

from llmserver.extract import extract_text
from llmserver.office_base import OfficeError
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DGM = "http://schemas.openxmlformats.org/drawingml/2006/diagram"


def smart_art(slide, texts):
    """SmartArt as PowerPoint saves it: the drawing on the slide only points to the part with its texts."""
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI
    from pptx.oxml import parse_xml
    points = "".join(f'<dgm:pt modelId="{i}"><dgm:t><a:bodyPr/><a:p>{"".join(f"<a:r><a:t>{run}</a:t></a:r>" for run in text)}</a:p></dgm:t></dgm:pt>' for i, text in enumerate(texts))
    data = f'<dgm:dataModel xmlns:dgm="{DGM}" xmlns:a="{A}"><dgm:ptLst>{points}</dgm:ptLst></dgm:dataModel>'
    part = Part(PackURI("/ppt/diagrams/data1.xml"), "application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml", slide.part.package, data.encode())
    key = slide.part.relate_to(part, REL + "/diagramData")
    slide.shapes._spTree.append(parse_xml(
        f'<p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="{A}" xmlns:r="{REL}"><p:nvGraphicFramePr><p:cNvPr id="9" name="Steps"/>'
        f'<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="9" cy="9"/></p:xfrm><a:graphic><a:graphicData uri="{DGM}">'
        f'<dgm:relIds xmlns:dgm="{DGM}" r:dm="{key}" r:lo="{key}" r:qs="{key}" r:cs="{key}"/></a:graphicData></a:graphic></p:graphicFrame>'))


def test_charts_and_smart_art():
    """"What was the revenue in Q2?" found nothing on a slide whose numbers are in a chart."""
    from pptx import Presentation
    from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData
    from pptx.enum.chart import XL_CHART_TYPE as KIND
    deck = Presentation()

    def slide(title):
        page = deck.slides.add_slide(deck.slide_layouts[5])
        page.shapes.title.text = title
        return page

    def chart(title, kind, data, categories=(), **series):
        if categories:
            data.categories = categories
        for name, values in series.items():
            data.add_series(name, values)
        return slide(title).shapes.add_chart(kind, 0, 0, 3_000_000, 2_000_000, data).chart
    first = chart("Doanh thu", KIND.COLUMN_CLUSTERED, CategoryChartData(), ["Q1", "Q2", "Q3"], Hue=(1.5, 2, None), Vinh=(3, 4.25, 1e6))
    first.has_title = True
    first.chart_title.text_frame.text = "Theo quý"
    chart("Days", KIND.LINE, CategoryChartData(), [dt.date(2026, 1, 31), dt.date(2026, 2, 28)], Sales=(1, 2))
    points = XyChartData()
    for x, y in ((0.5, 2), (3, 4)):
        (points[0] if len(points) else points.add_series("Run")).add_data_point(x, y)
    chart("Points", KIND.XY_SCATTER, points)
    bubbles = BubbleChartData()
    bubbles.add_series("Size").add_data_point(1, 2, 3)
    chart("Bubbles", KIND.BUBBLE, bubbles)
    smart_art(slide("Kế hoạch"), [["Lập ", "kế hoạch"], [], ["Thực hiện"]])
    out = io.BytesIO()
    deck.save(out)
    pages = [page.strip().split("\n") for page in extract_text("Deck.pptx", out.getvalue()).split("[Slide ")[1:]]
    assert pages == [["1]", "Doanh thu", "Theo quý", "| Hue | Vinh", "Q1 | 1.5 | 3", "Q2 | 2 | 4.25", "Q3 |  | 1000000"], ["2]", "Days", "| Sales", "2026-01-31 | 1", "2026-02-28 | 2"],
                     ["3]", "Points", "| Run", "0.5 | 2", "3 | 4"], ["4]", "Bubbles", "| Size", "1 | 2"], ["5]", "Kế hoạch", "Lập kế hoạch", "Thực hiện"]]


def test_slides_are_deleted(tmp_path):
    """"Xóa slide 4" ended in "Supply a title, body or destination"."""
    from pptx import Presentation
    from llmserver.office_verify import run
    from llmserver.tool_files import FileStore
    from office_tools._mcp_files import Store
    from office_tools._mcp_ppt import ppt_edit_slide
    store, deck, out = Store(FileStore(str(tmp_path)), "owner"), Presentation(), io.BytesIO()
    for title in "ABCD":
        page = deck.slides.add_slide(deck.slide_layouts[1])
        page.shapes.title.text, page.notes_slide.notes_text_frame.text = title, f"secret {title}"
    listed = "".join(f'<p14:sldId id="{item.id}"/>' for item in deck.slides._sldIdLst)
    from pptx.oxml import parse_xml
    deck._element.append(parse_xml(
        '<p:extLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:ext uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}">'
        f'<p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"><p14:section name="All" id="{{9E0F7A43-5C1B-4B0A-8C62-0A5B7E1F2C3D}}"><p14:sldIdLst>{listed}</p14:sldIdLst>'
        "</p14:section></p14:sectionLst></p:ext></p:extLst>"))
    deck.save(out)
    file_id = store.files.save("owner", "Deck.pptx", out.getvalue(), kind="upload")["id"]

    def left(*gone):
        raw = store.read(run(ppt_edit_slide, store, dict(file_id=file_id, slide=1, delete=list(gone)), True)["file_id"], {"pptx"})
        with zipfile.ZipFile(io.BytesIO(raw)) as file:
            assert sum(name.startswith("ppt/notesSlides/notesSlide") for name in file.namelist()) == 4 - len(gone) == file.read("ppt/presentation.xml").count(b"p14:sldId ")
        return "".join(s.shapes.title.text for s in Presentation(io.BytesIO(raw)).slides)
    assert (left(4), left(-1), left(2, 3)) == ("ABC", "ABC", "AD")
    for wrong in ((5,), (1, 2, 3, 4)):
        with pytest.raises(OfficeError, match="every slide|from 1 to 4"):
            left(*wrong)


@pytest.mark.parametrize("request_, slides", [
    ("Xóa slide 4", [4]), ("Remove the last slide", [-1]), ("Xóa trang chiếu cuối cùng", [-1]), ("Xóa slide cuối", [-1]), ("Delete slides 2-3", [2, 3]), ("Bỏ slide 2 và 4 đi", [2, 4]), ("Delete the title of slide 2", None),
    ("Don't delete slide 3", None), ("Add a slide about our prices", None)])
def test_which_slides_to_delete(request_, slides):
    chat = OfficeChat.from_inputs([{"role": "user", "content": request_}], operations(), [{"name": "Deck.pptx", "id": "a"}], False)
    assert (chat.spec("ppt_edit_slide")[1]["delete"] if slides else not chat or "ppt_edit_slide" not in chat.requested) == (slides or True)
