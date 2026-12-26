"""Rows of a worksheet move, and everything that names them follows: formulas on all sheets, merged cells, filters,
conditional formats, validations, print areas, names, heights and page breaks."""
from ._excel_results import LAST, REF, _number, sheet_name
from ._mcp_tables import require


class Moves:
    """The rows `first` to `last` become `order`, a list of their old numbers, where None is a new row. Rows left out are
    gone. The rows further down move by `below`. `columns`: only these move, for a table with other cells next to it."""

    def __init__(self, ws, first, last, order, below=None, columns=None):
        self.ws, self.first, self.last, self.columns = ws, first, last, columns
        self.place = {old: new for new, old in enumerate(order, first) if old}
        self.end = first + len(order) - 1
        self.below = self.end - last if below is None else below
        self.steady = list(self.place) == sorted(self.place)    # no row passes another one

    def cell(self, r, c):
        """The new row of a cell, None if it is gone."""
        if r < self.first or self.columns and c not in self.columns:
            return r
        return r + self.below if r > self.last else self.place.get(r)

    def _rows(self, a, b, own, pinned, area):
        """The rows a to b of a reference after the move, or None. `own`: the row of its formula, if that one moves.
        `pinned`: $ in front of the last row."""
        if b < self.first or b == LAST:
            return a, b
        if a > self.last:
            return a + self.below, b + self.below
        if area and a <= self.first and b >= self.last and (pinned or b != own):    # all of the data stays all of it
            return a, max(b + self.below, self.end) if b > self.last else self.end
        if a == b == own and not pinned:
            return (self.place[own],) * 2
        kept = [self.place[r] for r in range(max(a, self.first), min(b, self.last) + 1) if r in self.place]
        if self.steady and kept:
            return a if a < self.first else kept[0], b + self.below if b > self.last else kept[-1]

    def text(self, text, title, own=None, problem="A name uses"):
        """A formula, a name or a print area after the move. `title`: the sheet of references without one."""
        def moved(m):
            if not m["row"] or sheet_name(m["sheet"], title or "").casefold() != self.ws.title.casefold():
                require(not m["row"] or ":" not in (m["sheet"] or "") + text[max(m.start() - 1, 0):m.start()],
                        f"{problem} several sheets at once. The rows can't be moved safely.")
                return m[0]
            left, right = _number(m["col"]), _number(m["col2"] or m["col"])
            if self.columns and not self.columns & set(range(left, right + 1)):
                return m[0]
            a, b = sorted((int(m["row"]), int(m["row2"] or m["row"])))
            new = self._rows(a, b, own, m["fix2"] if m["row2"] else m["fix"], m["row2"])
            require(new, f"{problem} only some rows of the table. They can't be moved safely.")
            return self._reference(m, new)
        return REF.sub(moved, text)

    @staticmethod
    def _reference(m, rows):
        return (f"{m['sheet'] or ''}{m['col']}{m['fix']}{rows[0]}"
                + (f":{m['col2']}{m['fix2']}{rows[1]}" if m["row2"] else ""))

    def _areas(self, areas):
        """The cells of a filter or a rule after the move. In a new order of the rows they stay where they are."""
        if not self.steady:
            return str(areas)
        found = []
        for m in map(REF.fullmatch, str(areas).split()):
            if new := self._rows(int(m["row"]), int(m["row2"] or m["row"]), None, "", m["row2"]):
                found.append(self._reference(m, new))
        return " ".join(found)

    def _rule(self, text, by):
        """The formula of a conditional format or a validation. It is written for the first cell of the rule."""
        def moved(m):
            if not m["row"]:
                return m[0]
            a, b = int(m["row"]), int(m["row2"] or m["row"])
            if not m["fix"] or m["row2"] and not m["fix2"]:
                return self._reference(m, (a if m["fix"] else a + by, b if m["fix2"] else b + by))
            here = sheet_name(m["sheet"], self.ws.title).casefold() == self.ws.title.casefold()
            return self._reference(m, here and self._rows(a, b, None, "$", m["row2"]) or (a, b))
        return REF.sub(moved, text) if isinstance(text, str) else text

    def _rules(self, ws):
        from openpyxl.formatting.formatting import ConditionalFormattingList
        from openpyxl.worksheet.cell_range import MultiCellRange

        def top(areas):
            return min(int(REF.fullmatch(area)["row"]) for area in str(areas).split())
        old, ws.conditional_formatting = ws.conditional_formatting, ConditionalFormattingList()
        for group in old:
            if new := self._areas(group.sqref):
                for rule in group.rules:
                    rule.formula = [self._rule(f, top(new) - top(group.sqref)) for f in rule.formula]
                    ws.conditional_formatting.add(new, rule)
        kept = []
        for rule in ws.data_validations.dataValidation:
            if new := self._areas(rule.sqref):
                by = top(new) - top(rule.sqref)
                rule.sqref, rule.formula1, rule.formula2 = (
                    MultiCellRange(new), self._rule(rule.formula1, by), self._rule(rule.formula2, by))
                kept.append(rule)
        ws.data_validations.dataValidation = kept

    def apply(self, results):
        """Move the rows. A formula that would then use other cells than now is refused before anything changes."""
        ws, book = self.ws, self.ws.parent
        for area in ws.merged_cells.ranges:
            require(area.max_row < self.first or area.min_row > self.last or
                    self.columns and not self.columns & set(range(area.min_col, area.max_col + 1)),
                    "This needs a table without merged cells between its rows.")
        texts = {}
        for sheet in book.worksheets:
            for (r, c), cell in sheet._cells.items():
                if cell.data_type == "f" and isinstance(cell.value, str) and (sheet is not ws or self.cell(r, c)):
                    inside = sheet is ws and self.first <= r <= self.last and not (self.columns and c not in self.columns)
                    texts[cell] = self.text(cell.value, sheet.title, r if inside else None,
                                            f"The formula in {sheet.title}!{cell.coordinate} uses")
        names = [name for names in (book.defined_names, *(sheet.defined_names for sheet in book.worksheets))
                 for name in names.values() if name.attr_text]
        named = [self.text(name.attr_text, "") for name in names]

        gone = [(r, c) for (r, c), cell in ws._cells.items() if not self.cell(r, c) and cell.value is not None]
        results.forget(ws, gone)
        if not self.steady:
            results.shuffle(ws, self.first, self.last)
        for cell, text in texts.items():
            cell.value = text
        for name, text in zip(names, named):
            name.attr_text = text
        results.move(ws, self.cell)
        cells = {}
        for (r, c), cell in ws._cells.items():
            if new := self.cell(r, c):
                cell.row = new
                if getattr(cell, "hyperlink", None):
                    cell.hyperlink.ref = cell.coordinate
                cells[new, c] = cell
        ws._cells = cells
        for area in [area for area in ws.merged_cells.ranges if area.min_row > self.last and self.below]:
            ws.merged_cells.remove(area)
            area.shift(row_shift=self.below)
            ws.merged_cells.add(area)
        self._rules(ws)
        if ws.auto_filter.ref:
            ws.auto_filter.ref = self._areas(ws.auto_filter.ref)
            ws.auto_filter.sortState = None
        if self.steady and ws.print_area:
            ws.print_area = self.text(ws.print_area, ws.title)
        if not self.columns:
            heights = {}
            for r, row in ws.row_dimensions.items():
                if new := self.cell(r, 1):
                    row.index = new
                    heights[new] = row
            ws.row_dimensions.clear()
            ws.row_dimensions.update(heights)
        for line in ws.row_breaks.brk:
            if line.id > self.last:
                line.id += self.below
