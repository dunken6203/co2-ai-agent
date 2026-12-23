"""全部使用虛構資料。這個 repo 是公開的，不要放真實品號、單價或廠商。"""
import sqlite3
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import parts
import sample

HEAD = ["品號", "品名", "規格", "廠商", "備註", "單價", "數量"]


@pytest.fixture
def load(tmp_path):
    """load(分頁名=[列…]) 會建立 Excel、匯入，並回傳 (資料庫路徑, 匯入報告)。"""
    def _load(sheets, head=HEAD, **kw):
        wb = Workbook()
        wb.remove(wb.active)
        for name, rows in sheets.items():
            ws = wb.create_sheet(name)
            ws.append(head)
            for r in rows:
                ws.append(r)
        path = tmp_path / "bom.xlsx"
        wb.save(path)
        db = tmp_path / "parts.db"
        return db, parts.import_bom(path, db, **kw)
    return _load


def row(no="D1", name="墊片", spec=None, vendor=None, note=None, price=None, qty=1):
    return [no, name, spec, vendor, note, price, qty]


def test_part_lists_every_machine_that_uses_it(load):
    db, _ = load({"T1": [row()], "T1+": [row()], "T3": [row("D2", "螺絲")]})
    [p] = parts.find_parts(db, "D1")
    assert p["machines"] == ["T1", "T1+"]


def test_category_sheet_is_not_reported_as_machine(load):
    db, _ = load({"T1": [row()], "噴嘴": [row(), row("D9", "噴嘴A")], "它類": [row()]})
    [p] = parts.find_parts(db, "D1")
    assert (p["machines"], p["categories"]) == (["T1"], ["噴嘴", "它類"])
    assert "沒有對應的設備" in parts.format_part(parts.find_parts(db, "D9")[0])


def test_same_number_with_different_names_stays_separate(load):
    db, report = load({"T1": [row(name="噴嘴甲", price=10)], "T3": [row(name="噴嘴乙", price=20)]})
    found = parts.find_parts(db, "D1")
    assert [(p["name"], p["machines"]) for p in found] == [("噴嘴甲", ["T1"]), ("噴嘴乙", ["T3"])]
    assert any("D1" in w and "品名" in w for w in report["warnings"])


def test_names_differing_only_by_whitespace_or_width_are_one_part(load):
    db, _ = load({"T1": [row(name="墊片\nA")], "T3": [row(name="墊片 Ａ")]})
    [p] = parts.find_parts(db, "D1")
    assert p["name"] == "墊片 A" and p["machines"] == ["T1", "T3"]


def test_blank_name_joins_the_only_named_part(load):
    db, _ = load({"T1": [row(name=None)], "T3": [row()]})
    [p] = parts.find_parts(db, "D1")
    assert p["name"] == "墊片" and p["machines"] == ["T1", "T3"]


def test_different_prices_are_listed_with_vendor_and_sheet(load):
    db, report = load({"T1": [row(vendor="甲商", price=100)], "T3": [row(vendor="甲商", price="1,200")],
                       "T5": [row(vendor="甲商", price=100)]})
    [p] = parts.find_parts(db, "D1")
    assert p["prices"] == [
        {"price": 100, "vendor": "甲商", "sheets": ["T1", "T5"]},
        {"price": 1200, "vendor": "甲商", "sheets": ["T3"]},
    ]
    assert any("D1" in w and "單價" in w for w in report["warnings"])


@pytest.mark.parametrize("price", [None, 0, "0", ""])
def test_zero_or_blank_price_is_empty(load, price):
    db, _ = load({"T1": [row(price=price)]})
    [p] = parts.find_parts(db, "D1")
    assert p["prices"] == []
    assert "單價：無資料" in parts.format_part(p)


def test_unreadable_price_is_empty_and_reported(load):
    db, report = load({"T1": [row(price="電洽")]})
    assert parts.find_parts(db, "D1")[0]["prices"] == []
    assert any("T1 第 2 列" in w and "電洽" in w for w in report["warnings"])


def test_zero_in_text_columns_means_blank(load):
    db, _ = load({"T1": [row(spec=0, vendor="0", note=0)]})
    u = parts.find_parts(db, "D1")[0]["usages"][0]
    assert (u["spec"], u["vendor"], u["note"]) == ("", "", "")


def test_quantity_text_is_kept_as_written(load):
    db, report = load({"T1": [row(qty="1組"), row("D2", "螺絲", qty=None), row("D3", "管", qty=2.0)]})
    got = {p["part_no"]: p["usages"][0]["quantity"] for p in parts.find_parts(db, "D")}
    assert got == {"D1": "1組", "D2": "", "D3": "2"}
    assert any("1組" in w for w in report["warnings"])


def test_zero_quantity_is_reported(load):
    db, report = load({"T1": [row(qty=0)]})
    assert parts.find_parts(db, "D1")[0]["usages"][0]["quantity"] == "0"
    assert any("數量是 0" in w for w in report["warnings"])


def test_repeated_rows_in_one_sheet_are_all_kept(load):
    db, _ = load({"T1": [row(qty=2), row(qty=3)]})
    [p] = parts.find_parts(db, "D1")
    assert p["machines"] == ["T1"]
    assert [(u["excel_row"], u["quantity"]) for u in p["usages"]] == [(2, "2"), (3, "3")]


