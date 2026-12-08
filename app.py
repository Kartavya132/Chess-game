import os
import re
import secrets
import sqlite3
from random import choice, uniform
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

import chess
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_socketio import SocketIO, emit, join_room
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DATABASE_PATH = BASE_DIR / os.environ.get("DATABASE_URL", "instance/chesshub.db")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
LOGIN_ATTEMPTS = defaultdict(deque)

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", secrets.token_urlsafe(48)),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "false").lower()
    == "true",
    MAX_CONTENT_LENGTH=1024 * 1024,
)
# Flask-SocketIO's default permits only same-origin browser connections.
socketio = SocketIO(app, async_mode="threading")


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db():
    if "db" not in g:
        DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(DATABASE_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db():
    schema = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        rating INTEGER NOT NULL DEFAULT 1200,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS challenges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        challenger_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        challenged_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted','declined','cancelled')),
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        white_id INTEGER NOT NULL REFERENCES users(id),
        black_id INTEGER NOT NULL REFERENCES users(id),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','finished')),
        current_fen TEXT NOT NULL,
        result TEXT,
        bot_move_due_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS moves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        ply INTEGER NOT NULL,
        san TEXT NOT NULL,
        uci TEXT NOT NULL,
        fen TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(game_id, ply)
    );
    """
    db().executescript(schema)
    if "bot_move_due_at" not in {column["name"] for column in db().execute("PRAGMA table_info(games)")}:
        db().execute("ALTER TABLE games ADD COLUMN bot_move_due_at TEXT")
    # A non-loginable local opponent lets every new player start immediately.
    db().execute(
        "INSERT OR IGNORE INTO users(username, password_hash, rating, created_at) VALUES (?, ?, ?, ?)",
        ("KnightlyBot", generate_password_hash(secrets.token_urlsafe(32)), 1350, utcnow()),
    )
    db().commit()


with app.app_context():
    init_db()


@app.before_request
def protect_request():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        submitted = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
        if not submitted or not secrets.compare_digest(
            submitted, session["csrf_token"]
        ):
            abort(400, "Invalid or missing form token.")


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://cdn.socket.io; "
        "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "connect-src 'self' ws: wss:; img-src 'self' data:; base-uri 'self'; form-action 'self'"
    )
    return response


@app.context_processor
def inject_globals():
    return {"csrf_token": session.get("csrf_token"), "current_user": current_user()}


def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    return (
        db()
        .execute("SELECT id, username, rating FROM users WHERE id = ?", (user_id,))
        .fetchone()
    )


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def password_is_strong(password):
    return (
        len(password) >= 10
        and any(c.islower() for c in password)
        and any(c.isupper() for c in password)
        and any(c.isdigit() for c in password)
    )


def login_rate_limited():
    key = request.remote_addr or "unknown"
    now = datetime.now().timestamp()
    attempts = LOGIN_ATTEMPTS[key]
    while attempts and attempts[0] < now - 600:
        attempts.popleft()
    if len(attempts) >= 8:
        return True
    attempts.append(now)
    return False


def game_for_user(game_id, user_id):
    return (
        db()
        .execute(
            "SELECT g.*, w.username AS white_name, b.username AS black_name FROM games g "
            "JOIN users w ON w.id=g.white_id JOIN users b ON b.id=g.black_id "
            "WHERE g.id=? AND (? IN (g.white_id, g.black_id))",
            (game_id, user_id),
        )
        .fetchone()
    )


def bot_id():
    return db().execute("SELECT id FROM users WHERE username='KnightlyBot'").fetchone()[0]


def board_for_game(game_id):
    """Rebuild from recorded moves so repetition and draw rules retain history."""
    board = chess.Board()
    moves = db().execute("SELECT uci FROM moves WHERE game_id=? ORDER BY ply", (game_id,)).fetchall()
    for recorded_move in moves:
        board.push_uci(recorded_move["uci"])
    return board


def game_result(board):
    if board.is_checkmate():
        return "finished", "1-0" if board.turn == chess.BLACK else "0-1"
    if (
        board.is_stalemate()
        or board.is_insufficient_material()
        or board.is_seventyfive_moves()
        or board.is_fivefold_repetition()
    ):
        return "finished", "1/2-1/2"
    return "active", None


def store_move(game_id, board, san, uci):
    status, result = game_result(board)
    move_count = db().execute("SELECT COUNT(*) FROM moves WHERE game_id=?", (game_id,)).fetchone()[0]
    db().execute(
        "INSERT INTO moves(game_id,ply,san,uci,fen,created_at) VALUES(?,?,?,?,?,?)",
        (game_id, move_count + 1, san, uci, board.fen(), utcnow()),
    )
    db().execute(
        "UPDATE games SET current_fen=?,status=?,result=?,updated_at=? WHERE id=?",
        (board.fen(), status, result, utcnow(), game_id),
    )
    return status


def choose_bot_move(board):
    """Look one reply ahead so the bot avoids obvious hanging pieces."""
    bot_color = board.turn
    values = {chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 330,
              chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}

    def evaluate():
        if board.is_checkmate():
            return -100000 if board.turn == bot_color else 100000
        score = 0
        for piece_type, value in values.items():
            score += value * (len(board.pieces(piece_type, bot_color)) - len(board.pieces(piece_type, not bot_color)))
        return score

    best_score = -float("inf")
    best_moves = []
    for move in list(board.legal_moves):
        board.push(move)
        if board.is_game_over():
            score = evaluate()
        else:
            score = float("inf")
            for reply in list(board.legal_moves):
                board.push(reply)
                score = min(score, evaluate())
                board.pop()
        board.pop()
        if score > best_score:
            best_score, best_moves = score, [move]
        elif score == best_score:
            best_moves.append(move)
    return choice(best_moves)


def play_bot_turn(game_id):
    game = db().execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if not game or game["status"] != "active":
        return
    board = board_for_game(game_id)
    active_player = game["white_id"] if board.turn == chess.WHITE else game["black_id"]
    if active_player != bot_id():
        return
    move = choose_bot_move(board)
    san = board.san(move)
    board.push(move)
    store_move(game_id, board, san, move.uci())


def schedule_bot_turn(game_id):
    due = datetime.now(timezone.utc) + timedelta(seconds=uniform(1.2, 2.6))
    db().execute(
        "UPDATE games SET bot_move_due_at=? WHERE id=? AND status='active'",
        (due.isoformat(timespec="milliseconds"), game_id),
    )


def advance_due_bot_turn(game_id):
    game = db().execute("SELECT bot_move_due_at FROM games WHERE id=?", (game_id,)).fetchone()
    if not game or not game["bot_move_due_at"] or game["bot_move_due_at"] > datetime.now(timezone.utc).isoformat(timespec="milliseconds"):
        return
    db().execute("BEGIN IMMEDIATE")
    game = db().execute("SELECT status, bot_move_due_at FROM games WHERE id=?", (game_id,)).fetchone()
    if game and game["status"] == "active" and game["bot_move_due_at"] and game["bot_move_due_at"] <= datetime.now(timezone.utc).isoformat(timespec="milliseconds"):
        play_bot_turn(game_id)
        db().execute("UPDATE games SET bot_move_due_at=NULL WHERE id=?", (game_id,))
        db().commit()
        socketio.emit("game_state", serialise_game(game_id), to=f"game-{game_id}")
    else:
        db().rollback()


def serialise_game(game_id):
    game = db().execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    board = board_for_game(game_id)
    moves = (
        db()
        .execute(
            "SELECT ply, san, uci FROM moves WHERE game_id=? ORDER BY ply", (game_id,)
        )
        .fetchall()
    )
    return {
        "fen": game["current_fen"],
        "status": game["status"],
        "result": game["result"],
        "turn": "white" if board.turn == chess.WHITE else "black",
        "in_check": board.is_check(),
        "can_claim_draw": game["status"] == "active" and board.can_claim_draw(),
        "moves": [dict(move) for move in moves],
    }


def board_cells_for_game(record, user_id):
    board = board_for_game(record["id"])
    white_at_bottom = user_id == record["white_id"]
    ranks = range(7, -1, -1) if white_at_bottom else range(8)
    files = range(8) if white_at_bottom else range(7, -1, -1)
    cells = []
    for rank in ranks:
        for file in files:
            square = chess.square(file, rank)
            piece = board.piece_at(square)
            cells.append({
                "square": chess.square_name(square),
                "light": (file + rank) % 2 == 1,
                "glyph": piece.unicode_symbol() if piece else "",
                "piece_color": "white" if piece and piece.color else "black" if piece else "",
                "label": f"{chess.square_name(square)} {chess.COLOR_NAMES[piece.color]} {chess.piece_name(piece.piece_type)}" if piece else f"{chess.square_name(square)} empty",
            })
    return cells


@app.route("/")
def home():
    return (
        redirect(url_for("dashboard"))
        if current_user()
        else render_template("landing.html")
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not USERNAME_RE.fullmatch(username):
            flash(
                "Use 3–24 letters, numbers, or underscores for your username.", "error"
            )
        elif not password_is_strong(password):
            flash(
                "Use at least 10 characters with upper/lowercase letters and a number.",
                "error",
            )
        else:
            try:
                cursor = db().execute(
                    "INSERT INTO users(username, password_hash, created_at) VALUES (?, ?, ?)",
                    (username, generate_password_hash(password), utcnow()),
                )
                db().commit()
                session.clear()
                session["user_id"] = cursor.lastrowid
                session.permanent = True
                flash("Welcome to Knightly!", "success")
                return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError:
                flash("That username is already taken.", "error")
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        if login_rate_limited():
            flash("Too many attempts. Please wait a few minutes.", "error")
        else:
            username = request.form.get("username", "").strip()
            user = (
                db()
                .execute("SELECT * FROM users WHERE username=?", (username,))
                .fetchone()
            )
            if not user or not check_password_hash(
                user["password_hash"], request.form.get("password", "")
            ):
                flash("Incorrect username or password.", "error")
            else:
                session.clear()
                session["user_id"] = user["id"]
                session.permanent = True
                return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="login")


@app.post("/logout")
@login_required
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("home"))


@app.route("/dashboard")
@login_required
def dashboard():
    user = current_user()
    games = (
        db()
        .execute(
            "SELECT g.*, w.username white_name, b.username black_name FROM games g "
            "JOIN users w ON w.id=g.white_id JOIN users b ON b.id=g.black_id "
            "WHERE ? IN (g.white_id,g.black_id) ORDER BY g.updated_at DESC LIMIT 8",
            (user["id"],),
        )
        .fetchall()
    )
    challenges = (
        db()
        .execute(
            "SELECT c.*, u.username challenger_name FROM challenges c JOIN users u ON u.id=c.challenger_id "
            "WHERE c.challenged_id=? AND c.status='pending' ORDER BY c.created_at DESC",
            (user["id"],),
        )
        .fetchall()
    )
    sent_challenges = db().execute(
        "SELECT c.id, u.username AS opponent FROM challenges c JOIN users u ON u.id=c.challenged_id "
        "WHERE c.challenger_id=? AND c.status='pending' ORDER BY c.created_at DESC",
        (user["id"],),
    ).fetchall()
    return render_template("dashboard.html", games=games, challenges=challenges, sent_challenges=sent_challenges)


@app.route("/players")
@login_required
def players():
    term = request.args.get("q", "").strip()
    user = current_user()
    query = "SELECT id,username,rating,created_at FROM users WHERE id != ? AND username != 'KnightlyBot'"
    values = [user["id"]]
    if term:
        query += " AND username LIKE ?"
        values.append(f"%{term}%")
    query += " ORDER BY rating DESC, username LIMIT 40"
    return render_template(
        "players.html", players=db().execute(query, values).fetchall(), term=term
    )


@app.post("/challenge/<int:player_id>")
@login_required
def challenge(player_id):
    user = current_user()
    if (
        player_id == user["id"]
        or player_id == bot_id()
        or not db().execute("SELECT id FROM users WHERE id=?", (player_id,)).fetchone()
    ):
        abort(404)
    existing = (
        db()
        .execute(
            "SELECT id FROM challenges WHERE challenger_id=? AND challenged_id=? AND status='pending'",
            (user["id"], player_id),
        )
        .fetchone()
    )
    if existing:
        flash("Your challenge is already waiting for a response.", "warning")
    else:
        db().execute(
            "INSERT INTO challenges(challenger_id, challenged_id, created_at) VALUES (?, ?, ?)",
            (user["id"], player_id, utcnow()),
        )
        db().commit()
        flash("Challenge sent — good luck!", "success")
    return redirect(url_for("dashboard"))


@app.post("/quick-play")
@login_required
def quick_play():
    user = current_user()
    color = request.form.get("color", "white")
    if color not in {"white", "black"}:
        abort(400)
    white_id, black_id = (user["id"], bot_id()) if color == "white" else (bot_id(), user["id"])
    now = utcnow()
    game = db().execute(
        "INSERT INTO games(white_id,black_id,current_fen,created_at,updated_at) VALUES(?,?,?,?,?)",
        (white_id, black_id, chess.STARTING_FEN, now, now),
    )
    if color == "black":
        schedule_bot_turn(game.lastrowid)
    db().commit()
    return redirect(url_for("game", game_id=game.lastrowid))


@app.post("/challenge/<int:challenge_id>/<action>")
@login_required
def respond_challenge(challenge_id, action):
    if action not in {"accept", "decline"}:
        abort(404)
    user = current_user()
    challenge = (
        db()
        .execute(
            "SELECT * FROM challenges WHERE id=? AND challenged_id=? AND status='pending'",
            (challenge_id, user["id"]),
        )
        .fetchone()
    )
    if not challenge:
        abort(404)
    if action == "decline":
        db().execute(
            "UPDATE challenges SET status='declined' WHERE id=?", (challenge_id,)
        )
        db().commit()
        flash("Challenge declined.", "success")
        return redirect(url_for("dashboard"))
    db().execute("BEGIN IMMEDIATE")
    pending = db().execute("SELECT status FROM challenges WHERE id=?", (challenge_id,)).fetchone()
    if not pending or pending["status"] != "pending":
        db().rollback()
        abort(409)
    now = utcnow()
    # Challenger always gets white, making color assignment transparent and deterministic.
    cursor = db().execute(
        "INSERT INTO games(white_id,black_id,current_fen,created_at,updated_at) VALUES(?,?,?,?,?)",
        (challenge["challenger_id"], user["id"], chess.STARTING_FEN, now, now),
    )
    db().execute("UPDATE challenges SET status='accepted' WHERE id=?", (challenge_id,))
    db().commit()
    return redirect(url_for("game", game_id=cursor.lastrowid))


@app.route("/game/<int:game_id>")
@login_required
def game(game_id):
    record = game_for_user(game_id, current_user()["id"])
    if not record:
        abort(404)
    advance_due_bot_turn(game_id)
    record = game_for_user(game_id, current_user()["id"])
    is_bot_game = bot_id() in (record["white_id"], record["black_id"])
    return render_template(
        "game.html", game=record, game_state=serialise_game(game_id),
        board_cells=board_cells_for_game(record, current_user()["id"]), is_bot_game=is_bot_game,
    )


@app.get("/api/game/<int:game_id>")
@login_required
def game_state_api(game_id):
    if not game_for_user(game_id, current_user()["id"]):
        abort(404)
    advance_due_bot_turn(game_id)
    return jsonify(serialise_game(game_id))


@app.get("/api/game/<int:game_id>/legal")
@login_required
def legal_moves_api(game_id):
    user = current_user()
    record = game_for_user(game_id, user["id"])
    origin = request.args.get("from", "")
    if not record or len(origin) != 2:
        abort(404)
    board = board_for_game(game_id)
    active_player = record["white_id"] if board.turn == chess.WHITE else record["black_id"]
    if record["status"] != "active" or active_player != user["id"]:
        return jsonify({"moves": []})
    try:
        origin_square = chess.parse_square(origin)
    except ValueError:
        return jsonify({"moves": []})
    moves = [move.uci() for move in board.legal_moves if move.from_square == origin_square]
    return jsonify({"moves": moves})


def submit_move(game_id, user_id, uci):
    db().execute("BEGIN IMMEDIATE")
    record = game_for_user(game_id, user_id)
    if not record or record["status"] != "active":
        db().rollback()
        return None, "This game is no longer active."
    board = board_for_game(game_id)
    correct_player = record["white_id"] if board.turn == chess.WHITE else record["black_id"]
    if user_id != correct_player:
        db().rollback()
        return None, "It is not your turn."
    try:
        move = chess.Move.from_uci(uci)
    except ValueError:
        db().rollback()
        return None, "That move is not valid."
    if move not in board.legal_moves:
        db().rollback()
        return None, "That move is not legal."
    san = board.san(move)
    board.push(move)
    status = store_move(game_id, board, san, uci)
    if status == "active" and bot_id() in (record["white_id"], record["black_id"]):
        schedule_bot_turn(game_id)
    db().commit()
    return serialise_game(game_id), None


@app.post("/api/game/<int:game_id>/move")
@login_required
def game_move_api(game_id):
    payload = request.get_json(silent=True) or {}
    state, error = submit_move(game_id, current_user()["id"], str(payload.get("uci", "")))
    if error:
        return jsonify({"error": error}), 422
    socketio.emit("game_state", state, to=f"game-{game_id}")
    return jsonify(state)


@app.post("/game/<int:game_id>/resign")
@login_required
def resign(game_id):
    user = current_user()
    record = game_for_user(game_id, user["id"])
    if not record or record["status"] != "active":
        abort(404)
    result = "0-1" if user["id"] == record["white_id"] else "1-0"
    db().execute(
        "UPDATE games SET status='finished',result=?,updated_at=? WHERE id=?",
        (result, utcnow(), game_id),
    )
    db().commit()
    socketio.emit("game_state", serialise_game(game_id), to=f"game-{game_id}")
    flash("Game resigned. The result has been saved.", "success")
    return redirect(url_for("game", game_id=game_id))


@app.post("/game/<int:game_id>/claim-draw")
@login_required
def claim_draw(game_id):
    record = game_for_user(game_id, current_user()["id"])
    if not record or record["status"] != "active":
        abort(404)
    board = board_for_game(game_id)
    if not board.can_claim_draw():
        flash("A draw cannot be claimed from this position.", "warning")
        return redirect(url_for("game", game_id=game_id))
    db().execute(
        "UPDATE games SET status='finished',result='1/2-1/2',updated_at=? WHERE id=?",
        (utcnow(), game_id),
    )
    db().commit()
    socketio.emit("game_state", serialise_game(game_id), to=f"game-{game_id}")
    flash("Draw claimed. The game has been saved.", "success")
    return redirect(url_for("game", game_id=game_id))


@app.post("/game/<int:game_id>/rematch")
@login_required
def rematch(game_id):
    user = current_user()
    record = game_for_user(game_id, user["id"])
    if not record or record["status"] != "finished" or bot_id() not in (record["white_id"], record["black_id"]):
        abort(404)
    now = utcnow()
    game = db().execute(
        "INSERT INTO games(white_id,black_id,current_fen,created_at,updated_at) VALUES(?,?,?,?,?)",
        (record["white_id"], record["black_id"], chess.STARTING_FEN, now, now),
    )
    if record["white_id"] == bot_id():
        schedule_bot_turn(game.lastrowid)
    db().commit()
    return redirect(url_for("game", game_id=game.lastrowid))


@socketio.on("join_game")
def join_game_event(data):
    user = current_user()
    if not user or not isinstance(data, dict):
        return False
    try:
        game_id = int(data.get("game_id"))
    except (TypeError, ValueError):
        return False
    if not game_for_user(game_id, user["id"]):
        return False
    join_room(f"game-{game_id}")
    emit("game_state", serialise_game(game_id))


@socketio.on("make_move")
def make_move(data):
    user = current_user()
    if not user or not isinstance(data, dict):
        return
    try:
        game_id = int(data.get("game_id"))
        uci = str(data.get("uci", ""))
    except (TypeError, ValueError):
        return
    state, error = submit_move(game_id, user["id"], uci)
    if error:
        emit("move_error", {"message": error})
        return
    socketio.emit("game_state", state, to=f"game-{game_id}")


if __name__ == "__main__":
    socketio.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
