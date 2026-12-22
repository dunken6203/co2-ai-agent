import io
import sqlite3

import httpx
import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from fastapi.testclient import TestClient

from kb import auth, llm, transfer
from kb.answer import NOT_FOUND, check_answer
from kb.config import Settings
from kb.db import connect
from kb.evaluate import grade
from kb.ingest import IngestError, extract, split_text
from kb.search import tokenize
from kb.web import create_app

PASSWORD = "correct-horse-battery"
HEADERS = {"X-Requested-With": "kb"}
MANUAL = "# 冰機手冊\n\n## 警報\n\nE02 代表溫度感測器斷線，請檢查接頭 CN3。\n\n## 保養\n\n每 3 個月清潔冷凝器。"


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", gemini_api_key="test-key", allowed_hosts=["testserver"],
                    local_llm_url="http://127.0.0.1:11434/v1", local_llm_model="test")


@pytest.fixture
def app(settings):
    app = create_app(settings)
    with connect(settings) as conn:
        auth.create_user(conn, "admin", PASSWORD, is_admin=True)
        auth.create_user(conn, "viewer", PASSWORD)
        auth.grant(conn, "viewer", "設備手冊", can_edit=False)
    return app


def client_for(app, username):
    client = TestClient(app, headers=HEADERS)
    assert client.post("/api/login", json={"username": username, "password": PASSWORD}).status_code == 200
    return client


@pytest.fixture
def admin(app):
    return client_for(app, "admin")


@pytest.fixture
def viewer(app):
    return client_for(app, "viewer")


@pytest.fixture
def model(monkeypatch):
    """假模型：記錄收到的內容，回傳指定答案。"""
    class Fake:
        reply = "檢查接頭 CN3。[1]"
        prompts: list = []

        def __call__(self, settings, engine, system, prompt):
            self.prompts.append((engine, prompt))
            return self.reply if prompt.startswith("資料：") else "sensor"

    fake = Fake()
    fake.prompts = []
    monkeypatch.setattr(llm, "complete", fake)
    return fake


def library_id(client, name="設備手冊"):
    return next(l["id"] for l in client.get("/api/me").json()["libraries"] if l["name"] == name)


def upload(client, text=MANUAL, name="manual.md", lib=None, **fields):
    data = {"library_id": lib or library_id(client), "title": "冰機手冊", "doc_type": "設備手冊",
            "updated_on": "2026-01-01", "confidentiality": "一般", "not_company": "true", **fields}
    content = text if isinstance(text, bytes) else text.encode()
    return client.post("/api/documents", data=data, files={"file": (name, content)})


def approve(client, doc_id, approved=True):
    return client.put(f"/api/documents/{doc_id}/cloud-approval", json={"approved": approved})


def ask(client, question="E02 警報要檢查什麼", engine="cloud", **extra):
    return client.post("/api/ask", json={"question": question, "engine": engine, **extra})


# ---- 登入 ----

def test_login_required_and_logout(app, admin):
    anonymous = TestClient(app, headers=HEADERS)
    for method, path in (("GET", "me"), ("GET", "documents"), ("POST", "ask"), ("GET", "documents/x/file")):
        assert anonymous.request(method, f"/api/{path}", json={"question": "x", "engine": "search"}).status_code == 401
    token = admin.cookies["kb_session"]
    admin.post("/api/logout")
    assert TestClient(app, cookies={"kb_session": token}).get("/api/me").status_code == 401


