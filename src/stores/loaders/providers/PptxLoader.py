from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, markdown_table


class PptxLoader(LoaderInterface):
    """PowerPoint: one section per slide (title, text boxes, tables, grouped
    shapes and speaker notes)."""

    LOADER = LoaderEnums.PPTX
    EXTENSIONS = ("pptx", "pptm", "ppsx", "potx")
    CONTENT_TYPE = ContentTypeEnums.SLIDES
    PAGE_UNIT = PageUnitEnums.SLIDE
    REQUIRES = ("pptx",)
    DESCRIPTION = "PowerPoint, one section per slide with its notes"

    def load(self, file_path: str, file_name: str):
        from pptx import Presentation
        from pptx.exc import PackageNotFoundError

        try:
            presentation = Presentation(file_path)
        except (PackageNotFoundError, ValueError, KeyError) as error:
            raise LoaderError(f"The presentation could not be read: {error}")

        sections = []
        for number, slide in enumerate(presentation.slides, start=1):
            title_shape = slide.shapes.title
            title = title_shape.text_frame.text.strip() if title_shape is not None and \
                title_shape.has_text_frame else None

            blocks = [f"# {title}"] if title else []
            for shape in slide.shapes:
                if title_shape is not None and shape.shape_id == title_shape.shape_id:
                    continue
                blocks.extend(self._shape_text(shape))

            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame
                if notes is not None and notes.text.strip():
                    blocks.append("Notes: " + notes.text.strip())

            text = clean_text("\n\n".join(b for b in blocks if b.strip()))
            if text:
                sections.append(Section(text=text, page=number, title=title))

        props = presentation.core_properties
        return self._document(sections, title=props.title, author=props.author,
                              slide_count=len(presentation.slides))

    def _shape_text(self, shape):
        if getattr(shape, "shapes", None) is not None:
            for child in shape.shapes:  # group shape
                yield from self._shape_text(child)
            return
        if getattr(shape, "has_table", False) and shape.has_table:
            yield markdown_table([[cell.text for cell in row.cells] for row in shape.table.rows])
            return
        if getattr(shape, "has_chart", False) and shape.has_chart:
            chart = shape.chart
            if chart.has_title and chart.chart_title.has_text_frame:
                yield "Chart: " + chart.chart_title.text_frame.text
            return
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            lines = []
            for paragraph in shape.text_frame.paragraphs:
                text = "".join(run.text for run in paragraph.runs).strip()
                if text:
                    lines.append(("  " * paragraph.level + "- " + text) if paragraph.level
                                 else text)
            if lines:
                yield "\n".join(lines)
