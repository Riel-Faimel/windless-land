package main

import (
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"strconv"
	"strings"
	"time"
)

type appHandler struct {
	store  *Store
	static fs.FS
}

type createRequest struct {
	Name string `json:"name"`
	Side string `json:"side"`
	Kind string `json:"kind"`
}

type joinRequest struct {
	Name string `json:"name"`
	Side string `json:"side"`
	Kind string `json:"kind"`
}

type moveRequest struct {
	X *int `json:"x"`
	Y *int `json:"y"`
}

type chatRequest struct {
	Text string `json:"text"`
}

type roomResponse struct {
	Room *RoomView `json:"room"`
}

type seatResponse struct {
	Room  *RoomView `json:"room"`
	Side  string    `json:"side"`
	Token string    `json:"token"`
}

type waitResponse struct {
	Room    *RoomView `json:"room"`
	Changed bool      `json:"changed"`
}

type listResponse struct {
	Rooms []RoomSummary `json:"rooms"`
}

type healthResponse struct {
	OK      bool   `json:"ok"`
	Name    string `json:"name"`
	Version string `json:"version"`
	Rooms   int    `json:"rooms"`
	Time    int64  `json:"time"`
}

func newHandler(store *Store, static fs.FS) http.Handler {
	h := &appHandler{store: store, static: static}
	mux := http.NewServeMux()

	mux.HandleFunc("GET /{$}", h.handleIndex)
	mux.Handle("GET /static/", http.StripPrefix("/static/", http.FileServer(http.FS(static))))
	mux.HandleFunc("GET /favicon.ico", func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "/static/icon.svg", http.StatusFound)
	})
	mux.HandleFunc("GET /healthz", h.handleHealth)

	mux.HandleFunc("GET /api/rooms", h.handleListRooms)
	mux.HandleFunc("POST /api/rooms", h.handleCreateRoom)
	mux.HandleFunc("GET /api/rooms/{code}", h.handleGetRoom)
	mux.HandleFunc("GET /api/rooms/{code}/wait", h.handleWaitRoom)
	mux.HandleFunc("GET /api/rooms/{code}/events", h.handleEvents)
	mux.HandleFunc("POST /api/rooms/{code}/join", h.handleJoinRoom)
	mux.HandleFunc("POST /api/rooms/{code}/move", h.handleMove)
	mux.HandleFunc("POST /api/rooms/{code}/chat", h.handleChat)
	mux.HandleFunc("POST /api/rooms/{code}/resign", h.handleResign)
	mux.HandleFunc("POST /api/rooms/{code}/rematch", h.handleRematch)

	return withHeaders(mux)
}

func withHeaders(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "same-origin")
		if strings.HasPrefix(r.URL.Path, "/api/") {
			w.Header().Set("Cache-Control", "no-store")
		} else if strings.HasPrefix(r.URL.Path, "/static/") {
			w.Header().Set("Cache-Control", "no-cache")
		}
		next.ServeHTTP(w, r)
	})
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeAPIError(w http.ResponseWriter, aerr *apiError) {
	writeJSON(w, aerr.Status, map[string]any{
		"error": map[string]string{
			"code":    aerr.Code,
			"message": aerr.Message,
		},
	})
}

func decodeJSON(w http.ResponseWriter, r *http.Request, dst any) *apiError {
	r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
	decoder := json.NewDecoder(r.Body)
	if err := decoder.Decode(dst); err != nil {
		return newAPIError(400, "BAD_REQUEST", "请求体必须是合法的 JSON。")
	}
	return nil
}

func requestToken(r *http.Request) string {
	authorization := strings.TrimSpace(r.Header.Get("Authorization"))
	if len(authorization) > 7 && strings.EqualFold(authorization[:7], "bearer ") {
		return strings.TrimSpace(authorization[7:])
	}
	return strings.TrimSpace(r.Header.Get("X-Player-Token"))
}

func (h *appHandler) handleIndex(w http.ResponseWriter, r *http.Request) {
	data, err := fs.ReadFile(h.static, "index.html")
	if err != nil {
		http.Error(w, "index.html is missing", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Security-Policy",
		"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(data)
}

func (h *appHandler) handleHealth(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, healthResponse{
		OK:      true,
		Name:    "yam-gomoku",
		Version: serverVersion,
		Rooms:   h.store.RoomCount(),
		Time:    time.Now().UnixMilli(),
	})
}

func (h *appHandler) handleListRooms(w http.ResponseWriter, r *http.Request) {
	includeFinished := false
	if raw := r.URL.Query().Get("include_finished"); raw != "" {
		parsed, err := strconv.ParseBool(raw)
		if err != nil {
			writeAPIError(w, newAPIError(400, "BAD_QUERY", "include_finished 必须是 true 或 false。"))
			return
		}
		includeFinished = parsed
	}
	writeJSON(w, http.StatusOK, listResponse{Rooms: h.store.ListRooms(includeFinished)})
}

func (h *appHandler) handleCreateRoom(w http.ResponseWriter, r *http.Request) {
	var req createRequest
	if aerr := decodeJSON(w, r, &req); aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	view, side, token, aerr := h.store.CreateRoom(req.Name, req.Side, req.Kind)
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusCreated, seatResponse{Room: view, Side: side, Token: token})
}

