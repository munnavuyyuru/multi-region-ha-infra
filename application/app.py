
from flask import Flask, jsonify
import os
import socket

app = Flask(__name__)

REGION = os.getenv("APP_REGION", "unknown")


@app.get("/")
def home():
    return f"""
    <h1>Multi-Region HA Application</h1>
    <p>Status: Running</p>
    <p>Region: {REGION}</p>
    <p>Instance: {socket.gethostname()}</p>
    """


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
        "application": "multi-region-ha",
        "status": "running",
        "region": REGION,
        "instance": socket.gethostname()
    })
    

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
