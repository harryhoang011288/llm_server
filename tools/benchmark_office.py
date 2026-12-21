"""Check exports without inference. Optional --port probes model selection separately on a test instance."""

import argparse
import csv
import datetime
import io
import json
import random
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import openpyxl

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmserver.tool_files import FileStore
from llmserver.tool_registry import ToolRegistry
from office_tools.spreadsheets import compare, transform

COUNTS = dict(
    filter_sort=40,
    cleaning=40,
    comparison=50,
    reconciliation=30,
    formats=30,
    vietnamese=30,
    integrity=30,
    large=20,
    invalid=20,
    permissions=20,
)


class Export:
    def __init__(self, *texts):
        self.files = [
            SimpleNamespace(name=name, read=lambda s=s: s.encode()) for name, s in zip(("old.csv", "new.csv"), texts)
        ]
        self.data = None

    def save_file(self, name, data, mime, **kwargs):
        self.data = data
        return {"name": name}

    def rows(self, title="Results"):
        book = openpyxl.load_workbook(io.BytesIO(self.data), read_only=True)
        try:
            return list(book[title].values)[1:]
        finally:
            book.close()


def evaluate(group, i, rng, store, registry):
    values = rng.sample(range(1, 1000), 75)
    source = "ID,Value\n" + "".join(f"{j:04},{x}\n" for j, x in enumerate(values))
    if group == "filter_sort":
        cutoff = rng.randrange(50, 960)
        ctx = Export(source)
        transform(dict(where=f"Value > {cutoff}", sort_by="Value", descending=bool(i % 2), numeric_sort=True), ctx)
        expected = sorted(
            ((f"{j:04}", str(x)) for j, x in enumerate(values) if x > cutoff),
            key=lambda row: int(row[1]),
            reverse=bool(i % 2),
        )
        return ctx.rows() == expected
    if group == "cleaning":
        ctx = Export(source + f"{i:04},9999\n,\n")
        transform(dict(unique_by=["ID"], drop_empty=True, columns=["Value", "ID"]), ctx)
        return ctx.rows() == [(str(x), f"{j:04}") for j, x in enumerate(values)]
    if group == "comparison":
        other = f"Value,ID\n0,{i:04}\n7,Extra\n"
        ctx = Export(source, other)
        compare(dict(before="old.csv", after="new.csv", keys=["ID"]), ctx)
        return (
            ctx.rows("Added") == [("Extra", "7")]
            and ctx.rows("Changes") == [(f"{i:04}", "Value", str(values[i]), "0")]
            and ctx.rows("Removed") == [(f"{j:04}", str(x)) for j, x in enumerate(values) if j != i]
        )
    if group == "reconciliation":
        invoice = f"VN-{i:04}"
        ctx = Export(
            f"ID,VND\n{invoice},{values[0]}\n{invoice},{values[1]}\nx,100\n",
            f"ID,VND\n{invoice},{values[0]}\nx,{100 + i + 1}\n",
        )
        compare(dict(before="old.csv", after="new.csv", keys=["ID"]), ctx)
        return ctx.rows("Duplicates") == [
            (side, invoice, str(values[j])) for side, j in [("Before", 0), ("Before", 1), ("After", 0)]
        ] and ctx.rows("Changes") == [("x", "VND", "100", str(101 + i))]
    if group == "formats":
        d = datetime.datetime(2024, 2, 1) + datetime.timedelta(days=i)
        ctx = Export(f"Date;EUR\n{d:%d/%m/%Y};1.{values[0]:03},25\n")
        transform(dict(dates=["Date"], date_format="%d/%m/%Y", numbers=["EUR"], decimal_comma=True), ctx)
        return ctx.rows() == [(d, 1000 + values[0] + 0.25)]
    if group == "vietnamese":
        city = ["Hà Nội", "Cần Thơ", "Đà Nẵng", "Huế", "Hải Phòng"][i % 5]
        ctx = Export(f"Mã,Tỉnh\n{i:06},{city}\n000099,Hạ Long\n")
        transform(dict(where="Tỉnh = " + city, columns=["Tỉnh", "Mã"]), ctx)
        return ctx.rows() == [(city, f"{i:06}")]
    if group == "integrity":
        ctx = Export(f'Name,ID\n"=SUM(A{i + 1})",00{i}\n"line\nbreak",000\n')
        transform({}, ctx)
        return ctx.rows() == [(f"=SUM(A{i + 1})", f"00{i}"), ("line\nbreak", "000")]
    if group == "large":
        n = 100_000 if i == 19 else 5000 + i * 500
        ctx = Export("ID,Amount\n" + "".join(f"{j},{n - j}\n" for j in range(n)))
        transform(dict(format="csv"), ctx)
        rows = csv.reader(io.StringIO(ctx.data.decode("utf-8-sig")))
        return (
            next(rows) == ["ID", "Amount"]
            and all(next(rows) == [str(j), str(n - j)] for j in range(n))
            and next(rows, None) is None
        )
    if group == "invalid":
        ctx = Export([f"ID,ID\n{i},2", f"X,Y\n={i}+1,a", f"X,Y\na,{i},b", f",Y\n{i},b"][i % 4])
        try:
            transform(dict(format="csv"), ctx)
        except ValueError:
            return ctx.data is None
        return False
    if group == "permissions":
        owner = f"user{i}"
        allowed = ["compare_tables" if i % 2 else "transform_table"]
        member = {"role": "member", "limits": {"tools": allowed}}
        meta = store.save(owner, "book.csv", source.encode(), kind="upload" if i % 2 else "made")
        return (
            store.get(owner, meta["id"]) is not None
            and not store.get(f"user{i + 1}", meta["id"])
            and [t.name for t in registry.for_user(member)] == allowed
        )
    raise ValueError(group)


