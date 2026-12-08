# Knightly Chess

A security-focused starter for a real-time online chess club. Players create accounts, choose instant **Quick play** against KnightlyBot or challenge a person, and play server-validated games. SQLite stores users, games, and full move histories; Flask-SocketIO broadcasts board changes to both players.

Choose White or Black for an instant bot game. KnightlyBot pauses briefly before each move; the pending reply is stored so reloading the page does not skip or lose it. For a player match, search for their username and send a challenge; they accept from the lobby, and the game appears in both players' game lists. The board shows legal destinations and supports promotion, castling, en passant, checkmate, stalemate, automatic and claimable draws, resigning, and bot rematches.

## Run locally

1. Create and activate a virtual environment.
2. Install packages: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env`, then set a long, random `SECRET_KEY`.
4. Start the app: `python app.py`
5. Visit `http://127.0.0.1:5000` in two different browser profiles to play against yourself.

## Security notes

- Passwords use Werkzeug's salted password hashing; they are never stored in plain text.
- POST forms use a session-bound CSRF token, cookies are HTTP-only and SameSite=Lax, and common protective response headers are set.
- Chess moves are validated on the server with `python-chess`; browser input never decides legality or turn order.
- Login requests have a small in-memory rate limit. Replace it with Redis or a gateway limit before running multiple app workers.
- For deployment, set `SECRET_KEY`, `SESSION_COOKIE_SECURE=true`, use HTTPS behind a reverse proxy, run a WebSocket-capable production worker, and migrate from SQLite to PostgreSQL. Add email verification, password resets, account lockouts, audit logs, and a shared rate-limit store before public launch.
