import os
import socket
import boto3

from flask import Flask, jsonify, request
from flask_cors import CORS
import psycopg2
from psycopg2.extras import RealDictCursor

app = Flask(__name__)
CORS(app)

REGION = os.getenv("APP_REGION", "unknown")
DB_HOST = os.getenv("DB_HOST")
DB_NAME = os.getenv("DB_NAME", "haapp")
DB_USER = os.getenv("DB_USER", "haadmin")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_READ_ONLY = os.getenv("DB_READ_ONLY", "false").lower() == "true"

DB_PASSWORD_PARAMETER = os.getenv("DB_PASSWORD_PARAMETER", "/multi-region-ha/database/password")
SSM_REGION = os.getenv("SSM_REGION", "ap-south-1")

# Minimal UI HTML
INDEX_HTML = """
<!DOCTYPE html>
<html><head><title>Multi-Region HA App</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f1f5f9;padding:20px;max-width:800px;margin:0 auto}
.card{background:#1e293b;border:1px solid #334155;border-radius:8px;padding:20px;margin:16px 0}
h1{color:#3b82f6}h2{color:#f1f5f9}.status{padding:8px 12px;border-radius:999px;font-size:12px;font-weight:600;display:inline-block}
.healthy{background:#22c55e}.unhealthy{background:#ef4444}.warning{background:#f59e0b}
button{background:#3b82f6;color:white;border:none;padding:10px 20px;border-radius:6px;cursor:pointer;font-weight:600}
button:disabled{opacity:0.5;cursor:not-allowed}
input,textarea{width:100%;padding:10px;margin:8px 0;background:#0f172a;border:1px solid #334155;border-radius:6px;color:#f1f5f9}
table{width:100%;border-collapse:collapse}th,td{padding:10px;text-align:left;border-bottom:1px solid #334155}
.banner{background:rgba(245,158,11,0.15);border:1px solid #f59e0b;color:#f59e0b;padding:12px;border-radius:6px;margin:16px 0;display:none}
.banner.show{display:flex;align-items:center;gap:8px}
</style></head><body>
<div style="max-width:800px;margin:0 auto;padding:20px">
<h1>Multi-Region HA App</h1>
<span class="status" id="regionBadge" style="background:#3b82f6">Loading...</span>
<div class="banner" id="readonlyBanner"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="6" width="20" height="12" rx="2"></rect><path d="M10 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg><span>Read-only mode — writes disabled on DR replica</span></div>
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;margin:20px 0">
<div style="background:#1e293b;border:1px solid #334155;border-radius:8px;padding:20px">
<h3 style="color:#94a3b8;font-size:12px;text-transform:uppercase;margin-bottom:12px">Application Status</h3>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span class="status" id="healthDot"></span><span>Health</span><span id="healthValue" style="font-family:monospace;color:#94a3b8">Checking...</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span class="status" id="dbDot"></span><span>Database</span><span id="dbValue" style="font-family:monospace;color:#94a3b8">Checking...</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span>Instance</span><span id="instanceValue" style="font-family:monospace;color:#94a3b8">-</span></div>
</div>
<div style="background:#1e293b;border:1px solid #334155;border-radius:8px;padding:20px">
<h3 style="color:#94a3b8;font-size:12px;text-transform:uppercase;margin-bottom:12px">Replica Check</h3>
<div style="margin:8px 0"><span class="status" id="replicaBadge">Unknown</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span>Region</span><span id="replicaRegion" style="font-family:monospace;color:#94a3b8">-</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span>Database</span><span id="replicaDb" style="font-family:monospace;color:#94a3b8">-</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span>Last Check</span><span id="replicaChecked" style="font-family:monospace;color:#94a3b8">-</span></div>
<div style="display:flex;align-items:center;gap:12px;margin:8px 0"><span>Read-only Mode</span><span id="replicaReadonly" style="font-family:monospace;color:#94a3b8">-</span></div>
<button onclick="fetchReplicaCheck()">Refresh</button>
</div>
</div>
<div style="background:#1e293b;border:1px solid #334155;border-radius:8px;padding:20px;margin:16px 0">
<h2>Create Note</h2>
<form id="noteForm"><textarea id="noteContent" placeholder="Enter note (max 5000 chars)" maxlength="5000" rows="3"></textarea><button type="submit" id="saveBtn">Save Note</button></form>
</div>
<div style="background:#1e293b;border:1px solid #334155;border-radius:8px;padding:20px;margin:16px 0">
<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px"><h2>Notes</h2><button onclick="fetchNotes()">Refresh</button></div>
<table id="notesTable"><thead><tr><th>ID</th><th>Content</th><th>Created At</th></tr></thead><tbody id="notesBody"><tr><td colspan="3" style="text-align:center;padding:30px;color:#94a3b8">Loading...</td></tr></tbody></table>
</div>
</div>
<div class="toast" id="errorToast" style="position:fixed;bottom:20px;right:20px;background:#ef4444;color:white;padding:12px 20px;border-radius:6px;display:none;z-index:100"><span id="errorMsg"></span><button onclick="this.parentElement.style.display=\"none\"">✕</button></div>
<script>
const API=""; let readonlyMode=false;
function toast(m){const t=document.getElementById("errorToast");document.getElementById("errorMsg").textContent=m;t.style.display="flex";setTimeout(()=>t.style.display="none",5000)}
function $(id){return document.getElementById(id)}
async function fetchStatus(){try{const r=await fetch("/api/status");const d=await r.json();$("regionBadge").textContent=d.region||"?";$("healthDot").className="status "+(d.status==="running"?"healthy":"unhealthy");$("healthValue").textContent=d.status||"?";$("dbDot").className="status "+(d.database==="connected"?"healthy":"unhealthy");$("dbValue").textContent=d.database||"?";$("instanceValue").textContent=d.instance||"-"}catch(e){$("healthDot").className="status unhealthy";$("dbDot").className="status unhealthy";$("healthValue").textContent="Error";$("dbValue").textContent="Error";toast("Status error: "+e)}}
async function fetchReplica(){try{const r=await fetch("/api/replica-check");const d=await r.json();const b=$("replicaBadge");b.textContent=d.is_read_replica?"Read Replica":"Primary";b.className="status "+(d.is_read_replica?"warning":"healthy");$("replicaRegion").textContent=d.region||"-";$("replicaDb").textContent=d.database||"-";$("replicaChecked").textContent=d.checked_at?new Date(d.checked_at).toLocaleString():"-";$("replicaReadonly").textContent=d.read_only_mode?"Yes":"No";readonlyMode=d.read_only_mode===true;const ban=$("readonlyBanner"),btn=$("saveBtn"),ta=$("noteContent");if(readonlyMode){ban.classList.add("show");btn.disabled=true;ta.disabled=true;ta.placeholder="Read-only mode — cannot create notes on DR replica"}else{ban.classList.remove("show");btn.disabled=false;ta.disabled=false;ta.placeholder="Enter note (max 5000 chars)"}}catch(e){$("replicaBadge").textContent="Error";toast("Replica error: "+e)}}
async function fetchNotes(){const tb=$("notesBody");tb.innerHTML="<tr><td colspan=3 style=text-align:center;color:#94a3b8;padding:30px>Loading...</td></tr>";try{const r=await fetch("/api/notes");if(!r.ok)throw new Error("HTTP "+r.status);const n=await r.json();if(!n.length){tb.innerHTML="<tr><td colspan=3 style=text-align:center;color:#94a3b8;padding:30px>No notes yet</td></tr>";return}tb.innerHTML=n.map(n=>`<tr><td>${n.id}</td><td>${escape(n.content)}</td><td>${new Date(n.created_at).toLocaleString()}</td></tr>`).join("")}catch(e){tb.innerHTML="<tr><td colspan=3 style=text-align:center;color:#ef4444;padding:30px>Error: "+escape(e.message)+"</td></tr>";toast("Notes error: "+e)}}
function escape(s){return String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c]))}
$("noteForm").onsubmit=async e=>{e.preventDefault();if(readonlyMode){toast("Read-only mode");return}const c=$("noteContent").value.trim();if(!c){toast("Empty content");return}const btn=$("saveBtn");btn.disabled=true;btn.textContent="Saving...";try{const r=await fetch("/api/notes",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({content:c})});const d=await r.json();if(!r.ok)throw new Error(d.error||"HTTP "+r.status);$("noteContent").value="";fetchNotes()}catch(e){toast("Save failed: "+e)}finally{btn.disabled=readonlyMode;btn.textContent="Save Note"}}
async function init(){await Promise.all([fetchStatus(),fetchReplica(),fetchNotes()]);setInterval(()=>{fetchStatus();fetchReplica()},30000)}init();
</script></body></html>
"""

