"""網站與 API。"""

import time
from pathlib import Path, PurePath
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import auth
from .answer import ask
from .config import Settings
from .db import connect, init_db
from .ingest import DOC_TYPES, IngestError, Meta, add_document

STATIC = Path(__file__).parent / "static"
COOKIE = "kb_session"
MEDIA = {".pdf": "application/pdf", ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX_FAILURES, LOCK_SECONDS = 5, 300


class LoginBody(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    engine: str
    library_id: int | None = None
    customer_id: str = Field("", max_length=50)
    equipment_id: str = Field("", max_length=50)


class ApprovalBody(BaseModel):
    approved: bool


def create_app(settings: Settings) -> FastAPI:
    init_db(settings)
    app = FastAPI(title="AI 知識庫", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    failures: dict[str, list[float]] = {}

    @app.middleware("http")
    async def protect(request: Request, call_next):
        # 其他網站的表單無法加上自訂標頭，用來擋跨站請求
        if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "kb":
            return JSONResponse({"detail": "請求來源不正確"}, 403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def current_user(request: Request):
        with connect(settings) as conn:
            user = auth.user_for_token(conn, request.cookies.get(COOKIE))
        if not user:
            raise HTTPException(401, "請先登入")
        return user

    User = Annotated[object, Depends(current_user)]

    def readable_document(conn, user, doc_id: str, edit: bool = False):
        """沒有權限和不存在都回 404，避免洩漏文件是否存在。"""
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        library = auth.libraries_for(conn, user).get(doc["library_id"]) if doc else None
        if not library:
            raise HTTPException(404, "找不到文件")
        if edit and not library["can_edit"]:
            raise HTTPException(403, "你沒有這個知識庫的編輯權限")
        return doc

    @app.post("/api/login")
    def login(body: LoginBody, response: Response):
        key, now = body.username.strip().lower(), time.monotonic()
        recent = [t for t in failures.get(key, []) if now - t < LOCK_SECONDS]
        if len(recent) >= MAX_FAILURES:
            raise HTTPException(429, "嘗試太多次，請 5 分鐘後再試")
        with connect(settings) as conn:
            token = auth.login(conn, body.username.strip(), body.password)
        if not token:
            if len(failures) > 10000:
                failures.clear()
            failures[key] = recent + [now]
            raise HTTPException(401, "帳號或密碼不正確")
        failures.pop(key, None)
        response.set_cookie(COOKIE, token, max_age=auth.SESSION_SECONDS, httponly=True,
                            samesite="strict", secure=settings.cookie_secure)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with connect(settings) as conn:
            auth.logout(conn, request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(user: User):
        with connect(settings) as conn:
            libraries = list(auth.libraries_for(conn, user).values())
        return {"username": user["username"], "is_admin": bool(user["is_admin"]), "libraries": libraries,
                "edition": settings.edition, "engines": settings.engines, "doc_types": DOC_TYPES}

    @app.post("/api/ask")
    def ask_question(body: AskBody, user: User):
        if not body.question.strip():
            raise HTTPException(400, "請輸入問題")
        try:
            return ask(settings, user, body.question, body.engine, body.library_id,
                       body.customer_id, body.equipment_id)
        except PermissionError:
            raise HTTPException(404, "找不到知識庫") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/documents")
    def list_documents(user: User):
        with connect(settings) as conn:
            ids = list(auth.libraries_for(conn, user))
            rows = conn.execute(
                "SELECT d.id, d.title, d.filename, d.doc_type, d.customer_id, d.equipment_id, d.updated_on,"
                " d.confidentiality, d.cloud_approved_by, d.library_id, l.name AS library"
                " FROM documents d JOIN libraries l ON l.id = d.library_id"
                f" WHERE d.library_id IN ({','.join('?' * len(ids))}) ORDER BY d.created_at DESC, d.title",
                ids,
            ).fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/documents")
    def upload(user: User, file: Annotated[UploadFile, File()], library_id: Annotated[int, Form()],
               title: Annotated[str, Form()], doc_type: Annotated[str, Form()],
               updated_on: Annotated[str, Form()], confidentiality: Annotated[str, Form()],
               customer_id: Annotated[str, Form()] = "", equipment_id: Annotated[str, Form()] = "",
               not_company: Annotated[bool, Form()] = False):
        if settings.edition == "personal" and not not_company:
            raise HTTPException(400, "個人版只能放公開資料或自己的資料，請先勾選確認")
        limit = settings.max_upload_mb * 1024 * 1024
        data = file.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"檔案超過 {settings.max_upload_mb} MB")
        with connect(settings) as conn:
            library = auth.libraries_for(conn, user).get(library_id)
            if not library or not library["can_edit"]:
                raise HTTPException(403, "你沒有這個知識庫的編輯權限")
            try:
                meta = Meta(title=title, doc_type=doc_type, updated_on=updated_on, customer_id=customer_id,
                            equipment_id=equipment_id, confidentiality=confidentiality)
                doc_id = add_document(conn, settings, library_id, file.filename or "", data, meta, user["username"])
            except IngestError as exc:
                raise HTTPException(400, str(exc)) from None
        return {"id": doc_id}

    @app.put("/api/documents/{doc_id}/cloud-approval")
    def cloud_approval(doc_id: str, body: ApprovalBody, user: User):
        if not user["is_admin"]:
            raise HTTPException(403, "只有管理員可以核准上雲")
        with connect(settings) as conn:
            doc = readable_document(conn, user, doc_id)
            if body.approved and doc["confidentiality"] == "機密":
                raise HTTPException(400, "機密文件不可上雲")
            conn.execute(
                "UPDATE documents SET cloud_approved_by = ?,"
                " cloud_approved_at = CASE WHEN ? THEN datetime('now') END WHERE id = ?",
                (user["username"] if body.approved else None, body.approved, doc_id),
            )
        return {"ok": True}

    @app.delete("/api/documents/{doc_id}")
    def delete_document(doc_id: str, user: User):
        with connect(settings) as conn:
            readable_document(conn, user, doc_id, edit=True)
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        (settings.files_dir / doc_id).unlink(missing_ok=True)
        return {"ok": True}

    @app.get("/api/documents/{doc_id}/file")
    def document_file(doc_id: str, user: User):
        with connect(settings) as conn:
            doc = readable_document(conn, user, doc_id)
        suffix = PurePath(doc["filename"]).suffix.lower()
        return FileResponse(settings.files_dir / doc_id, media_type=MEDIA[suffix], filename=doc["filename"],
                            content_disposition_type="attachment" if suffix == ".docx" else "inline")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
