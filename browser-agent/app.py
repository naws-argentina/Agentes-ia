from __future__ import annotations

import asyncio
import csv
import io
import os
import secrets
import sqlite3
import uuid
import hashlib
import hmac
from urllib.parse import parse_qs
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")

from browser_use import Agent, Browser, ChatGoogle
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse, RedirectResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "prospects.sqlite3"
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

app = FastAPI(title="Prospección comercial", docs_url=None, redoc_url=None)
jobs: dict[str, dict] = {}
SESSION_COOKIE = "prospection_session"



class SearchRequest(BaseModel):
    query: str = Field(min_length=8, max_length=500)
    limit: int = Field(default=50, ge=1, le=100)


class Prospect(BaseModel):
    business_name: str
    category: Optional[str] = None
    city: Optional[str] = None
    website: Optional[str] = None
    public_phone: Optional[str] = None
    public_email: Optional[str] = None
    instagram_url: Optional[str] = None
    facebook_url: Optional[str] = None
    source_url: Optional[str] = None
    opportunity: Optional[str] = None
    evidence: Optional[str] = None


class ProspectBatch(BaseModel):
    prospects: list[Prospect] = Field(default_factory=list)


def session_token() -> str:
    secret = os.getenv("APP_PASSWORD", "")
    if not secret:
        return ""
    return hmac.new(secret.encode(), b"agentes-ia-admin-session", hashlib.sha256).hexdigest()


def require_auth(request: Request) -> str:
    expected = session_token()
    supplied = request.cookies.get(SESSION_COOKIE, "")
    if not expected:
        raise HTTPException(status_code=503, detail="Falta configurar APP_PASSWORD en Codespaces.")
    if not secrets.compare_digest(supplied, expected):
        if request.url.path == "/":
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        raise HTTPException(status_code=401, detail="Sesión no válida. Volvé a iniciar sesión en /login.")
    return "admin"


@app.get("/login", response_class=HTMLResponse)
async def login_page():
    if not os.getenv("APP_PASSWORD", ""):
        return HTMLResponse("<h2>Falta configurar APP_PASSWORD en GitHub Codespaces Secrets.</h2>", status_code=503)
    return """<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Acceso · Prospección comercial</title><style>body{font-family:system-ui;background:#f4f6fa;margin:0;padding:24px;color:#172033}
    main{max-width:420px;margin:12vh auto;background:white;padding:24px;border-radius:16px}input,button{width:100%;padding:13px;margin-top:12px;border-radius:9px;font:inherit;box-sizing:border-box}
    input{border:1px solid #cbd5e1}button{border:0;background:#0f766e;color:white;font-weight:700}</style>
    <main><h2>Prospección comercial</h2><p>Ingresá la contraseña del panel.</p><form method="post" action="/login">
    <label for="password">Contraseña</label><input id="password" name="password" type="password" autocomplete="current-password" required>
    <button type="submit">Ingresar</button></form></main></html>"""


