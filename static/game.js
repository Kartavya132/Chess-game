(() => {
  const game = window.KNIGHTLY_GAME;
  const boardElement = document.getElementById('chessboard');
  const moveList = document.getElementById('move-list');
  const status = document.getElementById('game-status');
  const turnNote = document.getElementById('turn-note');
  const connection = document.getElementById('connection');
  const glyphs = {p:'♟', n:'♞', b:'♝', r:'♜', q:'♛', k:'♚', P:'♙', N:'♘', B:'♗', R:'♖', Q:'♕', K:'♔'};
  let state = game.state, selected = null, movePending = false;
  const socket = io({transports:['websocket','polling']});
  const files = ['a','b','c','d','e','f','g','h'];
  const parseFen = fen => {
    const rows = fen.split(' ')[0].split('/'); const pieces = {};
    rows.forEach((row, rankIndex) => { let file = 0; for (const token of row) { if (/\d/.test(token)) file += Number(token); else { pieces[files[file] + (8-rankIndex)] = token; file++; } }});
    return pieces;
  };
  const sideToMove = () => state.fen.split(' ')[1] === 'w' ? 'white' : 'black';
  const myColor = game.myId === game.whiteId ? 'white' : 'black';
  const legalTargets = from => { // The server remains authoritative; this only gives a light local cue.
    const piece = parseFen(state.fen)[from]; if (!piece) return [];
    return [];
  };
  function drawBoard() {
    const pieces = parseFen(state.fen); boardElement.innerHTML = '';
    const lastMove = state.moves.length ? state.moves[state.moves.length - 1].uci : '';
    const ranks = myColor === 'white' ? [8,7,6,5,4,3,2,1] : [1,2,3,4,5,6,7,8];
    const viewFiles = myColor === 'white' ? files : [...files].reverse();
    ranks.forEach(rank => viewFiles.forEach((file, idx) => {
      const square = file + rank, piece = pieces[square], button = document.createElement('button');
      button.className = `square ${((files.indexOf(file) + rank) % 2 ? 'dark' : 'light')}`;
      button.dataset.square = square; button.setAttribute('aria-label', square + (piece ? ' ' + piece : ' empty'));
      if (piece) { button.textContent = glyphs[piece]; button.classList.add(piece === piece.toUpperCase() ? 'white-piece' : 'black-piece'); }
      if (selected === square) button.classList.add('selected');
      if (lastMove && (lastMove.slice(0,2) === square || lastMove.slice(2,4) === square)) button.classList.add('last-move');
      button.addEventListener('click', () => clickSquare(square)); boardElement.appendChild(button);
    }));
    drawMoves(); updateStatus();
  }
  function clickSquare(square) {
    if (movePending || state.status !== 'active' || sideToMove() !== myColor) return;
    const pieces = parseFen(state.fen), piece = pieces[square];
    if (!selected) { if (piece && ((myColor === 'white') === (piece === piece.toUpperCase()))) { selected = square; drawBoard(); } return; }
    if (selected === square) { selected = null; drawBoard(); return; }
    let uci = selected + square;
    const original = pieces[selected];
    if (original && original.toLowerCase() === 'p' && (square.endsWith('8') || square.endsWith('1'))) uci += 'q';
    selected = null; movePending = true; status.textContent = 'Move sent'; turnNote.textContent = 'Updating the board…'; socket.emit('make_move', {game_id: game.id, uci});
  }
  function drawMoves() {
    moveList.innerHTML = '';
    for (let index = 0; index < state.moves.length; index += 2) {
      const number = document.createElement('span'); number.className = 'move-num'; number.textContent = `${Math.floor(index/2)+1}.`;
      const white = document.createElement('span'); white.className = 'move'; white.textContent = state.moves[index]?.san || '';
      const black = document.createElement('span'); black.className = 'move'; black.textContent = state.moves[index+1]?.san || '';
      moveList.append(number, white, black);
    }
    moveList.scrollTop = moveList.scrollHeight;
  }
  function updateStatus() {
    if (state.status === 'finished') { status.textContent = `Game complete · ${state.result}`; turnNote.textContent = 'The result has been saved to your game history.'; return; }
    const turn = sideToMove(), isMine = turn === myColor;
    status.textContent = isMine ? 'Your move' : 'Opponent thinking';
    turnNote.textContent = isMine ? 'Choose a piece, then its destination.' : (game.isBotGame ? 'KnightlyBot is responding.' : `Waiting for ${turn === 'white' ? game.whiteName : game.blackName}.`);
  }
  socket.on('connect', () => { connection.textContent = '● Live'; socket.emit('join_game', {game_id: game.id}); });
  socket.on('disconnect', () => { connection.textContent = '● Reconnecting'; });
  socket.on('game_state', next => { state = next; selected = null; movePending = false; drawBoard(); });
  socket.on('move_error', data => { selected = null; movePending = false; drawBoard(); turnNote.textContent = data.message; });
  drawBoard();
})();
