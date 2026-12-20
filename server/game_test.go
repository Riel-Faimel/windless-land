package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type testEnv struct {
	t      *testing.T
	store  *Store
	server *httptest.Server
	dir    string
}

type errorResponse struct {
	Error struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	} `json:"error"`
}

func newTestEnv(t *testing.T) *testEnv {
	t.Helper()
	dir := t.TempDir()
	store, err := NewStore(dir)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}
	static, err := fs.Sub(webFiles, "web")
	if err != nil {
		t.Fatalf("embedded web assets: %v", err)
	}
	server := httptest.NewServer(newHandler(store, static))
	t.Cleanup(server.Close)
	return &testEnv{t: t, store: store, server: server, dir: dir}
}

func (e *testEnv) raw(method, path, token string, body any) (int, []byte, http.Header) {
	e.t.Helper()
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			e.t.Fatalf("marshal request body: %v", err)
		}
		reader = bytes.NewReader(data)
	}
	req, err := http.NewRequest(method, e.server.URL+path, reader)
	if err != nil {
		e.t.Fatalf("new request: %v", err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		e.t.Fatalf("%s %s: %v", method, path, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		e.t.Fatalf("read response body: %v", err)
	}
	return resp.StatusCode, data, resp.Header
}

func (e *testEnv) call(method, path, token string, body any, target any) int {
	e.t.Helper()
	status, data, _ := e.raw(method, path, token, body)
	if target != nil && len(data) > 0 {
		if err := json.Unmarshal(data, target); err != nil {
			e.t.Fatalf("%s %s: decode response (status %d): %v; body: %s", method, path, status, err, data)
		}
	}
	return status
}

func (e *testEnv) createRoom(name, side, kind string) seatResponse {
	e.t.Helper()
	var resp seatResponse
	status := e.call("POST", "/api/rooms", "", createRequest{Name: name, Side: side, Kind: kind}, &resp)
	if status != http.StatusCreated || resp.Room == nil {
		e.t.Fatalf("create room failed with status %d", status)
	}
	return resp
}

func (e *testEnv) joinRoom(code, name, side, kind string) seatResponse {
	e.t.Helper()
	var resp seatResponse
	status := e.call("POST", "/api/rooms/"+code+"/join", "", joinRequest{Name: name, Side: side, Kind: kind}, &resp)
	if status != http.StatusOK || resp.Room == nil {
		e.t.Fatalf("join room failed with status %d", status)
	}
	return resp
}

func (e *testEnv) mustMove(seat seatResponse, x, y int) roomResponse {
	e.t.Helper()
	var resp roomResponse
	status := e.call("POST", "/api/rooms/"+seat.Room.Code+"/move", seat.Token, moveBody(x, y), &resp)
	if status != http.StatusOK || resp.Room == nil {
		e.t.Fatalf("move (%d,%d) by %s failed with status %d", x, y, seat.Side, status)
	}
	return resp
}

func moveBody(x, y int) moveRequest {
	return moveRequest{X: &x, Y: &y}
}

func assertEqual[T comparable](t *testing.T, label string, got, want T) {
	t.Helper()
	if got != want {
		t.Fatalf("%s = %v, want %v", label, got, want)
	}
}

func TestPlayChatResignRematchAndTokens(t *testing.T) {
	e := newTestEnv(t)
	created := e.createRoom("Alice", SideBlack, KindHuman)
	code := created.Room.Code
	assertEqual(t, "creator side", created.Side, SideBlack)
	assertEqual(t, "room status", created.Room.Status, StatusWaiting)
	assertEqual(t, "room turn", created.Room.Turn, SideBlack)
	assertEqual(t, "open seats", len(created.Room.Players), 1)
	if len(created.Room.Board) != BoardSize || len(created.Room.Board[0]) != BoardSize {
		t.Fatalf("board shape = %dx%d, want %dx%d", len(created.Room.Board), len(created.Room.Board[0]), BoardSize, BoardSize)
	}
	if len(created.Token) < 20 {
		t.Fatalf("token is unexpectedly short: %q", created.Token)
	}

	// Public room state must never leak the token.
	status, raw, _ := e.raw("GET", "/api/rooms/"+code, "", nil)
	assertEqual(t, "GET room status", status, http.StatusOK)
	if strings.Contains(string(raw), created.Token) {
		t.Fatal("GET room leaked a player token")
	}

	// No move before the second seat is filled.
	var failure errorResponse
	status = e.call("POST", "/api/rooms/"+code+"/move", created.Token, moveBody(7, 7), &failure)
	assertEqual(t, "move before join status", status, http.StatusConflict)
	assertEqual(t, "move before join code", failure.Error.Code, "ROOM_NOT_READY")

	// The occupied side cannot be taken by a newcomer.
	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/join", "", joinRequest{Name: "Mallory", Side: SideBlack, Kind: KindHuman}, &failure)
	assertEqual(t, "join taken side status", status, http.StatusConflict)
	assertEqual(t, "join taken side code", failure.Error.Code, "SIDE_TAKEN")

	joined := e.joinRoom(code, "Bob", "", KindHuman)
	assertEqual(t, "joiner side", joined.Side, SideWhite)
	assertEqual(t, "playing status", joined.Room.Status, StatusPlaying)
	assertEqual(t, "playing turn", joined.Room.Turn, SideBlack)

	// A third player is rejected.
	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/join", "", joinRequest{Name: "Cara", Kind: KindHuman}, &failure)
	assertEqual(t, "third join status", status, http.StatusConflict)
	assertEqual(t, "third join code", failure.Error.Code, "ROOM_FULL")

	// Turn, range, cell, and identity checks.
	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", joined.Token, moveBody(7, 7), &failure)
	assertEqual(t, "wrong turn status", status, http.StatusConflict)
	assertEqual(t, "wrong turn code", failure.Error.Code, "NOT_YOUR_TURN")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", created.Token, moveBody(15, 0), &failure)
	assertEqual(t, "out of range status", status, http.StatusBadRequest)
	assertEqual(t, "out of range code", failure.Error.Code, "OUT_OF_RANGE")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", created.Token, struct{}{}, &failure)
	assertEqual(t, "missing coordinates status", status, http.StatusBadRequest)
	assertEqual(t, "missing coordinates code", failure.Error.Code, "BAD_COORDINATES")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", "not-a-real-token", moveBody(7, 7), &failure)
	assertEqual(t, "unauthorized move status", status, http.StatusUnauthorized)
	assertEqual(t, "unauthorized move code", failure.Error.Code, "UNAUTHORIZED")

	first := e.mustMove(created, 7, 7)
	assertEqual(t, "turn after move", first.Room.Turn, SideWhite)
	assertEqual(t, "move count", len(first.Room.Moves), 1)
	assertEqual(t, "move notation", first.Room.Moves[0].Notation, "H8")
	assertEqual(t, "board value", first.Room.Board[7][7], 1)
	if first.Room.LastMove == nil || first.Room.LastMove.X != 7 || first.Room.LastMove.Y != 7 {
		t.Fatalf("unexpected last move: %+v", first.Room.LastMove)
	}

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", joined.Token, moveBody(7, 7), &failure)
	assertEqual(t, "occupied cell status", status, http.StatusConflict)
	assertEqual(t, "occupied cell code", failure.Error.Code, "CELL_OCCUPIED")

	// Chat.
	var chatted roomResponse
	status = e.call("POST", "/api/rooms/"+code+"/chat", joined.Token, chatRequest{Text: "  你好，Alice  "}, &chatted)
	assertEqual(t, "chat status", status, http.StatusOK)
	assertEqual(t, "chat count", len(chatted.Room.Chat), 1)
	assertEqual(t, "chat text", chatted.Room.Chat[0].Text, "你好，Alice")
	assertEqual(t, "chat author", chatted.Room.Chat[0].PlayerName, "Bob")
	assertEqual(t, "chat side", chatted.Room.Chat[0].Side, SideWhite)

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/chat", joined.Token, chatRequest{Text: "   "}, &failure)
	assertEqual(t, "empty chat status", status, http.StatusBadRequest)
	assertEqual(t, "empty chat code", failure.Error.Code, "EMPTY_MESSAGE")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/chat", "bad", chatRequest{Text: "hi"}, &failure)
	assertEqual(t, "unauthorized chat status", status, http.StatusUnauthorized)

	// Resign and rematch.
	var resigned roomResponse
	status = e.call("POST", "/api/rooms/"+code+"/resign", joined.Token, nil, &resigned)
	assertEqual(t, "resign status", status, http.StatusOK)
	assertEqual(t, "finished status", resigned.Room.Status, StatusFinished)
	assertEqual(t, "resign winner", resigned.Room.Winner, SideBlack)
	assertEqual(t, "resign end reason", resigned.Room.EndReason, "resign")
	assertEqual(t, "finished turn", resigned.Room.Turn, "")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/move", created.Token, moveBody(8, 7), &failure)
	assertEqual(t, "move after finish status", status, http.StatusConflict)
	assertEqual(t, "move after finish code", failure.Error.Code, "GAME_OVER")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/rematch", "bad-token", nil, &failure)
	assertEqual(t, "unauthorized rematch status", status, http.StatusUnauthorized)

	var rematch roomResponse
	status = e.call("POST", "/api/rooms/"+code+"/rematch", created.Token, nil, &rematch)
	assertEqual(t, "rematch status", status, http.StatusOK)
	assertEqual(t, "rematch room status", rematch.Room.Status, StatusPlaying)
	assertEqual(t, "rematch turn", rematch.Room.Turn, SideBlack)
	assertEqual(t, "rematch moves", len(rematch.Room.Moves), 0)
	assertEqual(t, "rematch winner", rematch.Room.Winner, "")
	assertEqual(t, "rematch chat kept", len(rematch.Room.Chat), 1)
	assertEqual(t, "rematch board cleared", rematch.Room.Board[7][7], 0)

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms/"+code+"/rematch", created.Token, nil, &failure)
	assertEqual(t, "early rematch status", status, http.StatusConflict)
	assertEqual(t, "early rematch code", failure.Error.Code, "GAME_NOT_FINISHED")

	// Rejoining with a valid token resumes the same seat without consuming a seat.
	var rejoin seatResponse
	status = e.call("POST", "/api/rooms/"+code+"/join", joined.Token, joinRequest{Name: "ignored", Kind: KindHuman}, &rejoin)
	assertEqual(t, "rejoin status", status, http.StatusOK)
	assertEqual(t, "rejoin side", rejoin.Side, SideWhite)
	assertEqual(t, "rejoin token kept", rejoin.Token, joined.Token)
	assertEqual(t, "rejoin name kept", rejoin.Room.Players[1].Name, "Bob")
}

func TestFiveInARowAndOverline(t *testing.T) {
	e := newTestEnv(t)

	// A clean horizontal five wins for black.
	black := e.createRoom("Black", SideBlack, KindAI)
	white := e.joinRoom(black.Room.Code, "White", "", KindHuman)
	sequence := []struct {
		seat seatResponse
		x, y int
	}{
		{black, 7, 7}, {white, 0, 0},
		{black, 8, 7}, {white, 0, 1},
		{black, 9, 7}, {white, 0, 2},
		{black, 10, 7}, {white, 0, 3},
	}
	var last roomResponse
	for _, step := range sequence {
		last = e.mustMove(step.seat, step.x, step.y)
	}
	assertEqual(t, "four in a row is not a win", last.Room.Status, StatusPlaying)
	assertEqual(t, "turn before winning move", last.Room.Turn, SideBlack)

	last = e.mustMove(black, 11, 7)
	room := last.Room
	assertEqual(t, "five status", room.Status, StatusFinished)
	assertEqual(t, "five winner", room.Winner, SideBlack)
	assertEqual(t, "five end reason", room.EndReason, "five")
	assertEqual(t, "five turn", room.Turn, "")
	assertEqual(t, "five move count", len(room.Moves), 9)
	assertEqual(t, "five last notation", room.Moves[8].Notation, "L8")
	for x := 7; x <= 11; x++ {
		assertEqual(t, fmt.Sprintf("winning stone at x=%d", x), room.Board[7][x], 1)
	}

	// Six in a row (overline) is also a win under freestyle rules.
	black2 := e.createRoom("Black", SideBlack, KindAI)
	white2 := e.joinRoom(black2.Room.Code, "White", "", KindHuman)
	overline := []struct {
		seat seatResponse
		x, y int
	}{
		{black2, 0, 7}, {white2, 0, 0},
		{black2, 1, 7}, {white2, 1, 2},
		{black2, 2, 7}, {white2, 2, 4},
		{black2, 4, 7}, {white2, 3, 6},
		{black2, 5, 7}, {white2, 14, 14},
	}
	for _, step := range overline {
		last = e.mustMove(step.seat, step.x, step.y)
	}
	assertEqual(t, "gapped row is not a win", last.Room.Status, StatusPlaying)
	assertEqual(t, "gapped row turn", last.Room.Turn, SideBlack)

	last = e.mustMove(black2, 3, 7)
	room = last.Room
	assertEqual(t, "overline status", room.Status, StatusFinished)
	assertEqual(t, "overline winner", room.Winner, SideBlack)
	assertEqual(t, "overline end reason", room.EndReason, "five")
	for x := 0; x <= 5; x++ {
		assertEqual(t, fmt.Sprintf("overline stone at x=%d", x), room.Board[7][x], 1)
	}
}

func TestWinningLineDirections(t *testing.T) {
	directions := []struct {
		name   string
		dx, dy int
	}{
		{"horizontal", 1, 0},
		{"vertical", 0, 1},
		{"diagonal down-right", 1, 1},
		{"diagonal up-right", 1, -1},
	}
	for _, direction := range directions {
		t.Run(direction.name, func(t *testing.T) {
			room := &Room{}
			for i := 0; i < 4; i++ {
				room.board[7+direction.dy*i][7+direction.dx*i] = 1
			}
			if win, _ := room.winningLine(7, 7, 1); win {
				t.Fatal("four stones must not win")
			}
			room.board[7+direction.dy*4][7+direction.dx*4] = 1
			if win, _ := room.winningLine(7, 7, 1); !win {
				t.Fatal("five stones must win")
			}
			// A white stone does not use black's line.
			if win, _ := room.winningLine(7, 7, 2); win {
				t.Fatal("empty white line must not win")
			}
		})
	}
}

func TestBoardFullIsDraw(t *testing.T) {
	dir := t.TempDir()
	store, err := NewStore(dir)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}
	room := &Room{
		Code:    "DRAW01",
		Version: 1,
		Status:  StatusPlaying,
		Turn:    SideWhite,
		Players: map[string]*Player{
			SideBlack: {Name: "Black", Kind: KindAI, Token: "black-token"},
			SideWhite: {Name: "White", Kind: KindHuman, Token: "white-token"},
		},
		Moves:      make([]Move, BoardSize*BoardSize-1),
		Chat:       make([]ChatMessage, 0),
		NextChatID: 1,
		subs:       make(map[chan struct{}]struct{}),
	}
	// (x + 2*y) mod 4 < 2 gives runs of at most two stones in every direction.
	for y := 0; y < BoardSize; y++ {
		for x := 0; x < BoardSize; x++ {
			if x == BoardSize-1 && y == BoardSize-1 {
				continue
			}
			if (x+2*y)%4 < 2 {
				room.board[y][x] = 1
			} else {
				room.board[y][x] = 2
			}
		}
	}
	store.rooms[room.Code] = room

	view, aerr := store.MoveRoom(room.Code, "white-token", BoardSize-1, BoardSize-1)
	if aerr != nil {
		t.Fatalf("final move failed: %v", aerr)
	}
	assertEqual(t, "draw status", view.Status, StatusFinished)
	assertEqual(t, "draw winner", view.Winner, "draw")
	assertEqual(t, "draw end reason", view.EndReason, "full")
	assertEqual(t, "draw turn", view.Turn, "")
	assertEqual(t, "draw move count", len(view.Moves), BoardSize*BoardSize)
}