func (h *appHandler) handleJoinRoom(w http.ResponseWriter, r *http.Request) {
	var req joinRequest
	if aerr := decodeJSON(w, r, &req); aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	view, side, token, aerr := h.store.JoinRoom(r.PathValue("code"), requestToken(r), req.Name, req.Side, req.Kind)
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, seatResponse{Room: view, Side: side, Token: token})
}

func (h *appHandler) handleGetRoom(w http.ResponseWriter, r *http.Request) {
	view, aerr := h.store.GetRoom(r.PathValue("code"))
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, roomResponse{Room: view})
}

func (h *appHandler) handleMove(w http.ResponseWriter, r *http.Request) {
	var req moveRequest
	if aerr := decodeJSON(w, r, &req); aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	if req.X == nil || req.Y == nil {
		writeAPIError(w, newAPIError(400, "BAD_COORDINATES", "x 和 y 都是必需的整数坐标。"))
		return
	}
	view, aerr := h.store.MoveRoom(r.PathValue("code"), requestToken(r), *req.X, *req.Y)
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, roomResponse{Room: view})
}

func (h *appHandler) handleChat(w http.ResponseWriter, r *http.Request) {
	var req chatRequest
	if aerr := decodeJSON(w, r, &req); aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	view, aerr := h.store.ChatRoom(r.PathValue("code"), requestToken(r), req.Text)
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, roomResponse{Room: view})
}

func (h *appHandler) handleResign(w http.ResponseWriter, r *http.Request) {
	view, aerr := h.store.ResignRoom(r.PathValue("code"), requestToken(r))
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, roomResponse{Room: view})
}

func (h *appHandler) handleRematch(w http.ResponseWriter, r *http.Request) {
	view, aerr := h.store.RematchRoom(r.PathValue("code"), requestToken(r))
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	writeJSON(w, http.StatusOK, roomResponse{Room: view})
}

func (h *appHandler) handleWaitRoom(w http.ResponseWriter, r *http.Request) {
	code := r.PathValue("code")
	query := r.URL.Query()
	sinceRaw := query.Get("since")
	if sinceRaw == "" {
		view, aerr := h.store.GetRoom(code)
		if aerr != nil {
			writeAPIError(w, aerr)
			return
		}
		writeJSON(w, http.StatusOK, waitResponse{Room: view, Changed: false})
		return
	}
	since, err := strconv.ParseInt(sinceRaw, 10, 64)
	if err != nil || since < 0 {
		writeAPIError(w, newAPIError(400, "BAD_QUERY", "since 必须是非负整数。"))
		return
	}
	timeout := 20 * time.Second
	if raw := query.Get("timeout"); raw != "" {
		seconds, err := strconv.Atoi(raw)
		if err != nil || seconds < 0 {
			writeAPIError(w, newAPIError(400, "BAD_QUERY", "timeout 必须是非负整数秒。"))
			return
		}
		if seconds > 25 {
			seconds = 25
		}
		timeout = time.Duration(seconds) * time.Second
	}
	view, changed, aerr := h.store.WaitRoom(r.Context(), code, since, timeout)
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	if view == nil {
		// The client disconnected while waiting.
		return
	}
	writeJSON(w, http.StatusOK, waitResponse{Room: view, Changed: changed})
}

func (h *appHandler) handleEvents(w http.ResponseWriter, r *http.Request) {
	view, changes, cancel, aerr := h.store.Subscribe(r.PathValue("code"))
	if aerr != nil {
		writeAPIError(w, aerr)
		return
	}
	defer cancel()
	flusher, ok := w.(http.Flusher)
	if !ok {
		writeAPIError(w, newAPIError(500, "INTERNAL", "当前连接不支持事件流。"))
		return
	}
	w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
	w.Header().Set("Cache-Control", "no-cache, no-transform")
	w.Header().Set("Connection", "keep-alive")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)

	send := func(current *RoomView) bool {
		payload, err := json.Marshal(roomResponse{Room: current})
		if err != nil {
			return false
		}
		if _, err := fmt.Fprintf(w, "event: state\ndata: %s\n\n", payload); err != nil {
			return false
		}
		flusher.Flush()
		return true
	}
	if !send(view) {
		return
	}
	ticker := time.NewTicker(15 * time.Second)
	defer ticker.Stop()
	code := r.PathValue("code")
	for {
		select {
		case <-r.Context().Done():
			return
		case <-changes:
			next, err := h.store.GetRoom(code)
			if err != nil {
				return
			}
			if !send(next) {
				return
			}
		case <-ticker.C:
			if _, err := io.WriteString(w, ": ping\n\n"); err != nil {
				return
			}
			flusher.Flush()
		}
	}
}
