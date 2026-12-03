(() => {
  const boardElement = document.getElementById('chessboard');
  if (!boardElement) return;
  const game = JSON.parse(boardElement.dataset.game);
  const moveList = document.getElementById('move-list');
  const status = document.getElementById('game-status');
  const turnNote = document.getElementById('turn-note');
  const connection = document.getElementById('connection');
  const drawButton = document.getElementById('claim-draw');
  const dialog = document.getElementById('promotion-dialog');
  const activeControls = document.getElementById('active-controls');
  const finishedControls = document.getElementById('finished-controls');
  const files = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
  const glyphs = {p:'\u265F', n:'\u265E', b:'\u265D', r:'\u265C', q:'\u265B', k:'\u265A', P:'\u2659', N:'\u2658', B:'\u2657', R:'\u2656', Q:'\u2655', K:'\u2654'};
  let state = game.state;
  let selected = null;
  let legalMoves = [];
  let pending = false;
  let promotionDestination = null;

  const endpoint = `/api/game/${game.id}`;
  const myColor = game.myId === game.whiteId ? 'white' : 'black';
  const isOwnPiece = piece => piece && (piece === piece.toUpperCase()) === (myColor === 'white');

  function parseFen(fen) {
    const pieces = {};
    fen.split(' ')[0].split('/').forEach((row, rowIndex) => {
      let fileIndex = 0;
      for (const symbol of row) {
        if (/\d/.test(symbol)) fileIndex += Number(symbol);
        else { pieces[files[fileIndex] + (8 - rowIndex)] = symbol; fileIndex += 1; }
      }
    });
    return pieces;
  }

  function showMessage(title, message) {
    status.textContent = title;
    turnNote.textContent = message;
  }

  function renderBoard() {
    const pieces = parseFen(state.fen);
    const lastMove = state.moves.length ? state.moves[state.moves.length - 1].uci : '';
    const ranks = myColor === 'white' ? [8,7,6,5,4,3,2,1] : [1,2,3,4,5,6,7,8];
    const viewFiles = myColor === 'white' ? files : [...files].reverse();
    const legalDestinations = legalMoves.map(move => move.slice(2, 4));
    boardElement.replaceChildren();
    ranks.forEach(rank => viewFiles.forEach(file => {
      const square = file + rank;
      const piece = pieces[square];
      const squareButton = document.createElement('button');
      const isLight = (files.indexOf(file) + rank) % 2 === 0;
      squareButton.type = 'button';
      squareButton.className = `board-square ${isLight ? 'square-light' : 'square-dark'}`;
      squareButton.setAttribute('aria-label', `${square}${piece ? ` ${piece}` : ' empty'}`);
      if (piece) {
        const pieceElement = document.createElement('span');
        pieceElement.className = 'piece';
        pieceElement.textContent = glyphs[piece];
        squareButton.appendChild(pieceElement);
        squareButton.classList.add(piece === piece.toUpperCase() ? 'white-piece' : 'black-piece');
      }
      if ((myColor === 'white' ? rank === 1 : rank === 8) || (myColor === 'white' ? file === 'a' : file === 'h')) {
        const coordinate = document.createElement('span');
        coordinate.className = 'coordinate';
        coordinate.textContent = (myColor === 'white' ? rank === 1 : rank === 8) ? file : rank;
        squareButton.appendChild(coordinate);
      }
      if (square === selected) squareButton.classList.add('selected-square');
      if (legalDestinations.includes(square)) squareButton.classList.add('legal-square');
      if (lastMove && (lastMove.slice(0, 2) === square || lastMove.slice(2, 4) === square)) squareButton.classList.add('last-square');
      if (state.in_check && piece && piece.toLowerCase() === 'k' && (state.turn === 'white') === (piece === piece.toUpperCase())) squareButton.classList.add('checked-king');
      squareButton.disabled = pending || state.status !== 'active';
      squareButton.addEventListener('click', () => selectSquare(square));
      boardElement.appendChild(squareButton);
    }));
  }

  function renderMoves() {
    moveList.replaceChildren();
    if (!state.moves.length) {
      const empty = document.createElement('p');
      empty.className = 'moves-empty';
      empty.textContent = 'Moves will appear here as you play.';
      moveList.appendChild(empty);
      return;
    }
    for (let index = 0; index < state.moves.length; index += 2) {
      const row = document.createElement('div'); row.className = 'move-row';
      row.innerHTML = `<span>${Math.floor(index / 2) + 1}.</span><b>${state.moves[index]?.san || ''}</b><b>${state.moves[index + 1]?.san || ''}</b>`;
      moveList.appendChild(row);
    }
    moveList.scrollTop = moveList.scrollHeight;
  }

  function renderStatus() {
    if (drawButton) drawButton.disabled = !state.can_claim_draw;
    activeControls.hidden = state.status !== 'active';
    if (finishedControls) finishedControls.hidden = state.status === 'active';
    if (state.status === 'finished') {
      const outcome = state.result === '1/2-1/2' ? 'Draw' : (state.result === '1-0' ? 'White wins' : 'Black wins');
      showMessage(outcome, `Game complete · ${state.result}`);
      return;
    }
    const mine = state.turn === myColor;
    if (mine) showMessage(state.in_check ? 'Your king is in check' : 'Your move', state.in_check ? 'Play a legal move to get out of check.' : 'Choose a piece to see its legal moves.');
    else showMessage(game.isBotGame ? 'KnightlyBot is moving' : 'Opponent’s move', game.isBotGame ? 'The board will update immediately.' : 'This game refreshes automatically.');
  }

  function render() { renderBoard(); renderMoves(); renderStatus(); }

  async function loadLegalMoves(square) {
    try {
      const response = await fetch(`${endpoint}/legal?from=${encodeURIComponent(square)}`, {credentials: 'same-origin'});
      const payload = await response.json();
      if (selected === square) { legalMoves = payload.moves || []; renderBoard(); }
    } catch { showMessage('Connection problem', 'Could not load legal moves. Try again.'); }
  }

  function selectSquare(square) {
    if (pending || state.status !== 'active' || state.turn !== myColor) return;
    const pieces = parseFen(state.fen);
    if (!selected) {
      if (!isOwnPiece(pieces[square])) return;
      selected = square; legalMoves = []; renderBoard(); loadLegalMoves(square); return;
    }
    if (square === selected) { selected = null; legalMoves = []; renderBoard(); return; }
    if (isOwnPiece(pieces[square])) { selected = square; legalMoves = []; renderBoard(); loadLegalMoves(square); return; }
    const choices = legalMoves.filter(move => move.slice(2, 4) === square);
    if (!choices.length) { selected = null; legalMoves = []; renderBoard(); return; }
    if (choices.length > 1) { promotionDestination = square; dialog.hidden = false; return; }
    submitMove(choices[0]);
  }

  async function submitMove(uci) {
    pending = true; selected = null; legalMoves = []; renderBoard(); showMessage('Making move', 'Checking the move with the server…');
    try {
      const response = await fetch(`${endpoint}/move`, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': game.csrf}, body: JSON.stringify({uci})});
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'The move could not be played.');
      state = payload; connection.textContent = 'Live';
    } catch (error) {
      pending = false; render(); showMessage('Move not played', error.message); return;
    }
    pending = false; render();
  }

  async function refreshGame() {
    if (document.hidden || pending || state.status === 'finished') return;
    try {
      const response = await fetch(endpoint, {credentials: 'same-origin', cache: 'no-store'});
      if (!response.ok) return;
      const next = await response.json();
      connection.textContent = 'Live';
      if (next.fen !== state.fen || next.status !== state.status || next.moves.length !== state.moves.length) {
        state = next; selected = null; legalMoves = []; dialog.hidden = true; render();
      }
    } catch { connection.textContent = 'Reconnecting'; }
  }

  document.querySelectorAll('[data-piece]').forEach(button => button.addEventListener('click', () => {
    if (!promotionDestination || !selected) return;
    const uci = selected + promotionDestination + button.dataset.piece;
    dialog.hidden = true; promotionDestination = null; submitMove(uci);
  }));
  document.getElementById('cancel-promotion').addEventListener('click', () => { dialog.hidden = true; promotionDestination = null; });
  render();
  window.setInterval(refreshGame, 1600);
})();