func TestLongPollReturnsAfterChange(t *testing.T) {
	e := newTestEnv(t)
	created := e.createRoom("Alice", SideBlack, KindHuman)
	code := created.Room.Code

	joinDone := make(chan error, 1)
	go func() {
		time.Sleep(120 * time.Millisecond)
		payload, _ := json.Marshal(joinRequest{Name: "Bob", Kind: KindHuman})
		req, err := http.NewRequest("POST", e.server.URL+"/api/rooms/"+code+"/join", bytes.NewReader(payload))
		if err != nil {
			joinDone <- err
			return
		}
		req.Header.Set("Content-Type", "application/json")
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			joinDone <- err
			return
		}
		defer resp.Body.Close()
		_, _ = io.Copy(io.Discard, resp.Body)
		if resp.StatusCode != http.StatusOK {
			joinDone <- fmt.Errorf("join returned status %d", resp.StatusCode)
			return
		}
		joinDone <- nil
	}()

	var waited waitResponse
	started := time.Now()
	status := e.call("GET", fmt.Sprintf("/api/rooms/%s/wait?since=1&timeout=3", code), "", nil, &waited)
	assertEqual(t, "wait status", status, http.StatusOK)
	if err := <-joinDone; err != nil {
		t.Fatalf("background join: %v", err)
	}
	if !waited.Changed {
		t.Fatal("long poll should report a change")
	}
	if waited.Room == nil || waited.Room.Status != StatusPlaying || waited.Room.Version <= 1 {
		t.Fatalf("unexpected long poll room: %+v", waited.Room)
	}
	if elapsed := time.Since(started); elapsed > 2500*time.Millisecond {
		t.Fatalf("long poll took too long: %v", elapsed)
	}

	var immediate waitResponse
	status = e.call("GET", fmt.Sprintf("/api/rooms/%s/wait?since=%d&timeout=0", code, waited.Room.Version), "", nil, &immediate)
	assertEqual(t, "immediate wait status", status, http.StatusOK)
	if immediate.Changed {
		t.Fatal("timeout=0 at the current version must not report a change")
	}
	assertEqual(t, "immediate wait version", immediate.Room.Version, waited.Room.Version)

	var snapshot waitResponse
	status = e.call("GET", "/api/rooms/"+code+"/wait", "", nil, &snapshot)
	assertEqual(t, "snapshot wait status", status, http.StatusOK)
	if snapshot.Changed || snapshot.Room == nil || snapshot.Room.Status != StatusPlaying {
		t.Fatalf("missing since should return the current state without claiming a change: %+v", snapshot)
	}
}