def test_login_locks_after_repeated_failures(app):
    client = TestClient(app, headers=HEADERS)
    for _ in range(5):
        assert client.post("/api/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"username": "admin", "password": PASSWORD}).status_code == 429


def test_cross_site_and_unknown_host_rejected(app):
    body = {"username": "admin", "password": PASSWORD}
    assert TestClient(app).post("/api/login", json=body).status_code == 403
    assert TestClient(app, base_url="http://evil.example").get("/").status_code == 400


def test_set_password_ends_sessions(settings, admin):
    with connect(settings) as conn:
        auth.set_password(conn, "admin", "another-long-password")
    assert admin.get("/api/me").status_code == 401


# ---- 權限 ----

def test_viewer_cannot_see_or_query_other_libraries(admin, viewer, model):
    lib = library_id(admin, "維修紀錄")
    doc = upload(admin, lib=lib).json()["id"]
    approve(admin, doc)
    assert viewer.get("/api/documents").json() == []
    assert viewer.get(f"/api/documents/{doc}/file").status_code == 404
    assert viewer.delete(f"/api/documents/{doc}").status_code == 404
    assert ask(viewer, library_id=lib).status_code == 404
    for engine in ("search", "cloud", "local"):
        result = ask(viewer, engine=engine).json()
        assert result["status"] == "not_found" and result["sources"] == []
    assert all("CN3" not in prompt for _, prompt in model.prompts)


def test_viewer_can_read_but_not_edit(admin, viewer):
    doc = upload(admin).json()["id"]
    assert viewer.get(f"/api/documents/{doc}/file").text == MANUAL
    assert viewer.delete(f"/api/documents/{doc}").status_code == 403
    assert approve(viewer, doc).status_code == 403
    assert upload(viewer, "另一份", lib=library_id(viewer)).status_code == 403


# ---- 上雲限制 ----

def test_cloud_only_receives_approved_documents(admin, model):
    doc = upload(admin).json()["id"]
    result = ask(admin).json()
    assert result["status"] == "not_found" and "核准上雲" in result["notice"]
    assert all("CN3" not in prompt for _, prompt in model.prompts)
    approve(admin, doc)
    assert ask(admin).json()["status"] == "ok"
    approve(admin, doc, False)
    assert ask(admin).json()["status"] == "not_found"


def test_confidential_never_reaches_cloud(settings, admin, model):
    doc = upload(admin, confidentiality="機密").json()["id"]
    assert approve(admin, doc).status_code == 400
    with pytest.raises(sqlite3.IntegrityError), connect(settings) as conn:
        conn.execute("UPDATE documents SET cloud_approved_by = 'admin' WHERE id = ?", (doc,))
    assert ask(admin).json()["status"] == "not_found"
    assert ask(admin, engine="local").json()["status"] == "ok"
    assert all("CN3" not in prompt for engine, prompt in model.prompts if engine == "cloud")


@pytest.mark.parametrize("url", ["http://8.8.8.8/v1", "http://[2001:4860:4860::8888]/v1", "not-a-url"])
def test_local_model_must_be_private(url):
    with pytest.raises(llm.LLMError):
        llm.require_private_url(url)


def test_local_model_private_addresses_allowed():
    for url in ("http://127.0.0.1:11434/v1", "http://192.168.1.20:11434/v1"):
        llm.require_private_url(url)


# ---- 出處與數字檢查 ----

@pytest.mark.parametrize("reply, status", [
    ("檢查接頭 CN3。", "uncited"),
    ("檢查接頭 CN3。[9]", "uncited"),
    ("檢查接頭 CN3。[1][9]", "uncited"),
    (NOT_FOUND + "。", "not_found"),
])
def test_answers_without_valid_sources_are_not_shown(admin, model, reply, status):
    approve(admin, upload(admin).json()["id"])
    model.reply = reply
    result = ask(admin).json()
    assert result["status"] == status
    assert "CN3" not in result["answer"]
    assert result["sources"]


def test_unsupported_numbers_are_flagged():
    hit = {"text": "每 3 個月清潔，壓力 1,200 kPa", "title": "手冊", "updated_on": "2026-01-01",
           "equipment_id": "", "customer_id": "", "page": 1, "section": ""}
    assert check_answer("1. 每 3 個月清潔。[1]\n2. 壓力 1200 kPa。[1]", [hit]) == ("ok", [1], [])
    assert check_answer("每 6 個月清潔。[1]", [hit]) == ("ok", [1], ["6"])


def test_model_failure_still_shows_passages(admin, model, monkeypatch):
    approve(admin, upload(admin).json()["id"])

    def fail(*_):
        raise llm.LLMError("連不上 AI 服務")

    monkeypatch.setattr(llm, "complete", fail)
    result = ask(admin).json()
    assert result["status"] == "error" and result["sources"] and "連不上" in result["notice"]


def test_every_question_is_logged(settings, viewer, model):
    ask(viewer, engine="search")
    with connect(settings) as conn:
        row = conn.execute("SELECT * FROM query_log").fetchone()
    assert (row["username"], row["engine"], row["status"]) == ("viewer", "search", "not_found")


# ---- 模型介面 ----

def test_gemini_request_and_errors(settings, monkeypatch):
    seen = {}

    def post(url, headers, json, timeout):
        seen.update(url=url, headers=headers, json=json)
        return httpx.Response(seen["status"], request=httpx.Request("POST", url), json=seen["reply"])

    monkeypatch.setattr(httpx, "post", post)
    seen.update(status=200, reply={"candidates": [{"content": {"parts": [
        {"text": "想", "thought": True}, {"text": "答案"}]}}]})
    assert llm.complete(settings, "cloud", "s", "p") == "答案"
    assert "test-key" not in seen["url"] and seen["headers"]["x-goog-api-key"] == "test-key"
    seen.update(reply={"candidates": []})
    with pytest.raises(llm.LLMError, match="沒有回傳內容"):
        llm.complete(settings, "cloud", "s", "p")
    seen.update(status=429, reply={})
    with pytest.raises(llm.LLMError, match="429"):
        llm.complete(settings, "cloud", "s", "p")


# ---- 文件 ----

def test_personal_edition_requires_confirmation(admin):
    assert upload(admin, not_company="false").status_code == 400


def test_company_edition_does_not_ask(tmp_path):
    settings = Settings(data_dir=tmp_path, edition="company", allowed_hosts=["testserver"])
    app = create_app(settings)
    with connect(settings) as conn:
        auth.create_user(conn, "admin", PASSWORD, is_admin=True)
    assert upload(client_for(app, "admin"), not_company="false").status_code == 200


def test_upload_validation(admin):
    assert upload(admin, name="x.html").status_code == 400
    assert upload(admin, text="   ").status_code == 400
    assert upload(admin, text=b"broken", name="x.pdf").status_code == 400
    assert upload(admin, updated_on="2026/1/1").status_code == 400
    assert upload(admin).status_code == 200
    assert "同一份" in upload(admin).json()["detail"]


def test_delete_removes_index_and_file(settings, admin):
    doc = upload(admin).json()["id"]
    assert ask(admin, engine="search").json()["sources"]
    admin.delete(f"/api/documents/{doc}")
    assert not ask(admin, engine="search").json()["sources"]
    assert not (settings.files_dir / doc).exists()
    with connect(settings) as conn:
        assert conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 0


def test_customer_and_equipment_filters(admin):
    upload(admin, MANUAL + "\n甲", title="甲", customer_id="c001", equipment_id="EQ-1")
    upload(admin, MANUAL + "\n乙", title="乙", customer_id="C002", equipment_id="EQ-2")
    titles = lambda **f: {s["title"] for s in ask(admin, engine="search", **f).json()["sources"]}
    assert titles() == {"甲", "乙"}
    assert titles(customer_id="C001") == {"甲"}
    assert titles(equipment_id="eq-2") == {"乙"}


def test_extract_docx_big5_and_sections():
    doc = Document()
    doc.add_heading("保養", 1)
    doc.add_paragraph("每月檢查")
    doc.add_table(1, 2).rows[0].cells[1].text = "油位"
    buffer = io.BytesIO()
    doc.save(buffer)
    (page, section, text), = extract("a.docx", buffer.getvalue())
    assert page is None and section == "保養" and "每月檢查" in text and "油位" in text
    assert extract("a.txt", "冷凝器".encode("cp950"))[0][2] == "冷凝器"
    with pytest.raises(IngestError):
        extract("a.docx", b"not a zip")


def test_docx_nested_tables_equations_and_text_boxes():
    doc = Document()
    outer = doc.add_table(1, 1).cell(0, 0)
    inner = outer.add_table(2, 3)
    for cell, text in zip(inner.rows[0].cells, ("型號", "A1", "B2")):
        cell.text = text
    inner.cell(1, 1).merge(inner.cell(1, 2))
    inner.cell(1, 0).text = "尺寸"
    math = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    inner.cell(1, 1).paragraphs[0]._p.append(parse_xml(
        f'<m:oMath xmlns:m="{math}"><m:f><m:num><m:r><m:t>3</m:t></m:r></m:num>'
        "<m:den><m:r><m:t>4</m:t></m:r></m:den></m:f><m:r><m:t>×6m</m:t></m:r></m:oMath>"))
    doc.add_paragraph()._p.append(parse_xml(
        f'<w:r {nsdecls("w")}><w:pict><w:txbxContent><w:p><w:r><w:t>方塊文字</w:t></w:r></w:p>'
        "</w:txbxContent></w:pict></w:r>"))
    buffer = io.BytesIO()
    doc.save(buffer)
    (_, _, text), = extract("a.docx", buffer.getvalue())
    assert "型號 | A1 | B2" in text
    assert "尺寸 | 3/4×6m | 3/4×6m" in text
    assert text.count("方塊文字") == 1


def test_split_text_keeps_everything():
    text = "".join(f"第{i}句說明。" for i in range(500))
    chunks = split_text(text)
    assert all(len(c) <= 600 for c in chunks)
    assert all(any(f"第{i}句說明。" in c for c in chunks) for i in range(500))


def test_tokenize_model_numbers():
    assert {"r744", "r", "744", "冷凝", "凝器"} <= set(tokenize("R-744 冷凝器"))


# ---- 銜接公司 ----

def test_export_import_resets_cloud_approval(tmp_path, settings, admin):
    approve(admin, upload(admin, equipment_id="EQ-1").json()["id"])
    pack = tmp_path / "a.kbpack.zip"
    with connect(settings) as conn:
        assert transfer.export_library(conn, settings, "設備手冊", pack) == 1
    target = Settings(data_dir=tmp_path / "company", edition="company", allowed_hosts=["testserver"])
    app = create_app(target)
    with connect(target) as conn:
        auth.create_user(conn, "admin", PASSWORD, is_admin=True)
        assert transfer.import_library(conn, target, pack, "admin") == (1, [])
        assert transfer.import_library(conn, target, pack, "admin")[0] == 0
    client = client_for(app, "admin")
    doc, = client.get("/api/documents").json()
    assert doc["equipment_id"] == "EQ-1" and doc["cloud_approved_by"] is None
    assert ask(client, engine="search").json()["sources"]


def test_grade():
    row = {"expected_title": "手冊", "expected_keywords": "3 個月|冷凝器"}
    result = {"status": "ok", "answer": "每3個月清潔冷凝器[1]", "sources": [{"title": "手冊"}]}
    assert grade(row, result) == (True, True)
    assert grade(row, {**result, "sources": [{"title": "其他"}]}) == (False, False)
    assert grade({"expected_title": "無", "expected_keywords": ""}, {**result, "status": "not_found"}) == (True, True)
