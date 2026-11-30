import os
import secrets
import sqlite3
import string
from urllib.parse import urlparse

from flask import Flask, abort, g, jsonify, redirect, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "urls.db"))
ALPHABET = string.ascii_letters + string.digits


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS urls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    original_url TEXT NOT NULL,
                    clicks INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_urls_original_url ON urls(original_url)"
            )
    finally:
        conn.close()


def valid_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme in ("http", "https")
        and bool(parsed.netloc)
        and "." in parsed.netloc
    )


def generate_code(length: int = 6) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def insert_short_url(db, original_url: str, length: int = 6, max_attempts: int = 10) -> str:
    for _ in range(max_attempts):
        code = generate_code(length)
        try:
            db.execute(
                "INSERT INTO urls (code, original_url) VALUES (?, ?)",
                (code, original_url),
            )
            db.commit()
            return code
        except sqlite3.IntegrityError:
            db.rollback()
    raise RuntimeError("Could not generate a unique short code")


# Run on import so Gunicorn workers always have the table ready
init_db()


@app.route("/health")
def health():
    return jsonify(status="ok"), 200


@app.route("/", methods=["GET", "POST"])
def index():
    short_url = None
    error = None
    db = get_db()

    if request.method == "POST":
        raw_url = request.form.get("url", "").strip()
        normalized_url = raw_url
        if normalized_url and "://" not in normalized_url:
            normalized_url = "https://" + normalized_url

        if not valid_url(normalized_url):
            error = "Enter a valid link, like https://example.com/page"
        else:
            row = db.execute(
                "SELECT code FROM urls WHERE original_url = ?",
                (normalized_url,),
            ).fetchone()
            code = row["code"] if row else insert_short_url(db, normalized_url)
            short_url = request.host_url.rstrip("/") + "/" + code

    recent = db.execute(
        "SELECT code, original_url, clicks FROM urls ORDER BY id DESC LIMIT 10"
    ).fetchall()

    return render_template(
        "index.html",
        short_url=short_url,
        error=error,
        recent=recent,
        host=request.host_url.rstrip("/"),
    )


@app.route("/<code>")
def go(code):
    db = get_db()
    row = db.execute(
        "SELECT original_url FROM urls WHERE code = ?",
        (code,),
    ).fetchone()
    if not row:
        abort(404)

    db.execute(
        "UPDATE urls SET clicks = clicks + 1 WHERE code = ?",
        (code,),
    )
    db.commit()
    return redirect(row["original_url"], code=302)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)