func TestSSEPushesUpdates(t *testing.T) {
	e := newTestEnv(t)
	created := e.createRoom("Alice", SideBlack, KindHuman)
	code := created.Room.Code

	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "GET", e.server.URL+"/api/rooms/"+code+"/events", nil)
	if err != nil {
		t.Fatalf("new SSE request: %v", err)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("open SSE: %v", err)
	}
	defer resp.Body.Close()
	assertEqual(t, "SSE status", resp.StatusCode, http.StatusOK)
	if !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatalf("unexpected SSE content type: %q", resp.Header.Get("Content-Type"))
	}

	reader := bufio.NewReader(resp.Body)
	readState := func() roomResponse {
		t.Helper()
		for {
			line, err := reader.ReadString('\n')
			if err != nil {
				t.Fatalf("read SSE: %v", err)
			}
			if strings.HasPrefix(line, "data: ") {
				var payload roomResponse
				if err := json.Unmarshal([]byte(strings.TrimSpace(strings.TrimPrefix(line, "data: "))), &payload); err != nil {
					t.Fatalf("decode SSE payload: %v", err)
				}
				return payload
			}
		}
	}

	first := readState()
	if first.Room == nil || first.Room.Code != code || first.Room.Status != StatusWaiting {
		t.Fatalf("unexpected first SSE state: %+v", first.Room)
	}

	joined := e.joinRoom(code, "Bob", "", KindHuman)
	assertEqual(t, "SSE join status", joined.Room.Status, StatusPlaying)

	second := readState()
	if second.Room == nil || second.Room.Status != StatusPlaying || len(second.Room.Players) != 2 {
		t.Fatalf("unexpected second SSE state: %+v", second.Room)
	}
}