def probes(client, registry):
    specs = [registry.tools[k].spec() for k in ("transform_table", "compare_tables", "analyze_table", "make_file")]
    for i in range(40):
        vi, diff = i % 2, (i // 2) % 2
        expected = "compare_tables" if diff else "transform_table"
        if diff:
            q = (
                f"Đối chiếu A{i}.csv và B{i}.csv theo mã ID, xuất Excel."
                if vi
                else f"Reconcile A{i}.csv against B{i}.csv using ID and export the differences to Excel."
            )
        else:
            q = (
                f"Lọc A{i}.csv theo Amount > {i + 1} và xuất Excel."
                if vi
                else f"Export all rows with Amount > {i + 1} from A{i}.csv to Excel."
            )
        response = client.post(
            "/v1/chat/completions",
            json=dict(
                messages=[dict(role="user", content=q)],
                tools=specs,
                temperature=0,
                max_tokens=160,
                chat_template_kwargs={"enable_thinking": False},
            ),
        ).raise_for_status()
        calls = response.json()["choices"][0]["message"].get("tool_calls") or []
        names = [call["function"]["name"] for call in calls]
        yield dict(question=q, expected=expected, called=names, selected=names == [expected])


def run(seed, port=None):
    start = time.monotonic()
    counts = Counter()
    errors = []
    registry = ToolRegistry(None, None)
    for tool in ("transform_table", "compare_tables"):
        registry.set_enabled(tool, True)
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as folder:
        store = FileStore(folder)
        for group, count in COUNTS.items():
            for i in range(count):
                try:
                    if evaluate(group, i, rng, store, registry):
                        counts[group] += 1
                    else:
                        errors.append([group, i, "mismatch"])
                except Exception as exc:
                    errors.append([group, i, str(exc)])
    report = dict(
        seed=seed,
        expected=COUNTS,
        passed=dict(counts),
        errors=errors,
        seconds=round(time.monotonic() - start, 3),
        model=None,
        probes=[],
    )
    if port:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=180, trust_env=False) as client:
            report["model"] = client.get("/health").raise_for_status().json()["model"]
            if report["model"] == "echo":
                raise ValueError("Use a real instruction model")
            report["probes"] = list(probes(client, registry))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=816)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    result = run(args.seed, args.port)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Deterministic:", sum(result["passed"].values()), "/", sum(COUNTS.values()))
    if args.port:
        print("Model selection:", sum(p["selected"] for p in result["probes"]), "/", len(result["probes"]))
    else:
        print("Model selection not run (requires --port)")
    raise SystemExit(bool(result["errors"]))
