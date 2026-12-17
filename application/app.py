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
DR_ACTIVATION_PARAMETER = os.getenv("DR_ACTIVATION_PARAMETER","")

DB_PASSWORD_PARAMETER = os.getenv("DB_PASSWORD_PARAMETER", "/multi-region-ha/database/password")
SSM_REGION = os.getenv("SSM_REGION", "ap-south-1")


def get_db_password():
    ssm = boto3.client("ssm", region_name=SSM_REGION)
    return ssm.get_parameter(Name=DB_PASSWORD_PARAMETER, WithDecryption=True)["Parameter"]["Value"]


def is_dr_activated():
    if not DR_ACTIVATION_PARAMETER:
        return False

    try:
        ssm = boto3.client("ssm", region_name=SSM_REGION)

        response = ssm.get_parameter(
            Name=DR_ACTIVATION_PARAMETER
        )

        return (
            response["Parameter"]["Value"].lower() == "true"
        )

    except Exception:
        app.logger.exception("Could not read DR activation setting")
        return False


def writes_are_enabled():
    # The DR activation parameter overrides the initial
    # read-only setting only after operator approval.
    if DR_ACTIVATION_PARAMETER:
        return is_dr_activated()

    return not DB_READ_ONLY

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
    return app.send_static_file("index.html")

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
    if not writes_are_enabled():
        return jsonify({
            "error": "DR application is not activated for writes"
        }), 403
    if not data or not isinstance(data.get("content"), str):
        return jsonify({"error": "JSON content field is required"}), 400
    content = data["content"].strip()
    if not content:
        return jsonify({"error": "Content cannot be empty"}), 400
    if len(content) > 5000:
        return jsonify({"error": "Content exceeds 5000 characters"}), 400
    conn = get_connection()
    try:
        # Activation alone is not enough: the replica could still be in
        # recovery. Fail clearly with 503 instead of a confusing 500.
        with conn.cursor() as cur:
            cur.execute("SELECT pg_is_in_recovery()")
            if cur.fetchone()[0]:
                return jsonify({"error": "Database is still a read replica"}), 503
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
        return jsonify({"region": REGION, "database": result[1], "is_read_replica": result[0], "checked_at": result[2].isoformat(), "read_only_mode": not writes_are_enabled()}), 200
    except Exception:
        app.logger.exception("Replica verification failed")
        return jsonify({"error": "Database verification failed"}), 503

@app.get("/dr-ready")
def dr_ready():
    # DR must be explicitly activated by an operator.
    if not is_dr_activated():
        return jsonify({
            "status": "not_ready",
            "reason": "DR activation is pending"
        }), 503

    conn = None

    try:
        conn = get_connection()

        with conn.cursor() as cursor:
            cursor.execute("SELECT pg_is_in_recovery()")
            is_replica = cursor.fetchone()[0]

        if is_replica:
            return jsonify({
                "status": "not_ready",
                "reason": "Database is still a read replica"
            }), 503

        return jsonify({
            "status": "ready",
            "region": REGION,
            "database": "writable"
        }), 200

    except Exception:
        app.logger.exception("DR readiness check failed")

        return jsonify({
            "status": "not_ready",
            "reason": "Database verification failed"
        }), 503

    finally:
        if conn:
            conn.close()

if __name__ == "__main__":
    try:
        initialize_database()
    except Exception:
        app.logger.exception("Database initialization skipped")
    app.run(host="0.0.0.0", port=5000)