def get_db_password():
    ssm = boto3.client("ssm", region_name=SSM_REGION)
    return ssm.get_parameter(Name=DB_PASSWORD_PARAMETER, WithDecryption=True)["Parameter"]["Value"]

def get_connection():
    return psycopg2.connect(host=DB_HOST, port=DB_PORT, database=DB_NAME, user=DB_USER, password=get_db_password(), connect_timeout=5, sslmode="require")

def initialize_database():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS notes (id SERIAL PRIMARY KEY, content TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW())")
        conn.commit()
    finally:
        conn.close()

@app.get("/")
def serve_ui():
    return INDEX_HTML

@app.get("/health")
def health():
    return jsonify({"status":"healthy","region":REGION,"instance":socket.gethostname()}), 200

@app.get("/api/status")
def status():
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        conn.close()
        return jsonify({"application":"multi-region-ha","status":"running","database":"connected","region":REGION,"instance":socket.gethostname()}), 200
    except Exception as exc:
        app.logger.exception("Database status check failed")
        return jsonify({"application":"multi-region-ha","status":"running","database":"unavailable","region":REGION,"error":str(exc)}), 503

@app.post("/api/notes")
def create_note():
    data = request.get_json(silent=True)
    if DB_READ_ONLY:
        return jsonify({"error": "This DR application is in read-only mode"}), 403
    if not data or not isinstance(data.get("content"), str):
        return jsonify({"error": "JSON content field is required"}), 400
    content = data["content"].strip()
    if not content:
        return jsonify({"error": "Content cannot be empty"}), 400
    if len(content) > 5000:
        return jsonify({"error": "Content exceeds 5000 characters"}), 400
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS notes (id SERIAL PRIMARY KEY, content TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW())")
            cur.execute("INSERT INTO notes (content) VALUES (%s) RETURNING id, content, created_at", (content,))
            note = cur.fetchone()
        conn.commit()
        return jsonify(note), 201
    except Exception:
        conn.rollback()
        app.logger.exception("Failed to create note")
        return jsonify({"error": "Failed to create note"}), 500
    finally:
        conn.close()