func TestStatePersistsAcrossStoreReload(t *testing.T) {
	dir := t.TempDir()
	store1, err := NewStore(dir)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}
	view, _, blackToken, aerr := store1.CreateRoom("Alice", SideBlack, KindHuman)
	if aerr != nil {
		t.Fatalf("CreateRoom: %v", aerr)
	}
	code := view.Code
	_, side, whiteToken, aerr := store1.JoinRoom(code, "", "Bob", "", KindHuman)
	if aerr != nil || side != SideWhite {
		t.Fatalf("JoinRoom: side=%q err=%v", side, aerr)
	}
	if _, aerr := store1.MoveRoom(code, blackToken, 7, 7); aerr != nil {
		t.Fatalf("MoveRoom: %v", aerr)
	}
	if _, aerr := store1.ChatRoom(code, whiteToken, "persist me"); aerr != nil {
		t.Fatalf("ChatRoom: %v", aerr)
	}

	store2, err := NewStore(dir)
	if err != nil {
		t.Fatalf("reload NewStore: %v", err)
	}
	reloaded, aerr := store2.GetRoom(code)
	if aerr != nil {
		t.Fatalf("GetRoom after reload: %v", aerr)
	}
	assertEqual(t, "reloaded status", reloaded.Status, StatusPlaying)
	assertEqual(t, "reloaded moves", len(reloaded.Moves), 1)
	assertEqual(t, "reloaded board", reloaded.Board[7][7], 1)
	assertEqual(t, "reloaded chat", len(reloaded.Chat), 1)
	assertEqual(t, "reloaded chat text", reloaded.Chat[0].Text, "persist me")
	assertEqual(t, "reloaded turn", reloaded.Turn, SideWhite)
	assertEqual(t, "reloaded players", len(reloaded.Players), 2)

	// Persisted tokens still authorize moves after the restart.
	moved, aerr := store2.MoveRoom(code, whiteToken, 8, 8)
	if aerr != nil {
		t.Fatalf("move with reloaded token: %v", aerr)
	}
	assertEqual(t, "reloaded move count", len(moved.Moves), 2)
	assertEqual(t, "reloaded next turn", moved.Turn, SideBlack)
}