@app.post("/login")
async def login(request: Request):
    expected = os.getenv("APP_PASSWORD", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Falta configurar APP_PASSWORD en Codespaces.")
    body = (await request.body()).decode("utf-8", errors="replace")
    supplied = parse_qs(body).get("password", [""])[0]
    if not secrets.compare_digest(supplied.encode(), expected.encode()):
        return HTMLResponse("<h3>Contraseña incorrecta. Volvé atrás e intentá nuevamente.</h3>", status_code=401)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(SESSION_COOKIE, session_token(), httponly=True, samesite="lax", max_age=86400, path="/")
    return response


@app.post("/logout")
async def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prospects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                business_name TEXT NOT NULL, category TEXT, city TEXT, website TEXT,
                public_phone TEXT, public_email TEXT, instagram_url TEXT, facebook_url TEXT,
                source_url TEXT, opportunity TEXT, evidence TEXT, created_at TEXT NOT NULL
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(prospects)")}
        if "contact_status" not in columns:
            conn.execute("ALTER TABLE prospects ADD COLUMN contact_status TEXT NOT NULL DEFAULT 'pendiente'")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS search_jobs (
                id TEXT PRIMARY KEY, query TEXT NOT NULL, requested INTEGER NOT NULL,
                status TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
                found INTEGER NOT NULL DEFAULT 0, saved INTEGER NOT NULL DEFAULT 0,
                summary TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS search_job_prospects (
                search_job_id TEXT NOT NULL,
                prospect_id INTEGER NOT NULL,
                PRIMARY KEY (search_job_id, prospect_id),
                FOREIGN KEY(search_job_id) REFERENCES search_jobs(id),
                FOREIGN KEY(prospect_id) REFERENCES prospects(id)
            )
        """)
        conn.commit()


def save_prospects(items: list[Prospect], job_id: str) -> int:
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    with sqlite3.connect(DB_PATH) as conn:
        for item in items:
            row = item.model_dump()
            key = row.get("source_url") or f"{row['business_name']}|{row.get('city') or ''}"
            existing = conn.execute(
                """SELECT id FROM prospects WHERE
                COALESCE(NULLIF(source_url,''), business_name || '|' || COALESCE(city,'')) = ?
                LIMIT 1""", (key,)
            ).fetchone()
            if existing:
                prospect_id = existing[0]
            else:
                cursor = conn.execute(
                    """INSERT INTO prospects
                    (business_name,category,city,website,public_phone,public_email,
                     instagram_url,facebook_url,source_url,opportunity,evidence,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (row["business_name"], row.get("category"), row.get("city"),
                     row.get("website"), row.get("public_phone"), row.get("public_email"),
                     row.get("instagram_url"), row.get("facebook_url"), row.get("source_url"),
                     row.get("opportunity"), row.get("evidence"), now)
                )
                prospect_id = cursor.lastrowid
                inserted += 1
            conn.execute(
                "INSERT OR IGNORE INTO search_job_prospects (search_job_id, prospect_id) VALUES (?,?)",
                (job_id, prospect_id)
            )
        conn.commit()
    return inserted


def get_prospects(limit: int = 200, job_id: Optional[str] = None) -> list[dict]:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        if job_id:
            rows = conn.execute(
                """SELECT p.* FROM prospects p
                   JOIN search_job_prospects jp ON jp.prospect_id=p.id
                   WHERE jp.search_job_id=? ORDER BY p.id DESC LIMIT ?""",
                (job_id, limit)
            ).fetchall()
        else:
            latest = conn.execute(
                "SELECT id FROM search_jobs ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if latest:
                rows = conn.execute(
                    """SELECT p.* FROM prospects p
                       JOIN search_job_prospects jp ON jp.prospect_id=p.id
                       WHERE jp.search_job_id=? ORDER BY p.id DESC LIMIT ?""",
                    (latest["id"], limit)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM prospects ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def is_caba_request(query: str) -> bool:
    value = query.casefold()
    return any(term in value for term in ("caba", "capital federal", "ciudad autónoma de buenos aires", "ciudad autonoma de buenos aires"))


def is_caba_city(city: Optional[str]) -> bool:
    if not city:
        return False
    value = city.casefold()
    barrios = (
        "agronomía", "almagro", "balvanera", "barracas", "belgrano", "boedo",
        "caballito", "chacarita", "coghlan", "colegiales", "constitución",
        "flores", "floresta", "la boca", "la paternal", "liniers", "mataderos",
        "monserrat", "monte castro", "nueva pompeya", "núñez", "palermo",
        "parque avellaneda", "parque chacabuco", "parque chas", "parque patricios",
        "puerto madero", "recoleta", "retiro", "saavedra", "san cristóbal",
        "san nicolás", "san telmo", "vélez sársfield", "versalles", "villa crespo",
        "villa devoto", "villa general mitre", "villa lugano", "villa luro",
        "villa ortúzar", "villa pueyrredón", "villa real", "villa riachuelo",
        "villa santa rita", "villa soldati", "villa urquiza"
    )
    return any(term in value for term in ("caba", "capital federal", "ciudad autónoma", "ciudad autonoma")) or any(
        barrio in value for barrio in barrios
    )


def validate_scope(prospects: list[Prospect], query: str) -> list[Prospect]:
    if not is_caba_request(query):
        return prospects
    return [p for p in prospects if is_caba_city(p.city)]


def update_job(job_id: str, **values) -> None:
    init_db()
    allowed = {"status", "progress", "found", "saved", "summary", "error"}
    fields = [(k, v) for k, v in values.items() if k in allowed]
    if not fields:
        return
    fields.append(("updated_at", datetime.now(timezone.utc).isoformat()))
    assignments = ", ".join(f"{key}=?" for key, _ in fields)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(f"UPDATE search_jobs SET {assignments} WHERE id=?",
                     [value for _, value in fields] + [job_id])
        conn.commit()


def read_job(job_id: str) -> Optional[dict]:
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM search_jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


async def run_search(job_id: str, query: str, limit: int) -> None:
    update_job(job_id, status="running", error=None)
    try:
        api_key = os.getenv("GOOGLE_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Falta GOOGLE_API_KEY en Codespaces Secrets.")
        llm = ChatGoogle(model=MODEL, api_key=api_key)
        browser = Browser("chromium", headless=True)
        total_found = 0
        total_saved = 0
        summaries = []
        batch_size = 10
        for offset in range(0, limit, batch_size):
            batch_limit = min(batch_size, limit - offset)
            batch_number = offset // batch_size + 1
            task = f"""
            Investigá hasta {batch_limit} negocios comerciales REALES.
            Búsqueda y zona solicitada (restricción obligatoria): {query}
            Si la zona solicitada es CABA, devolvé únicamente direcciones de barrios de CABA.
            En el campo city indicá "CABA — [barrio]" y nunca uses "Buenos Aires" sin barrio.
            No incluyas localidades del Gran Buenos Aires ni Provincia de Buenos Aires.
            Lote {batch_number}: buscá negocios distintos y ampliá la cobertura dentro
            de la zona indicada. Consultá buscadores, Google Maps y páginas públicas de
            empresas o perfiles comerciales de Instagram y Facebook cuando sean accesibles
            sin iniciar sesión. Devolvé nombre, rubro, localidad, sitio web, teléfono y
            correo publicados, URL pública de Instagram/Facebook, URL de fuente y una
            oportunidad comercial respaldada por evidencia.
            No inventes ni infieras datos; si falta, null. Incluí una fuente verificable.
            No inicies sesión ni uses credenciales; no eludas CAPTCHA, bloqueos ni controles.
            No accedas a mensajes, grupos cerrados ni datos personales no públicos.
            No envíes mensajes ni completes formularios. Solo lectura pública.
            Evitá duplicados y no rellenes cupos con datos no verificados.
            Devolvé como máximo {batch_limit} resultados estructurados.
            """
            agent = Agent(
                task=task, llm=llm, browser=browser,
                output_model_schema=ProspectBatch,
                extend_system_message=(
                    "Sos un asistente de investigación comercial. Usá solo datos comerciales "
                    "públicos y verificables. No contactes personas ni sortees controles."
                ),
                judge=False,
            )
            result = await agent.run(max_steps=16, timeout=300)
            structured = result.structured_output
            if not structured or not getattr(structured, "prospects", None):
                raise RuntimeError(
                    "El agente no devolvió resultados estructurados válidos. "
                    "Revisá el log del servidor y la disponibilidad del modelo."
                )
            prospects = validate_scope(structured.prospects[:batch_limit], query)
            saved = save_prospects(prospects, job_id) if prospects else 0
            total_found += len(prospects)
            total_saved += saved
            summary = result.final_result() or result.partial or ""
            if summary:
                summaries.append(str(summary)[:1500])
            update_job(job_id, progress=min(offset + batch_limit, limit),
                       found=total_found, saved=total_saved,
                       summary="\\n".join(summaries[-3:]))
        update_job(job_id, status="completed", progress=limit, found=total_found,
                   saved=total_saved, summary="\\n".join(summaries[-3:]) or
                   ("No se encontraron negocios que cumplan los filtros solicitados."
                    if total_found == 0 else "La investigación terminó. Revisá los resultados guardados."))
    except Exception as exc:
        update_job(job_id, status="error", error=str(exc)[:1200])


@app.on_event("startup")
async def resume_interrupted_jobs():
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT id, query, requested FROM search_jobs WHERE status IN ('queued','running')"
        ).fetchall()
    for job_id, query, requested in rows:
        asyncio.create_task(run_search(job_id, query, requested))


@app.get("/", response_class=HTMLResponse)
async def home(_: str = Depends(require_auth)):
    return HTML


@app.get("/api/health")
async def health(_: str = Depends(require_auth)):
    return {"ok": True, "browser": "local Chromium", "model": MODEL}


@app.post("/api/search")
async def start_search(body: SearchRequest, _: str = Depends(require_auth)):
    if not os.getenv("GOOGLE_API_KEY", "").strip():
        raise HTTPException(status_code=503, detail="Falta GOOGLE_API_KEY en Codespaces Secrets.")
    job_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    init_db()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """INSERT INTO search_jobs (id,query,requested,status,created_at,updated_at)
               VALUES (?,?,?,'queued',?,?)""",
            (job_id, body.query, body.limit, now, now)
        )
        conn.commit()
    asyncio.create_task(run_search(job_id, body.query, body.limit))
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/jobs/{job_id}")
async def job_status(job_id: str, _: str = Depends(require_auth)):
    job = read_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Trabajo no encontrado.")
    return job

@app.get("/api/prospects")
async def prospects(job_id: Optional[str] = None, _: str = Depends(require_auth)):
    return {"prospects": get_prospects(job_id=job_id)}


@app.get("/api/export.csv")
async def export_csv(_: str = Depends(require_auth)):
    rows = get_prospects(5000)
    output = io.StringIO()
    columns = ["business_name", "category", "city", "website", "public_phone",
               "public_email", "instagram_url", "facebook_url", "source_url",
               "opportunity", "evidence", "contact_status", "created_at"]
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=prospectos.csv"})


HTML = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#111827"><title>Prospección comercial</title>
<style>
:root{font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#172033;background:#f4f6fa}
*{box-sizing:border-box}body{margin:0}.wrap{max-width:760px;margin:auto;padding:20px 14px 48px}
header{padding:22px 0 12px}h1{font-size:25px;margin:0 0 6px;letter-spacing:-.7px}p{color:#64748b;margin:0 0 18px;line-height:1.5}
.panel,.card{background:white;border:1px solid #e2e8f0;border-radius:16px;padding:16px;margin:12px 0;box-shadow:0 4px 16px #0f172a08}
label{display:block;font-weight:650;margin:0 0 8px}textarea,input{width:100%;font:inherit;border:1px solid #cbd5e1;border-radius:10px;padding:12px;background:#fff;color:#172033}
textarea{min-height:110px;resize:vertical}.row{display:flex;gap:10px;align-items:center;margin-top:12px}
input[type=number]{max-width:110px}button,.button{border:0;border-radius:10px;background:#0f766e;color:#fff;padding:13px 16px;font:inherit;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block}
button:disabled{opacity:.55}.muted{color:#64748b;font-size:13px}.status{padding:12px;border-radius:10px;background:#ecfeff;color:#155e75;margin-top:12px;white-space:pre-wrap}
.card h3{font-size:17px;margin:0 0 7px}.meta{font-size:13px;color:#64748b;margin-bottom:8px}.links{display:flex;gap:12px;flex-wrap:wrap;font-size:14px}.links a{color:#0f766e;overflow-wrap:anywhere}
.pill{font-size:12px;background:#f1f5f9;border-radius:99px;padding:4px 8px;display:inline-block;margin:2px}
</style></head><body><main class="wrap">
<header><h1>Prospección comercial</h1><p>Investigación de negocios con Browser Use y Chromium local en Codespaces.</p></header>
<section class="panel"><label for="query">¿Qué clientes buscamos?</label>
<textarea id="query" placeholder="Ej.: consultorios odontológicos de CABA y Zona Oeste sin sitio web. Revisá sus páginas públicas y redes comerciales."></textarea>
<div class="row"><label for="limit" style="margin:0">Máximo (hasta 100)</label><input id="limit" type="number" min="1" max="100" value="50"><button id="start">Iniciar búsqueda</button></div>
<div class="muted" style="margin-top:10px">Solo consulta información pública. No inicia sesión, no evita bloqueos y no envía mensajes.</div>
<div id="status" class="status" hidden></div></section>
<section class="panel"><div class="row" style="justify-content:space-between;margin:0"><strong>Prospectos guardados</strong><a class="button" href="/api/export.csv">Exportar CSV</a></div>
<div id="results" class="muted" style="margin-top:12px">Cargando…</div></section></main>
<script>
const box=document.querySelector('#status'),results=document.querySelector('#results'),button=document.querySelector('#start');
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function link(url,label){if(!url)return '';try{const u=new URL(url);if(!['http:','https:'].includes(u.protocol))return '';return '<a href="'+esc(u.href)+'" target="_blank" rel="noopener">'+label+'</a>'}catch{return ''}}
function explainError(value){if(value===null||value===undefined)return '';if(typeof value==='string')return value;if(Array.isArray(value))return value.map(explainError).filter(Boolean).join(' · ');if(typeof value==='object'){const loc=Array.isArray(value.loc)?value.loc.join('.') : '';const msg=value.msg||value.message||value.error||'';const type=value.type||'';return [loc,msg,type].filter(Boolean).join(': ')||JSON.stringify(value)}return String(value)}
async function readJson(response){const raw=await response.text();if(!raw)throw Error('El servidor devolvió una respuesta vacía (HTTP '+response.status+'). Revisá que el Codespace esté activo y que el servidor siga ejecutándose.');let data;try{data=JSON.parse(raw)}catch{throw Error('El servidor no devolvió JSON válido (HTTP '+response.status+'). '+raw.slice(0,240))}if(!response.ok){const detail=explainError(data.detail||data.error||data.message);throw Error(detail||('Error HTTP '+response.status))}return data}
async function loadProspects(){try{const r=await fetch('/api/prospects',{headers:{'Accept':'application/json'}});const data=await readJson(r);if(!data.prospects.length){results.textContent='Todavía no hay prospectos guardados.';return}
results.innerHTML=data.prospects.map(p=>'<article class="card"><h3>'+esc(p.business_name)+'</h3><div class="meta">'+esc(p.category||'Rubro no identificado')+' · '+esc(p.city||'Ubicación no identificada')+'</div>'+(p.opportunity?'<p>'+esc(p.opportunity)+'</p>':'')+(p.public_phone?'<span class="pill">'+esc(p.public_phone)+'</span>':'')+(p.public_email?'<span class="pill">'+esc(p.public_email)+'</span>':'')+'<div class="links">'+(p.public_phone?'<a href="https://wa.me/'+esc(p.public_phone.replace(/\\D/g,''))+'" target="_blank" rel="noopener">WhatsApp</a>':'')+(p.public_email?'<a href="mailto:'+esc(p.public_email)+'">Correo</a>':'')+link(p.website,'Web')+link(p.instagram_url,'Instagram')+link(p.facebook_url,'Facebook')+link(p.source_url,'Fuente')+'</div></article>').join('')}
catch(e){results.textContent='No se pudieron cargar los prospectos: '+e.message}}
async function poll(id){for(let i=0;i<1200;i++){await new Promise(r=>setTimeout(r,3000));const r=await fetch('/api/jobs/'+id,{headers:{'Accept':'application/json'}});const j=await readJson(r);box.textContent='Estado: '+j.status+(j.found!==undefined?' · Encontrados: '+j.found+' · Nuevos guardados: '+j.saved:'')+(j.error?'\n'+j.error:'');if(j.status==='completed'||j.status==='error'){button.disabled=false;await loadProspects();if(j.summary)box.textContent+='\n\n'+j.summary;return}}button.disabled=false;box.textContent+='\nLa búsqueda sigue en proceso. Podés volver a consultar.'}
button.addEventListener('click',async()=>{const query=document.querySelector('#query').value.trim(),limit=Number(document.querySelector('#limit').value);if(query.length<8){alert('Escribí una búsqueda más específica.');return}button.disabled=true;box.hidden=false;box.textContent='Iniciando navegador y agente…';try{if(!Number.isInteger(limit)||limit<1||limit>100)throw Error('El máximo debe estar entre 1 y 100.');const r=await fetch('/api/search',{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify({query,limit})});const d=await readJson(r);await poll(d.job_id)}catch(e){box.textContent='Error: '+e.message;button.disabled=false}});
loadProspects();
</script></body></html>"""