@app.get("/api/notes")
def get_notes():
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, content, created_at FROM notes ORDER BY id DESC")
            notes = cur.fetchall()
        return jsonify(notes), 200
    except Exception:
        app.logger.exception("Failed to retrieve notes")
        return jsonify({"error": "Failed to retrieve notes"}), 500
    finally:
        conn.close()

@app.get("/api/notes/<int:note_id>")
def get_note(note_id):
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, content, created_at FROM notes WHERE id = %s", (note_id,))
            note = cur.fetchone()
        if note is None:
            return jsonify({"error": "Note not found"}), 404
        return jsonify(note), 200
    except Exception:
        app.logger.exception("Failed to retrieve note")
        return jsonify({"error": "Failed to retrieve note"}), 500
    finally:
        conn.close()

@app.get("/api/replica-check")
def replica_check():
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_is_in_recovery() AS is_replica, current_database() AS database_name, NOW() AS checked_at")
                result = cur.fetchone()
        finally:
            conn.close()
        return jsonify({"region": REGION, "database": result[1], "is_read_replica": result[0], "checked_at": result[2].isoformat(), "read_only_mode": DB_READ_ONLY}), 200
    except Exception:
        app.logger.exception("Replica verification failed")
        return jsonify({"error": "Database verification failed"}), 503

if __name__ == "__main__":
    try:
        initialize_database()
    except Exception:
        app.logger.exception("Database initialization skipped")
    app.run(host="0.0.0.0", port=5000)