func TestStaticPagesAndHealth(t *testing.T) {
	e := newTestEnv(t)
	status, html, headers := e.raw("GET", "/", "", nil)
	assertEqual(t, "index status", status, http.StatusOK)
	if !strings.Contains(string(html), "在线五子棋") {
		t.Fatal("index page is missing the game title")
	}
	if !strings.Contains(headers.Get("Content-Security-Policy"), "default-src 'self'") {
		t.Fatalf("index page is missing its CSP header: %q", headers.Get("Content-Security-Policy"))
	}

	status, script, _ := e.raw("GET", "/static/app.js", "", nil)
	assertEqual(t, "app.js status", status, http.StatusOK)
	if !strings.Contains(string(script), "boardInteractive") {
		t.Fatal("served app.js does not look like the game client")
	}

	var health healthResponse
	status = e.call("GET", "/healthz", "", nil, &health)
	assertEqual(t, "health status", status, http.StatusOK)
	if !health.OK || health.Name != "yam-gomoku" || health.Version != serverVersion {
		t.Fatalf("unexpected health payload: %+v", health)
	}

	var failure errorResponse
	status = e.call("GET", "/api/rooms/NOPE00", "", nil, &failure)
	assertEqual(t, "missing room status", status, http.StatusNotFound)
	assertEqual(t, "missing room code", failure.Error.Code, "ROOM_NOT_FOUND")
}