def test_header_row_and_extra_columns_are_located(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "T1"
    ws.append(["某設備用料表"])
    ws.merge_cells("A1:G1")
    ws.append(["品 號", "品名", "規格", "廠商", "備註", "單價", "數量", 98765])
    ws.append(row(price=5) + [5])
    ws.append([None] * 7 + [98765])
    path = tmp_path / "bom.xlsx"
    wb.save(path)
    report = parts.import_bom(path, tmp_path / "p.db")
    assert report["rows"] == 1


def test_overview_is_not_imported_but_missing_parts_are_reported(load):
    db, report = load({"總覽": [row(), row("D7", "只在總覽")], "T1": [row()]})
    assert parts.find_parts(db, "D7") == []
    assert parts.find_parts(db, "D1")[0]["categories"] == []
    assert any("總覽" in w and "D7" in w for w in report["warnings"])


def test_sheet_without_header_stops_import_and_keeps_old_data(load, tmp_path):
    db, _ = load({"T1": [row()]})
    wb = Workbook()
    wb.active.title = "T9"
    wb.active.append(["亂填"])
    bad = tmp_path / "bad.xlsx"
    wb.save(bad)
    with pytest.raises(parts.BomError, match="T9"):
        parts.import_bom(bad, db)
    assert parts.find_parts(db, "D1")


def test_skipped_sheet_is_ignored(load):
    db, _ = load({"T1": [row()], "草稿": [row("D2")]}, skip=["草稿"])
    assert parts.find_parts(db, "D2") == []


def test_workbook_without_any_part_keeps_old_data(load):
    db, _ = load({"T1": [row()]})
    with pytest.raises(parts.BomError):
        load({"T1": []})
    assert parts.find_parts(db, "D1")


def test_reimport_replaces_old_data(load):
    load({"T1": [row()]})
    db, _ = load({"T1": [row("D2", "螺絲")]})
    assert parts.find_parts(db, "D1") == []


def test_formula_without_saved_result_is_reported(load):
    _, report = load({"T1": [row(price="=1+2")]})
    assert any("公式" in w for w in report["warnings"])


def test_numeric_part_number_has_no_decimal(load):
    db, _ = load({"T1": [row(no=120.0)]})
    assert parts.find_parts(db, "120")[0]["part_no"] == "120"


def test_search_by_name_or_spec_ignores_case_and_width(load):
    db, _ = load({"T1": [row(spec="AbC-10 不鏽鋼"), row("D2", "螺絲")]})
    assert [p["part_no"] for p in parts.find_parts(db, "ａｂｃ 不鏽鋼")] == ["D1"]
    assert [p["part_no"] for p in parts.find_parts(db, "螺")] == ["D2"]


def test_exact_number_hides_partial_matches(load):
    db, _ = load({"T1": [row("D10", "長螺絲"), row("D1")]})
    assert [p["part_no"] for p in parts.find_parts(db, "d1")] == ["D1"]


def test_wildcards_and_blank_query_do_not_match_everything(load):
    db, _ = load({"T1": [row()]})
    assert parts.find_parts(db, "%") == []
    assert parts.find_parts(db, "  ") == []


def test_machine_listing_is_exact(load):
    db, _ = load({"T1": [row()], "T1+": [row("D2", "螺絲")], "Tm 15": [row("D3", "管")]})
    assert [r["part_no"] for r in parts.sheet_parts(db, "t1")["rows"]] == ["D1"]
    assert [r["part_no"] for r in parts.sheet_parts(db, "TM15")["rows"]] == ["D3"]
    assert parts.sheet_parts(db, "T") is None


def test_queries_cannot_write(load):
    db, _ = load({"T1": [row()]})
    with parts.open_readonly(db) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM parts")


def test_missing_database_has_clear_message(tmp_path):
    with pytest.raises(parts.BomError, match="還沒有匯入"):
        parts.find_parts(tmp_path / "none.db", "D1")


def test_command_line_with_sample_data(tmp_path, capsys):
    db = str(tmp_path / "p.db")
    xlsx = tmp_path / "範例.xlsx"
    sample.build(xlsx)
    assert parts.main(["--db", db, "import", str(xlsx)]) == 0
    assert (tmp_path / "匯入報告.txt").is_file()
    capsys.readouterr()
    assert parts.main(["--db", db, "find", "DEMO-003"]) == 0
    out = capsys.readouterr().out
    assert "範例.xlsx" in out and "同一品號有 2 種品名" in out
    assert parts.main(["--db", db, "machine", "T1"]) == 0
    assert "DEMO-001" in capsys.readouterr().out
    assert parts.main(["--db", db, "find", "不存在"]) == 1


def test_interactive_prompt_accepts_machine_or_part(tmp_path, capsys, monkeypatch):
    db = str(tmp_path / "p.db")
    sample.build(tmp_path / "s.xlsx")
    parts.main(["--db", db, "import", str(tmp_path / "s.xlsx")])
    capsys.readouterr()
    answers = iter(["T1+", "DEMO-001", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert parts.main(["--db", db]) == 0
    out = capsys.readouterr().out
    assert "T1+ 的零件" in out and "用於設備" in out


def test_sheets_with_the_same_trimmed_name_are_rejected(load):
    with pytest.raises(parts.BomError, match="T1"):
        load({"T1": [row()], "T1 ": [row()]})


def test_report_from_previous_import_is_replaced(tmp_path, load):
    db, _ = load({"T1": [row()]})
    report = tmp_path / "匯入報告.txt"
    report.write_text("舊的提醒", encoding="utf-8")
    assert parts.main(["--db", str(db), "import", str(tmp_path / "bom.xlsx")]) == 0
    assert "舊的提醒" not in report.read_text(encoding="utf-8-sig")
