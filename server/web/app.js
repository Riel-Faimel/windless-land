(() => {
  'use strict';

  const BOARD = 15;
  const SIDES = ['black', 'white'];
  const STORAGE_NAME = 'gomoku.name';
  const STORAGE_RECENT = 'gomoku.rooms';
  const tokenKey = (code) => `gomoku.token.${code}`;
  const sideKey = (code) => `gomoku.side.${code}`;

  const $ = (id) => document.getElementById(id);

  const elements = {
    landing: $('landing'),
    game: $('game'),
    brandLink: $('brand-link'),
    connection: $('connection'),
    connectionText: $('connection-text'),
    createForm: $('create-form'),
    createName: $('create-name'),
    createSide: $('create-side'),
    createError: $('create-error'),
    joinForm: $('join-form'),
    joinCode: $('join-code'),
    joinName: $('join-name'),
    joinError: $('join-error'),
    joinHint: $('join-hint'),
    watchBtn: $('watch-btn'),
    roomCode: $('room-code'),
    myBadge: $('my-badge'),
    copyLink: $('copy-link'),
    statusBanner: $('status-banner'),
    statusText: $('status-text'),
    statusSub: $('status-sub'),
    boardShell: $('board-shell'),
    board: $('board'),
    boardEmpty: $('board-empty'),
    boardTip: $('board-tip'),
    moveForm: $('move-form'),
    moveX: $('move-x'),
    moveY: $('move-y'),
    moveSubmit: $('move-submit'),
    boardA11y: $('board-a11y'),
    liveStatus: $('live-status'),
    recent: $('recent'),
    recentList: $('recent-list'),
    players: $('players'),
    gameMeta: $('game-meta'),
    resignBtn: $('resign-btn'),
    rematchBtn: $('rematch-btn'),
    chatCount: $('chat-count'),
    chatLog: $('chat-log'),
    chatForm: $('chat-form'),
    chatInput: $('chat-input'),
    chatNote: $('chat-note'),
    moveCount: $('move-count'),
    moveList: $('move-list'),
    leaveBtn: $('leave-btn'),
    toast: $('toast'),
  };

  const boardCtx = elements.board.getContext('2d');

  const state = {
    view: null,
    code: '',
    mySide: '',
    token: '',
    stream: null,
    busy: false,
    movePending: false,
    actionPending: false,
    chatPending: false,
    hover: null,
    pendingCell: null,
    lastPointerType: 'mouse',
    announcedVersion: 0,
    chatLastId: 0,
    drawScheduled: false,
    toastTimer: 0,
  };

  // ---------------------------------------------------------------- helpers

  function readStorage(key) {
    try {
      return localStorage.getItem(key) || '';
    } catch (error) {
      return '';
    }
  }

  function writeStorage(key, value) {
    try {
      if (value) localStorage.setItem(key, value);
      else localStorage.removeItem(key);
    } catch (error) {
      // Storage can be unavailable in private browsing; gameplay still works.
    }
  }

  function rememberName(name) {
    const clean = String(name || '').trim();
    if (!clean) return;
    writeStorage(STORAGE_NAME, clean);
    elements.createName.value = clean;
    elements.joinName.value = clean;
  }

  function readRecentRooms() {
    try {
      const parsed = JSON.parse(readStorage(STORAGE_RECENT) || '[]');
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter((entry) => entry && typeof entry.code === 'string' && /^[A-Z0-9]{6}$/.test(entry.code))
        .map((entry) => ({ code: entry.code, at: Number(entry.at) || 0 }));
    } catch (error) {
      return [];
    }
  }

  function writeRecentRooms(entries) {
    writeStorage(STORAGE_RECENT, JSON.stringify(entries.slice(0, 10)));
  }

  function rememberRoom(code) {
    const room = String(code || '').toUpperCase();
    if (!/^[A-Z0-9]{6}$/.test(room)) return;
    const entries = readRecentRooms().filter((entry) => entry.code !== room);
    entries.unshift({ code: room, at: Date.now() });
    writeRecentRooms(entries);
  }

  function forgetRoom(code) {
    writeRecentRooms(readRecentRooms().filter((entry) => entry.code !== code));
  }

  function stampText(ms) {
    try {
      const date = new Date(ms);
      if (Number.isNaN(date.getTime())) return '';
      const now = new Date();
      const sameDay = date.getFullYear() === now.getFullYear()
        && date.getMonth() === now.getMonth()
        && date.getDate() === now.getDate();
      return sameDay
        ? date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
        : date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' });
    } catch (error) {
      return '';
    }
  }

  function notationOf(cell) {
    return `${String.fromCharCode(65 + cell.x)}${cell.y + 1}`;
  }

  function setError(element, message) {
    element.textContent = message || '';
    element.hidden = !message;
  }

  function setHint(element, message) {
    element.textContent = message || '';
    element.hidden = !message;
  }

  function showToast(message) {
    window.clearTimeout(state.toastTimer);
    elements.toast.textContent = message;
    elements.toast.hidden = false;
    state.toastTimer = window.setTimeout(() => {
      elements.toast.hidden = true;
    }, 2800);
  }

  function showConnection(online, text) {
    elements.connection.hidden = false;
    elements.connection.classList.toggle('offline', !online);
    elements.connectionText.textContent = text;
  }

  function hideConnection() {
    elements.connection.hidden = true;
  }

  async function api(path, options = {}) {
    const { method = 'GET', body, token } = options;
    const headers = {};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (token) headers.Authorization = `Bearer ${token}`;
    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: 'no-store',
      });
    } catch (error) {
      const networkError = new Error('无法连接游戏服务器，请确认服务仍在运行。');
      networkError.status = 0;
      networkError.code = 'NETWORK';
      throw networkError;
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }
    if (!response.ok) {
      const info = payload && payload.error ? payload.error : {};
      const requestError = new Error(info.message || `请求失败（${response.status}）`);
      requestError.status = response.status;
      requestError.code = info.code || 'HTTP_ERROR';
      throw requestError;
    }
    return payload;
  }

  function sideLabel(side) {
    if (side === 'black') return '黑方';
    if (side === 'white') return '白方';
    return '—';
  }

  function sideShort(side) {
    if (side === 'black') return '黑';
    if (side === 'white') return '白';
    return '—';
  }

  function playerOn(view, side) {
    return view.players.find((player) => player.side === side) || null;
  }

  function playerName(view, side) {
    const player = playerOn(view, side);
    if (player) return player.name;
    if (side === 'black') return '黑方';
    if (side === 'white') return '白方';
    return '—';
  }

  function timeText(ms) {
    try {
      return new Date(ms).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    } catch (error) {
      return '';
    }
  }

  function urlRoomCode() {
    try {
      return (new URLSearchParams(window.location.search).get('room') || '').trim().toUpperCase();
    } catch (error) {
      return '';
    }
  }

  function replaceUrl(code) {
    const path = window.location.pathname === '/index.html' ? '/' : window.location.pathname;
    const url = code ? `${path}?room=${encodeURIComponent(code)}` : path;
    try {
      window.history.replaceState(null, '', url);
    } catch (error) {
      // History replacement is optional.
    }
  }

  // ---------------------------------------------------------------- board rendering

  const SIDE_VALUE = { black: 1, white: 2 };

  function boardPalette() {
    const dark = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-color-scheme: dark)').matches;
    if (dark) {
      return {
        bgTop: '#7d5f3c',
        bgBottom: '#4f3922',
        line: 'rgba(28, 18, 8, 0.72)',
        label: 'rgba(255, 240, 215, 0.62)',
        star: 'rgba(25, 15, 5, 0.75)',
        blackHi: '#8a8a8a',
        blackMid: '#343434',
        blackLo: '#050505',
        whiteHi: '#ffffff',
        whiteMid: '#f5f1e8',
        whiteLo: '#c9c0b0',
      };
    }
    return {
      bgTop: '#e2b97b',
      bgBottom: '#bf8b52',
      line: 'rgba(84, 54, 22, 0.6)',
      label: 'rgba(70, 44, 16, 0.62)',
      star: 'rgba(70, 44, 16, 0.8)',
      blackHi: '#8a8a8a',
      blackMid: '#343434',
      blackLo: '#080808',
      whiteHi: '#ffffff',
      whiteMid: '#f5f1e8',
      whiteLo: '#cfc7b8',
    };
  }

  function geometry(size) {
    const pad = size * 0.07;
    const cell = (size - pad * 2) / (BOARD - 1);
    return { pad, cell };
  }

  function roundRectPath(g, x, y, width, height, radius) {
    const r = Math.min(radius, width / 2, height / 2);
    g.beginPath();
    g.moveTo(x + r, y);
    g.lineTo(x + width - r, y);
    g.quadraticCurveTo(x + width, y, x + width, y + r);
    g.lineTo(x + width, y + height - r);
    g.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
    g.lineTo(x + r, y + height);
    g.quadraticCurveTo(x, y + height, x, y + height - r);
    g.lineTo(x, y + r);
    g.quadraticCurveTo(x, y, x + r, y);
    g.closePath();
  }

  function drawStone(g, cx, cy, cell, side, pal, highlight) {
    const radius = cell * 0.44;
    g.save();
    g.beginPath();
    g.arc(cx + radius * 0.08, cy + radius * 0.12, radius, 0, Math.PI * 2);
    g.fillStyle = 'rgba(0, 0, 0, 0.26)';
    g.fill();

    const gradient = g.createRadialGradient(
      cx - radius * 0.35,
      cy - radius * 0.4,
      radius * 0.1,
      cx,
      cy,
      radius * 1.15,
    );
    if (side === 'black') {
      gradient.addColorStop(0, pal.blackHi);
      gradient.addColorStop(0.5, pal.blackMid);
      gradient.addColorStop(1, pal.blackLo);
    } else {
      gradient.addColorStop(0, pal.whiteHi);
      gradient.addColorStop(0.68, pal.whiteMid);
      gradient.addColorStop(1, pal.whiteLo);
    }
    g.beginPath();
    g.arc(cx, cy, radius, 0, Math.PI * 2);
    g.fillStyle = gradient;
    g.fill();
    g.lineWidth = Math.max(0.6, cell * 0.025);
    g.strokeStyle = side === 'black' ? 'rgba(0, 0, 0, 0.55)' : 'rgba(80, 60, 35, 0.28)';
    g.stroke();

    if (highlight) {
      g.beginPath();
      g.arc(cx, cy, radius * 0.55, 0, Math.PI * 2);
      g.strokeStyle = 'rgba(255, 235, 170, 0.95)';
      g.lineWidth = Math.max(1.5, cell * 0.07);
      g.stroke();
    }
    g.restore();
  }

  function winningCells(view) {
    const cells = new Set();
    if (!view || view.status !== 'finished' || view.endReason !== 'five' || !view.lastMove) {
      return cells;
    }
    const value = SIDE_VALUE[view.lastMove.side];
    const origin = { x: view.lastMove.x, y: view.lastMove.y };
    const directions = [[1, 0], [0, 1], [1, 1], [1, -1]];
    for (const [dx, dy] of directions) {
      const line = [[origin.x, origin.y]];
      for (const sign of [-1, 1]) {
        let x = origin.x + sign * dx;
        let y = origin.y + sign * dy;
        while (x >= 0 && x < BOARD && y >= 0 && y < BOARD && view.board[y][x] === value) {
          line.push([x, y]);
          x += sign * dx;
          y += sign * dy;
        }
      }
      if (line.length >= 5) {
        for (const [x, y] of line) cells.add(`${x},${y}`);
        break;
      }
    }
    return cells;
  }

  function boardInteractive() {
    const view = state.view;
    return Boolean(
      view
      && state.mySide
      && !state.movePending
      && view.status === 'playing'
      && view.turn === state.mySide,
    );
  }

  function cellIsPlayable(cell) {
    const view = state.view;
    return Boolean(
      cell
      && view
      && boardInteractive()
      && view.board[cell.y]
      && view.board[cell.y][cell.x] === 0,
    );
  }

  function drawBoard() {
    if (!boardCtx) return;
    const view = state.view;
    const rect = elements.board.getBoundingClientRect();
    const size = Math.min(rect.width, rect.height);
    if (!view || size < 1) return;

    const dpr = window.devicePixelRatio || 1;
    const pixelSize = Math.max(1, Math.round(size * dpr));
    if (elements.board.width !== pixelSize || elements.board.height !== pixelSize) {
      elements.board.width = pixelSize;
      elements.board.height = pixelSize;
    }

    const g = boardCtx;
    const pal = boardPalette();
    const { pad, cell } = geometry(size);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, size, size);

    g.save();
    roundRectPath(g, 0, 0, size, size, size * 0.035);
    g.clip();
    const background = g.createLinearGradient(0, 0, size, size);
    background.addColorStop(0, pal.bgTop);
    background.addColorStop(1, pal.bgBottom);
    g.fillStyle = background;
    g.fillRect(0, 0, size, size);

    for (let i = 0; i < 9; i += 1) {
      const y = size * (0.08 + i * 0.105);
      g.beginPath();
      g.moveTo(-size * 0.05, y);
      g.bezierCurveTo(size * 0.25, y - size * 0.03, size * 0.55, y + size * 0.035, size * 1.05, y - size * 0.01);
      g.strokeStyle = i % 2 === 0 ? 'rgba(86, 52, 18, 0.055)' : 'rgba(255, 244, 220, 0.05)';
      g.lineWidth = Math.max(1, size * 0.004);
      g.stroke();
    }
    g.restore();

    g.strokeStyle = pal.line;
    g.lineWidth = Math.max(0.8, size * 0.0016);
    for (let i = 0; i < BOARD; i += 1) {
      const p = pad + i * cell;
      g.beginPath();
      g.moveTo(pad, p);
      g.lineTo(size - pad, p);
      g.stroke();
      g.beginPath();
      g.moveTo(p, pad);
      g.lineTo(p, size - pad);
      g.stroke();
    }

    const stars = [[3, 3], [11, 3], [7, 7], [3, 11], [11, 11]];
    g.fillStyle = pal.star;
    for (const [sx, sy] of stars) {
      g.beginPath();
      g.arc(pad + sx * cell, pad + sy * cell, Math.max(1.6, cell * 0.075), 0, Math.PI * 2);
      g.fill();
    }

    const labelSize = Math.max(9, Math.min(13, cell * 0.34));
    const labelFont = window.getComputedStyle(document.body).fontFamily || 'sans-serif';
    g.fillStyle = pal.label;
    g.font = `600 ${labelSize}px ${labelFont}`;
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    for (let i = 0; i < BOARD; i += 1) {
      g.fillText(String.fromCharCode(65 + i), pad + i * cell, pad * 0.42);
      g.fillText(String(i + 1), pad * 0.42, pad + i * cell);
    }

    const winCells = winningCells(view);
    for (let y = 0; y < BOARD; y += 1) {
      for (let x = 0; x < BOARD; x += 1) {
        const value = view.board[y][x];
        if (!value) continue;
        drawStone(
          g,
          pad + x * cell,
          pad + y * cell,
          cell,
          value === 1 ? 'black' : 'white',
          pal,
          winCells.has(`${x},${y}`),
        );
      }
    }

    if (view.lastMove) {
      const value = view.board[view.lastMove.y][view.lastMove.x];
      if (value) {
        g.beginPath();
        g.arc(
          pad + view.lastMove.x * cell,
          pad + view.lastMove.y * cell,
          Math.max(1.8, cell * 0.075),
          0,
          Math.PI * 2,
        );
        g.fillStyle = value === 1 ? 'rgba(255, 255, 255, 0.9)' : 'rgba(40, 28, 16, 0.85)';
        g.fill();
      }
    }

    if (cellIsPlayable(state.pendingCell) && state.mySide) {
      g.save();
      g.globalAlpha = 0.58;
      drawStone(
        g,
        pad + state.pendingCell.x * cell,
        pad + state.pendingCell.y * cell,
        cell,
        state.mySide,
        pal,
        true,
      );
      g.restore();
    } else if (cellIsPlayable(state.hover) && state.mySide) {
      g.save();
      g.globalAlpha = 0.42;
      drawStone(
        g,
        pad + state.hover.x * cell,
        pad + state.hover.y * cell,
        cell,
        state.mySide,
        pal,
        false,
      );
      g.restore();
    }
  }

  function requestDraw() {
    if (state.drawScheduled) return;
    state.drawScheduled = true;
    window.requestAnimationFrame(() => {
      state.drawScheduled = false;
      drawBoard();
    });
  }

  function cellFromPointer(event) {
    const rect = elements.board.getBoundingClientRect();
    const size = Math.min(rect.width, rect.height);
    if (size < 1) return null;
    const { pad, cell } = geometry(size);
    const x = Math.round((event.clientX - rect.left - pad) / cell);
    const y = Math.round((event.clientY - rect.top - pad) / cell);
    if (x < 0 || x >= BOARD || y < 0 || y >= BOARD) return null;
    return { x, y };
  }

  function sameCell(a, b) {
    if (!a && !b) return true;
    if (!a || !b) return false;
    return a.x === b.x && a.y === b.y;
  }

  // ---------------------------------------------------------------- rendering

  function statusInfo(view) {
    const mine = state.mySide;
    if (view.status === 'waiting') {
      return {
        text: '等待对手入座',
        sub: '把邀请链接发给朋友，或让 AI 加入这个房间。',
        variant: '',
      };
    }
    if (view.status === 'playing') {
      if (!mine) {
        return { text: `${sideLabel(view.turn)}行棋中`, sub: '你正在观战', variant: '' };
      }
      if (view.turn === mine) {
        return { text: '轮到你落子', sub: `你执${sideShort(mine)}`, variant: 'active' };
      }
      return {
        text: '等待对手落子',
        sub: `${sideLabel(view.turn)} · ${playerName(view, view.turn)}`,
        variant: '',
      };
    }
    let text;
    let sub = '';
    if (view.endReason === 'resign') sub = '认负';
    else if (view.endReason === 'five') sub = '五子连珠';
    else if (view.endReason === 'full') sub = '棋盘已满';
    if (view.winner === 'draw') text = '和棋';
    else if (!mine) text = `${playerName(view, view.winner)} 获胜`;
    else if (view.winner === mine) text = '你赢了';
    else text = '对手获胜';
    return { text, sub, variant: 'finished' };
  }

  function renderBoardTip(view) {
    let tip = '';
    if (!view) tip = '';
    else if (!state.mySide) tip = view.status === 'finished' ? '观战结束' : '正在观战';
    else if (view.status === 'waiting') tip = '对局尚未开始';
    else if (view.status === 'playing') {
      if (state.movePending) tip = '落子中…';
      else if (view.turn === state.mySide) {
        tip = state.pendingCell
          ? `再点一次确认落子：${notationOf(state.pendingCell)}`
          : '点击交叉点落子；触屏会先预览，再点一次确认';
      } else tip = '等待对手落子…';
    } else tip = '点击「再来一局」继续对弈';
    elements.boardTip.textContent = tip;
  }

  function renderPlayers(view) {
    const fragment = document.createDocumentFragment();
    for (const side of SIDES) {
      const player = playerOn(view, side);
      const row = document.createElement('div');
      row.className = 'player';
      if (!player) row.classList.add('empty');
      if (view.status === 'playing' && view.turn === side) row.classList.add('turn');

      const stone = document.createElement('span');
      stone.className = `stone ${side}`;
      stone.setAttribute('aria-hidden', 'true');

      const who = document.createElement('div');
      who.className = 'who';
      const name = document.createElement('strong');
      name.textContent = player ? player.name : '等待加入…';
      const sub = document.createElement('small');
      let subText = side === 'black' ? '执黑 · 先手' : '执白 · 后手';
      if (player && state.mySide === side) subText += ' · 你';
      sub.textContent = subText;
      who.append(name, sub);
      row.append(stone, who);

      if (player) {
        const tag = document.createElement('span');
        tag.className = `tag${player.kind === 'ai' ? ' ai' : ''}`;
        tag.textContent = player.kind === 'ai' ? 'AI' : '人类';
        row.append(tag);
      }
      fragment.append(row);
    }
    elements.players.replaceChildren(fragment);
  }

  function renderMeta(view) {
    const rows = [
      ['状态', view.status === 'waiting' ? '等待入座' : view.status === 'playing' ? '对弈中' : '已结束'],
      ['行棋', view.status === 'playing' ? `${sideLabel(view.turn)} · ${playerName(view, view.turn)}` : '—'],
      ['最后一手', view.lastMove ? `${view.lastMove.notation}（${sideShort(view.lastMove.side)}）` : '—'],
      ['手数', String(view.moves.length)],
      ['结果', view.status === 'finished' ? (view.winner === 'draw' ? '和棋' : `${sideLabel(view.winner)}胜`) : '—'],
      ['你的身份', state.mySide ? `执${sideShort(state.mySide)}` : '观战'],
    ];
    const fragment = document.createDocumentFragment();
    for (const [label, value] of rows) {
      const dt = document.createElement('dt');
      dt.textContent = label;
      const dd = document.createElement('dd');
      dd.textContent = value;
      fragment.append(dt, dd);
    }
    elements.gameMeta.replaceChildren(fragment);
  }

  function chatLineElement(message) {
    const line = document.createElement('div');
    line.className = `chat-line${message.side === state.mySide ? ' mine' : ''}`;
    const meta = document.createElement('div');
    meta.className = 'chat-meta';
    meta.textContent = `${message.playerName}${message.kind === 'ai' ? ' · AI' : ''} · ${timeText(message.time)}`;
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    bubble.textContent = message.text;
    line.append(meta, bubble);
    return line;
  }

  function chatEmptyElement() {
    const empty = document.createElement('p');
    empty.className = 'chat-empty';
    empty.textContent = '还没有人说话。';
    return empty;
  }

  function renderChat(view) {
    const log = elements.chatLog;
    const chat = view.chat;
    const lastId = chat.length ? chat[chat.length - 1].id : 0;

    if (lastId === state.chatLastId) {
      if (chat.length === 0 && !log.querySelector('.chat-empty')) {
        log.replaceChildren(chatEmptyElement());
      }
      return;
    }

    const boundary = state.chatLastId;
    const newMessages = boundary === 0 ? chat : chat.filter((message) => message.id > boundary);

    if (boundary !== 0 && newMessages.length === 0) {
      // History was cleared or rewritten; rebuild the log from the view.
      log.replaceChildren();
      for (const message of chat) log.append(chatLineElement(message));
      if (chat.length === 0) log.append(chatEmptyElement());
    } else {
      if (boundary === 0) log.replaceChildren();
      if (chat.length > 0) {
        const placeholder = log.querySelector('.chat-empty');
        if (placeholder) placeholder.remove();
      }
      for (const message of newMessages) log.append(chatLineElement(message));
      if (chat.length === 0) log.append(chatEmptyElement());
    }

    state.chatLastId = lastId;
    log.scrollTop = log.scrollHeight;
  }

  function renderMoves(view) {
    elements.moveCount.textContent = view.moves.length ? `${view.moves.length} 手` : '';
    const fragment = document.createDocumentFragment();
    if (view.moves.length === 0) {
      const empty = document.createElement('li');
      empty.className = 'empty';
      empty.textContent = '还没有落子。';
      fragment.append(empty);
    } else {
      for (const move of view.moves) {
        const item = document.createElement('li');
        item.textContent = `${move.seq}. ${sideShort(move.side)} ${move.notation}`;
        item.title = `${move.player} · ${timeText(move.time)}`;
        if (move.seq === view.moves.length) item.classList.add('is-last');
        fragment.append(item);
      }
    }
    elements.moveList.replaceChildren(fragment);
  }

  function renderA11y(view, info) {
    const lines = ['棋盘（列 A 到 O，行 1 到 15）：'];
    for (let y = 0; y < BOARD; y += 1) {
      const row = view.board[y]
        .map((cell) => (cell === 1 ? '●' : cell === 2 ? '○' : '·'))
        .join(' ');
      lines.push(`${String(y + 1).padStart(2, ' ')}：${row}`);
    }
    if (view.lastMove) {
      lines.push(`最后一手：${view.lastMove.notation}（${sideShort(view.lastMove.side)}）`);
    }
    lines.push(`${info.text}${info.sub ? `。${info.sub}` : ''}`);
    elements.boardA11y.textContent = lines.join('\n');
    elements.board.setAttribute('aria-label', `五子棋棋盘：${info.text}。可用下方坐标落子。`);
  }

  function render(view) {
    if (!view) return;
    if (state.pendingCell && !cellIsPlayable(state.pendingCell)) state.pendingCell = null;
    const info = statusInfo(view);
    elements.roomCode.textContent = view.code;
    elements.statusText.textContent = info.text;
    elements.statusSub.textContent = info.sub;
    elements.statusBanner.className = `status-banner${info.variant ? ` ${info.variant}` : ''}`;

    if (state.mySide) {
      elements.myBadge.textContent = `你执${sideShort(state.mySide)}`;
      elements.myBadge.className = 'badge';
    } else {
      elements.myBadge.textContent = '观战中';
      elements.myBadge.className = 'badge neutral';
    }

    elements.boardEmpty.hidden = view.status !== 'waiting';
    const interactive = boardInteractive();
    elements.boardShell.classList.toggle('can-play', interactive);
    elements.moveX.disabled = !interactive;
    elements.moveY.disabled = !interactive;
    elements.moveSubmit.disabled = !interactive;
    renderBoardTip(view);
    renderA11y(view, info);
    renderPlayers(view);
    renderMeta(view);
    renderChat(view);
    renderMoves(view);
    elements.chatCount.textContent = view.chat.length ? String(view.chat.length) : '';

    elements.resignBtn.hidden = !(state.mySide && view.status === 'playing');
    elements.resignBtn.disabled = state.actionPending;
    elements.rematchBtn.hidden = !(state.mySide && view.status === 'finished');
    elements.rematchBtn.disabled = state.actionPending;

    const seated = Boolean(state.mySide);
    elements.chatInput.disabled = !seated;
    elements.chatInput.placeholder = seated ? '说点什么…' : '观战中，不能发言';
    const sendButton = elements.chatForm.querySelector('button[type="submit"]');
    if (sendButton) sendButton.disabled = !seated || state.chatPending;
    elements.chatNote.hidden = seated;

    requestDraw();
  }

  function announceResult(view) {
    let message;
    if (view.winner === 'draw') message = '棋盘落满，和棋。';
    else if (state.mySide && view.status === 'finished' && view.endReason === 'resign' && view.winner !== state.mySide) message = '你认输了。';
    else if (state.mySide && view.winner === state.mySide) message = view.endReason === 'resign' ? '对手认负，你赢了！' : '五子连珠，你赢了！';
    else if (state.mySide) message = '对手获胜。';
    else message = `${playerName(view, view.winner)} 获胜。`;
    showToast(message);
  }

  function announceViewChange(next, previous) {
    const previousLast = previous.lastMove ? previous.lastMove.seq : 0;
    const nextLast = next.lastMove ? next.lastMove.seq : 0;
    if (nextLast > previousLast && next.lastMove) {
      let message = `${next.lastMove.side === 'black' ? '黑方' : '白方'}在 ${next.lastMove.notation} 落子。`;
      if (next.status === 'finished') {
        if (next.winner === 'draw') message += '棋盘落满，和棋。';
        else if (state.mySide && next.winner === state.mySide) message += '你赢了。';
        else if (state.mySide) message += '对手获胜。';
        else message += `${playerName(next, next.winner)} 获胜。`;
      } else {
        message += next.turn === state.mySide ? '轮到你落子。' : `轮到${sideLabel(next.turn)}。`;
      }
      elements.liveStatus.textContent = message;
    } else if (next.status === 'finished' && previous.status !== 'finished') {
      if (next.winner === 'draw') elements.liveStatus.textContent = '对局结束，和棋。';
      else if (state.mySide && next.winner === state.mySide) elements.liveStatus.textContent = '对局结束，你赢了。';
      else if (state.mySide) elements.liveStatus.textContent = '对局结束，对手获胜。';
      else elements.liveStatus.textContent = `对局结束，${playerName(next, next.winner)} 获胜。`;
    } else if (next.status === 'playing' && previous.status === 'finished') {
      elements.liveStatus.textContent = '新的一局开始，黑方先手。';
    }
  }

  function applyView(next) {
    if (!next || next.code !== state.code) return;
    const previous = state.view;
    state.view = next;
    render(next);
    if (previous) announceViewChange(next, previous);
    if (next.status === 'finished' && previous && previous.status !== 'finished' && state.announcedVersion !== next.version) {
      state.announcedVersion = next.version;
      announceResult(next);
    }
  }

  // ---------------------------------------------------------------- lifecycle / networking

  function closeStream() {
    if (state.stream) {
      state.stream.close();
      state.stream = null;
    }
  }

  function openStream(code) {
    closeStream();
    if (typeof window.EventSource === 'undefined') {
      showConnection(false, '浏览器不支持实时同步，请刷新页面');
      return;
    }
    showConnection(false, '正在连接…');
    const source = new EventSource(`/api/rooms/${encodeURIComponent(code)}/events`);
    state.stream = source;
    source.onopen = () => {
      if (state.stream === source) showConnection(true, '实时同步中');
    };
    source.addEventListener('state', (event) => {
      if (state.stream !== source) return;
      try {
        const payload = JSON.parse(event.data);
        if (payload && payload.room) applyView(payload.room);
      } catch (error) {
        // A malformed frame is ignored; EventSource will resync on reconnect.
      }
    });
    source.onerror = () => {
      if (state.stream === source) showConnection(false, '连接中断，正在重连…');
    };
  }

  function enterGame(view, options = {}) {
    closeStream();
    state.code = view.code;
    state.mySide = options.side || '';
    state.token = options.token || '';
    state.view = view;
    state.hover = null;
    state.pendingCell = null;
    state.movePending = false;
    state.actionPending = false;
    state.chatPending = false;
    state.busy = false;
    state.announcedVersion = 0;
    state.chatLastId = 0;
    elements.chatLog.replaceChildren();
    elements.liveStatus.textContent = '';

    if (options.token) writeStorage(tokenKey(view.code), options.token);
    if (options.side) writeStorage(sideKey(view.code), options.side);
    if (state.mySide) rememberRoom(view.code);

    elements.landing.hidden = true;
    elements.game.hidden = false;
    elements.roomCode.textContent = view.code;
    document.title = `房间 ${view.code} · 弈`;
    replaceUrl(view.code);
    window.scrollTo(0, 0);
    render(view);
    openStream(view.code);
    elements.statusBanner.focus({ preventScroll: true });
  }

  function goHome() {
    closeStream();
    state.view = null;
    state.code = '';
    state.mySide = '';
    state.token = '';
    state.hover = null;
    state.pendingCell = null;
    state.movePending = false;
    state.actionPending = false;
    state.chatPending = false;
    state.busy = false;
    state.chatLastId = 0;
    elements.chatLog.replaceChildren();
    elements.liveStatus.textContent = '';
    elements.game.hidden = true;
    elements.landing.hidden = false;
    hideConnection();
    elements.boardEmpty.hidden = true;
    elements.boardTip.textContent = '';
    document.title = '弈 · 在线五子棋';
    replaceUrl('');
    elements.joinCode.value = '';
    setError(elements.createError, '');
    setError(elements.joinError, '');
    setHint(elements.joinHint, '');
    renderRecentRooms();
    window.scrollTo(0, 0);
    elements.createName.focus({ preventScroll: true });
  }

  function requestGoHome() {
    if (state.view && state.mySide && state.view.status !== 'finished') {
      const ok = window.confirm('离开页面不会自动认输：你的座位会保留，稍后可以从大厅的「最近对局」回来。确定离开吗？');
      if (!ok) return;
    }
    goHome();
  }

  function renderRecentRooms() {
    if (!elements.recent || !elements.recentList) return;
    const entries = readRecentRooms().filter((entry) => readStorage(tokenKey(entry.code)));
    elements.recentList.replaceChildren();
    for (const entry of entries) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'recent-item';
      const code = document.createElement('span');
      code.className = 'recent-code';
      code.textContent = entry.code;
      const meta = document.createElement('span');
      meta.className = 'recent-meta';
      const stamp = entry.at ? stampText(entry.at) : '';
      meta.textContent = stamp ? `继续对局 · ${stamp}` : '继续对局';
      button.append(code, meta);
      button.addEventListener('click', () => {
        resumeRememberedRoom(entry.code);
      });
      elements.recentList.append(button);
    }
    elements.recent.hidden = entries.length === 0;
  }

  async function resumeRememberedRoom(code) {
    if (state.busy) return;
    const token = readStorage(tokenKey(code));
    if (!token) {
      forgetRoom(code);
      renderRecentRooms();
      showToast('这个房间的座位凭证已丢失，请重新加入或观战。');
      return;
    }
    setError(elements.joinError, '');
    setHint(elements.joinHint, '');
    state.busy = true;
    try {
      const savedName = readStorage(STORAGE_NAME);
      const result = await api(`/api/rooms/${encodeURIComponent(code)}/join`, {
        method: 'POST',
        body: { name: savedName || 'Player', kind: 'human' },
        token,
      });
      if (!savedName) {
        const player = result.room.players.find((entry) => entry.side === result.side);
        if (player) rememberName(player.name);
      }
      enterGame(result.room, { side: result.side, token: result.token, code: result.room.code });
    } catch (error) {
      if (error.status === 401 || error.status === 403 || error.code === 'ROOM_NOT_FOUND' || error.code === 'ROOM_FULL') {
        writeStorage(tokenKey(code), '');
        writeStorage(sideKey(code), '');
        forgetRoom(code);
        renderRecentRooms();
        if (error.code === 'ROOM_NOT_FOUND') showToast('这个房间已经不存在了。');
        else if (error.code === 'ROOM_FULL') showToast('房间已满，原座位凭证未被认可；可以输入房间号观战。');
        else showToast('这个房间的座位凭证已失效，请重新加入。');
      } else {
        showToast(error.message);
      }
    } finally {
      state.busy = false;
    }
  }

  // ---------------------------------------------------------------- actions

  async function createRoom(event) {
    event.preventDefault();
    if (state.busy) return;
    setError(elements.createError, '');
    const name = elements.createName.value.trim();
    if (!name) {
      setError(elements.createError, '先告诉我怎么称呼你。');
      elements.createName.focus();
      return;
    }
    const side = elements.createSide.value === 'white' ? 'white' : 'black';
    const button = elements.createForm.querySelector('button[type="submit"]');
    state.busy = true;
    if (button) button.disabled = true;
    try {
      const result = await api('/api/rooms', { method: 'POST', body: { name, side, kind: 'human' } });
      rememberName(name);
      enterGame(result.room, { side: result.side, token: result.token, code: result.room.code });
    } catch (error) {
      setError(elements.createError, error.message);
    } finally {
      state.busy = false;
      if (button) button.disabled = false;
    }
  }

  async function joinRoom(event) {
    event.preventDefault();
    if (state.busy) return;
    setError(elements.joinError, '');
    const code = elements.joinCode.value.trim().toUpperCase();
    const name = elements.joinName.value.trim();
    if (!code) {
      setError(elements.joinError, '请输入六位房间号。');
      elements.joinCode.focus();
      return;
    }
    if (!name) {
      setError(elements.joinError, '先告诉我怎么称呼你。');
      elements.joinName.focus();
      return;
    }
    elements.joinCode.value = code;
    const token = readStorage(tokenKey(code)) || undefined;
    const button = elements.joinForm.querySelector('button[type="submit"]');
    state.busy = true;
    if (button) button.disabled = true;
    elements.watchBtn.disabled = true;
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}/join`, {
        method: 'POST',
        body: { name, kind: 'human' },
        token,
      });
      rememberName(name);
      enterGame(result.room, { side: result.side, token: result.token, code: result.room.code });
    } catch (error) {
      if (error.code === 'ROOM_FULL') setError(elements.joinError, `${error.message} 可以点击「观战」旁观。`);
      else setError(elements.joinError, error.message);
    } finally {
      state.busy = false;
      if (button) button.disabled = false;
      elements.watchBtn.disabled = false;
    }
  }

  async function watchRoom() {
    if (state.busy) return;
    setError(elements.joinError, '');
    const code = elements.joinCode.value.trim().toUpperCase();
    if (!code) {
      setError(elements.joinError, '请输入要观战的房间号。');
      elements.joinCode.focus();
      return;
    }
    elements.joinCode.value = code;
    state.busy = true;
    elements.watchBtn.disabled = true;
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}`);
      enterGame(result.room, { code: result.room.code });
    } catch (error) {
      setError(elements.joinError, error.message);
    } finally {
      state.busy = false;
      elements.watchBtn.disabled = false;
    }
  }

  async function playMove(x, y) {
    const view = state.view;
    if (!boardInteractive() || !view || view.board[y][x] !== 0) return;
    const code = state.code;
    const token = state.token;
    state.movePending = true;
    state.hover = null;
    render(view);
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}/move`, {
        method: 'POST',
        body: { x, y },
        token,
      });
      if (state.code === code) applyView(result.room);
    } catch (error) {
      showToast(error.message);
      try {
        const fresh = await api(`/api/rooms/${encodeURIComponent(code)}`);
        if (state.code === code && state.view) applyView(fresh.room);
      } catch (syncError) {
        // Keep the local board; the stream reconnects when the server returns.
      }
    } finally {
      state.movePending = false;
      if (state.view) render(state.view);
    }
  }

  async function sendChat(event) {
    event.preventDefault();
    if (!state.mySide || state.chatPending) return;
    const text = elements.chatInput.value.trim();
    if (!text) return;
    const code = state.code;
    state.chatPending = true;
    render(state.view);
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}/chat`, {
        method: 'POST',
        body: { text },
        token: state.token,
      });
      elements.chatInput.value = '';
      if (state.code === code) applyView(result.room);
    } catch (error) {
      showToast(error.message);
    } finally {
      state.chatPending = false;
      if (state.view && state.code === code) {
        render(state.view);
        elements.chatInput.focus();
      }
    }
  }

  async function runAction(action, confirmMessage) {
    if (!state.mySide || state.actionPending) return;
    if (confirmMessage && !window.confirm(confirmMessage)) return;
    const code = state.code;
    state.actionPending = true;
    render(state.view);
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}/${action}`, {
        method: 'POST',
        token: state.token,
      });
      if (state.code === code) applyView(result.room);
    } catch (error) {
      showToast(error.message);
    } finally {
      state.actionPending = false;
      if (state.view) render(state.view);
    }
  }

  async function copyInvite() {
    if (!state.code) return;
    const url = `${window.location.origin}${window.location.pathname}?room=${encodeURIComponent(state.code)}`;
    try {
      await navigator.clipboard.writeText(url);
      showToast('邀请链接已复制');
    } catch (error) {
      const textarea = document.createElement('textarea');
      textarea.value = url;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.append(textarea);
      textarea.select();
      let copied = false;
      try {
        copied = document.execCommand('copy');
      } catch (copyError) {
        copied = false;
      }
      textarea.remove();
      showToast(copied ? '邀请链接已复制' : '复制失败，请手动复制地址栏链接');
    }
  }

  // ---------------------------------------------------------------- boot

  async function boot() {
    const savedName = readStorage(STORAGE_NAME);
    if (savedName) {
      elements.createName.value = savedName;
      elements.joinName.value = savedName;
    }
    renderRecentRooms();
    const code = urlRoomCode();
    if (!code) return;
    elements.joinCode.value = code;
    const token = readStorage(tokenKey(code));
    if (token) {
      try {
        const result = await api(`/api/rooms/${encodeURIComponent(code)}/join`, {
          method: 'POST',
          body: { name: savedName || 'Player', kind: 'human' },
          token,
        });
        enterGame(result.room, { side: result.side, token: result.token, code: result.room.code });
        return;
      } catch (error) {
        if (error.status === 401 || error.status === 403 || error.status === 409) {
          writeStorage(tokenKey(code), '');
          writeStorage(sideKey(code), '');
        }
      }
    }
    try {
      const result = await api(`/api/rooms/${encodeURIComponent(code)}`);
      const room = result.room;
      if (room.players.length >= 2) setHint(elements.joinHint, '房间已满，可以点击「观战」旁观本局。');
      else if (room.status === 'finished') setHint(elements.joinHint, '这局已经结束，可以观战或创建新房间。');
      else setHint(elements.joinHint, savedName ? '房间还在等待玩家，填好昵称后点击「入座」。' : '输入昵称即可入座。');
    } catch (error) {
      if (error.code === 'ROOM_NOT_FOUND') setHint(elements.joinHint, '这个房间不存在或已失效。');
      else setHint(elements.joinHint, error.message);
    }
  }

  // ---------------------------------------------------------------- events

  for (let i = 0; i < BOARD; i += 1) {
    elements.moveX.add(new Option(String.fromCharCode(65 + i), String(i)));
    elements.moveY.add(new Option(String(i + 1), String(i)));
  }
  elements.moveX.value = '7';
  elements.moveY.value = '7';

  elements.createForm.addEventListener('submit', createRoom);
  elements.joinForm.addEventListener('submit', joinRoom);
  elements.watchBtn.addEventListener('click', watchRoom);
  elements.chatForm.addEventListener('submit', sendChat);
  elements.resignBtn.addEventListener('click', () => runAction('resign', '确定认输吗？对手将获胜。'));
  elements.rematchBtn.addEventListener('click', () => runAction('rematch', '现在开始新的一局吗？对手会立即回到棋盘，当前结果页将被重置。'));
  elements.moveForm.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!boardInteractive()) {
      if (!state.mySide) showToast('观战时不能落子。');
      else if (state.view && state.view.status === 'finished') showToast('对局已经结束，可以点击「再来一局」。');
      else showToast('现在还没轮到你落子。');
      return;
    }
    const x = Number(elements.moveX.value);
    const y = Number(elements.moveY.value);
    if (!Number.isInteger(x) || !Number.isInteger(y) || !state.view) return;
    if (state.view.board[y][x] !== 0) {
      showToast('这个交叉点已经有棋子了，请换一个坐标。');
      return;
    }
    state.pendingCell = null;
    playMove(x, y);
  });
  elements.copyLink.addEventListener('click', copyInvite);
  elements.leaveBtn.addEventListener('click', requestGoHome);
  elements.brandLink.addEventListener('click', (event) => {
    event.preventDefault();
    requestGoHome();
  });
  elements.joinCode.addEventListener('input', () => {
    setError(elements.joinError, '');
    setHint(elements.joinHint, '');
    const upper = elements.joinCode.value.toUpperCase();
    if (upper !== elements.joinCode.value) elements.joinCode.value = upper;
  });
  elements.createName.addEventListener('input', () => setError(elements.createError, ''));
  elements.joinName.addEventListener('input', () => setError(elements.joinError, ''));

  elements.board.addEventListener('pointerdown', (event) => {
    state.lastPointerType = event.pointerType || 'mouse';
  });
  elements.board.addEventListener('pointermove', (event) => {
    if (event.pointerType === 'touch') return;
    let next = null;
    if (boardInteractive()) {
      const cell = cellFromPointer(event);
      if (cell && state.view.board[cell.y][cell.x] === 0) next = cell;
    }
    if (!sameCell(next, state.hover)) {
      state.hover = next;
      requestDraw();
    }
  });
  elements.board.addEventListener('pointerleave', () => {
    if (state.hover) {
      state.hover = null;
      requestDraw();
    }
  });
  elements.board.addEventListener('click', (event) => {
    if (!boardInteractive()) return;
    const cell = cellFromPointer(event);
    if (!cell || state.view.board[cell.y][cell.x] !== 0) {
      if (state.pendingCell) {
        state.pendingCell = null;
        renderBoardTip(state.view);
        requestDraw();
      }
      return;
    }
    const touchLike = state.lastPointerType === 'touch' || state.lastPointerType === 'pen';
    if (touchLike) {
      if (state.pendingCell && sameCell(state.pendingCell, cell)) {
        state.pendingCell = null;
        playMove(cell.x, cell.y);
      } else {
        state.pendingCell = cell;
        elements.liveStatus.textContent = `已选择 ${notationOf(cell)}，再点一次确认落子。`;
        renderBoardTip(state.view);
        requestDraw();
      }
      return;
    }
    playMove(cell.x, cell.y);
  });

  if (typeof window.ResizeObserver !== 'undefined') {
    const observer = new window.ResizeObserver(() => requestDraw());
    observer.observe(elements.board);
  }
  window.addEventListener('resize', requestDraw);
  if (typeof window.matchMedia === 'function') {
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    if (typeof media.addEventListener === 'function') media.addEventListener('change', requestDraw);
    else if (typeof media.addListener === 'function') media.addListener(requestDraw);
  }
  window.addEventListener('pagehide', closeStream);

  // Keep the canvas crisp when the browser window moves between screens.
  window.addEventListener('focus', requestDraw);

  boot();
})();