func TestRequestValidation(t *testing.T) {
	e := newTestEnv(t)

	var failure errorResponse
	status := e.call("POST", "/api/rooms", "", createRequest{Name: "   "}, &failure)
	assertEqual(t, "empty name status", status, http.StatusBadRequest)
	assertEqual(t, "empty name code", failure.Error.Code, "NAME_REQUIRED")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms", "", createRequest{Name: "Alice", Side: "green"}, &failure)
	assertEqual(t, "bad side status", status, http.StatusBadRequest)
	assertEqual(t, "bad side code", failure.Error.Code, "INVALID_SIDE")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms", "", createRequest{Name: "Alice", Kind: "robot"}, &failure)
	assertEqual(t, "bad kind status", status, http.StatusBadRequest)
	assertEqual(t, "bad kind code", failure.Error.Code, "INVALID_KIND")

	failure = errorResponse{}
	status = e.call("POST", "/api/rooms", "", joinRequest{Name: strings.Repeat("x", 100)}, &failure)
	assertEqual(t, "long name status", status, http.StatusBadRequest)
	assertEqual(t, "long name code", failure.Error.Code, "NAME_TOO_LONG")

	// Default sides: creator black, joiner white.
	created := e.createRoom("Alice", "", "")
	assertEqual(t, "default creator side", created.Side, SideBlack)
	joined := e.joinRoom(created.Room.Code, "Bob", "", "")
	assertEqual(t, "default joiner side", joined.Side, SideWhite)

	// Listing excludes finished games unless requested.
	var finished roomResponse
	status = e.call("POST", "/api/rooms/"+created.Room.Code+"/resign", joined.Token, nil, &finished)
	assertEqual(t, "resign for listing status", status, http.StatusOK)

	var active listResponse
	status = e.call("GET", "/api/rooms", "", nil, &active)
	assertEqual(t, "active list status", status, http.StatusOK)
	assertEqual(t, "active list size", len(active.Rooms), 0)

	var all listResponse
	status = e.call("GET", "/api/rooms?include_finished=true", "", nil, &all)
	assertEqual(t, "all list status", status, http.StatusOK)
	assertEqual(t, "all list size", len(all.Rooms), 1)
	assertEqual(t, "all list status", all.Rooms[0].Status, StatusFinished)
	assertEqual(t, "all list winner", all.Rooms[0].Winner, SideBlack)
}
