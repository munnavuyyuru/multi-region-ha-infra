import os
import socket
import boto3

from flask import Flask, jsonify, request, send_from_directory
import psycopg2
from psycopg2.extras import RealDictCursor

app = Flask(__name__)

REGION = os.getenv("APP_REGION", "unknown")
DB_HOST = os.getenv("DB_HOST")
DB_NAME = os.getenv("DB_NAME", "haapp")
DB_USER = os.getenv("DB_USER", "haadmin")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_READ_ONLY = os.getenv("DB_READ_ONLY", "false").lower() == "true"

# Password is retrieved from AWS Systems Manager Parameter Store.
DB_PASSWORD_PARAMETER = os.getenv(
    "DB_PASSWORD_PARAMETER",
    "/multi-region-ha/database/password"
)

SSM_REGION = os.getenv("SSM_REGION", "ap-south-1")


def get_db_password():
    ssm = boto3.client("ssm", region_name=SSM_REGION)

    response = ssm.get_parameter(
        Name=DB_PASSWORD_PARAMETER,
        WithDecryption=True
    )

    return response["Parameter"]["Value"]


def get_connection():
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=get_db_password(),
        connect_timeout=5,
        sslmode="require"
    )


def initialize_database():
    conn = get_connection()

    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id SERIAL PRIMARY KEY,
                    content TEXT NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

        conn.commit()
    finally:
        conn.close()


@app.get("/")
def serve_ui():
    return send_from_directory("static", "index.html")


@app.get("/static/<path:path>")
def serve_static(path):
    return send_from_directory("static", path)


@app.get("/health")
def health():
    return jsonify({
        "status": "healthy",
        "region": REGION,
        "instance": socket.gethostname()
    }), 200


@app.get("/api/status")
def status():
    return jsonify({
        "status": "healthy",
        "region": REGION,
        "instance": socket.gethostname()
    }), 200


@app.get("/api/status")
def status():
    try:
        conn = get_connection()

        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()

        conn.close()

        return jsonify({
            "application": "multi-region-ha",
            "status": "running",
            "database": "connected",
            "region": REGION,
            "instance": socket.gethostname()
        }), 200

    except Exception as exc:
        app.logger.exception("Database status check failed")

        return jsonify({
            "application": "multi-region-ha",
            "status": "running",
            "database": "unavailable",
            "region": REGION,
            "error": str(exc)
        }), 503


@app.post("/api/notes")
def create_note():
    data = request.get_json(silent=True)

    if DB_READ_ONLY:
        return jsonify({
            "error": "This DR application is in read-only mode"
        }), 403

    if not data or not isinstance(data.get("content"), str):
        return jsonify({
            "error": "JSON content field is required"
        }), 400

    content = data["content"].strip()

    if not content:
        return jsonify({
            "error": "Content cannot be empty"
        }), 400

    if len(content) > 5000:
        return jsonify({
            "error": "Content exceeds 5000 characters"
        }), 400

    conn = get_connection()

    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id SERIAL PRIMARY KEY,
                    content TEXT NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            cursor.execute("""
                INSERT INTO notes (content)
                VALUES (%s)
                RETURNING id, content, created_at
            """, (content,))

            note = cursor.fetchone()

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
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("""
                SELECT id, content, created_at
                FROM notes
                ORDER BY id DESC
            """)

            notes = cursor.fetchall()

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
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("""
                SELECT id, content, created_at
                FROM notes
                WHERE id = %s
            """, (note_id,))

            note = cursor.fetchone()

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
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT
                        pg_is_in_recovery() AS is_replica,
                        current_database() AS database_name,
                        NOW() AS checked_at
                """)
                result = cursor.fetchone()
        finally:
            conn.close()

        return jsonify({
            "region": REGION,
            "database": result[1],
            "is_read_replica": result[0],
            "checked_at": result[2].isoformat(),
            "read_only_mode": DB_READ_ONLY
        }), 200

    except Exception:
        app.logger.exception("Replica verification failed")
        return jsonify({
            "error": "Database verification failed"
        }), 503



if __name__ == "__main__":
    try:
        initialize_database()
    except Exception:
        app.logger.exception("Database initialization skipped")
    app.run(host="0.0.0.0", port=5000)
