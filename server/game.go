package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

// Board and room vocabulary.
const (
	BoardSize      = 15
	StatusWaiting  = "waiting"
	StatusPlaying  = "playing"
	StatusFinished = "finished"

	SideBlack = "black"
	SideWhite = "white"

	KindHuman = "human"
	KindAI    = "ai"

	maxNameRunes  = 24
	maxChatRunes  = 500
	maxChatStored = 300
	serverVersion = "1.0.0"
)

// apiError is an error that already knows its HTTP shape.
type apiError struct {
	Status  int
	Code    string
	Message string
}

func (e *apiError) Error() string { return e.Message }

func newAPIError(status int, code, message string) *apiError {
	return &apiError{Status: status, Code: code, Message: message}
}

func errRoomNotFound() *apiError {
	return newAPIError(404, "ROOM_NOT_FOUND", "找不到这个房间，请检查房间号是否正确。")
}

func errUnauthorized() *apiError {
	return newAPIError(401, "UNAUTHORIZED", "需要有效的玩家身份；请带上加入房间时返回的 token。")
}

// Player is a seated participant. Token is secret and never leaves persistence.
type Player struct {
	Name     string `json:"name"`
	Kind     string `json:"kind"`
	Token    string `json:"token"`
	JoinedAt int64  `json:"joinedAt"`
}

// Move is one stone placement.
type Move struct {
	Seq      int    `json:"seq"`
	X        int    `json:"x"`
	Y        int    `json:"y"`
	Side     string `json:"side"`
	Player   string `json:"player"`
	Notation string `json:"notation"`
	Time     int64  `json:"time"`
}

// ChatMessage is one chat line in a room.
type ChatMessage struct {
	ID         int    `json:"id"`
	PlayerName string `json:"playerName"`
	Side       string `json:"side"`
	Kind       string `json:"kind"`
	Text       string `json:"text"`
	Time       int64  `json:"time"`
}

// PlayerView is the public view of a seated player.
type PlayerView struct {
	Name string `json:"name"`
	Side string `json:"side"`
	Kind string `json:"kind"`
}

// RoomView is the public state of a room: no tokens.
type RoomView struct {
	Code      string        `json:"code"`
	Version   int64         `json:"version"`
	Status    string        `json:"status"`
	Turn      string        `json:"turn"`
	Winner    string        `json:"winner"`
	EndReason string        `json:"endReason"`
	Board     [][]int       `json:"board"`
	Players   []PlayerView  `json:"players"`
	Moves     []Move        `json:"moves"`
	Chat      []ChatMessage `json:"chat"`
	LastMove  *Move         `json:"lastMove"`
	CreatedAt int64         `json:"createdAt"`
	UpdatedAt int64         `json:"updatedAt"`
}

// RoomSummary is the compact listing form.
type RoomSummary struct {
	Code      string       `json:"code"`
	Version   int64        `json:"version"`
	Status    string       `json:"status"`
	Turn      string       `json:"turn"`
	Winner    string       `json:"winner"`
	EndReason string       `json:"endReason"`
	Players   []PlayerView `json:"players"`
	MoveCount int          `json:"moveCount"`
	LastMove  *Move        `json:"lastMove"`
	CreatedAt int64        `json:"createdAt"`
	UpdatedAt int64        `json:"updatedAt"`
}

// Room is the in-memory room; board and subscribers are derived/transient.
type Room struct {
	Code       string             `json:"code"`
	Version    int64              `json:"version"`
	Status     string             `json:"status"`
	Turn       string             `json:"turn"`
	Winner     string             `json:"winner,omitempty"`
	EndReason  string             `json:"endReason,omitempty"`
	Players    map[string]*Player `json:"players"`
	Moves      []Move             `json:"moves"`
	Chat       []ChatMessage      `json:"chat"`
	NextChatID int                `json:"nextChatId"`
	CreatedAt  int64              `json:"createdAt"`
	UpdatedAt  int64              `json:"updatedAt"`

	board [BoardSize][BoardSize]int8
	subs  map[chan struct{}]struct{}
}

// Store owns every room behind one mutex and persists after each mutation.
type Store struct {
	mu       sync.Mutex
	rooms    map[string]*Room
	dataDir  string
	savePath string
}

type diskState struct {
	Format  int              `json:"format"`
	SavedAt int64            `json:"savedAt"`
	Rooms   map[string]*Room `json:"rooms"`
}

// NewStore loads rooms.json when present and returns an empty store otherwise.
func NewStore(dataDir string) (*Store, error) {
	if strings.TrimSpace(dataDir) == "" {
		dataDir = "data"
	}
	s := &Store{
		rooms:    make(map[string]*Room),
		dataDir:  dataDir,
		savePath: filepath.Join(dataDir, "rooms.json"),
	}
	data, err := os.ReadFile(s.savePath)
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", s.savePath, err)
	}
	var payload diskState
	if err := json.Unmarshal(data, &payload); err != nil {
		return nil, fmt.Errorf("parse %s: %w", s.savePath, err)
	}
	if payload.Rooms != nil {
		s.rooms = payload.Rooms
	}
	now := time.Now().UnixMilli()
	for code, room := range s.rooms {
		if room == nil {
			delete(s.rooms, code)
			continue
		}
		if room.Code == "" {
			room.Code = code
		}
		if room.Players == nil {
			room.Players = make(map[string]*Player)
		}
		for side, player := range room.Players {
			if player == nil || (side != SideBlack && side != SideWhite) {
				delete(room.Players, side)
			}
		}
		if room.Moves == nil {
			room.Moves = make([]Move, 0)
		}
		if room.Chat == nil {
			room.Chat = make([]ChatMessage, 0)
		}
		room.rebuildBoard()
		room.subs = make(map[chan struct{}]struct{})
		if room.CreatedAt == 0 {
			room.CreatedAt = now
		}
		if room.UpdatedAt == 0 {
			room.UpdatedAt = now
		}
		if room.Version == 0 {
			room.Version = 1
		}
		maxChatID := 0
		for _, message := range room.Chat {
			if message.ID > maxChatID {
				maxChatID = message.ID
			}
		}
		if room.NextChatID <= maxChatID {
			room.NextChatID = maxChatID + 1
		}
		seated := room.seatedCount()
		if room.Status == StatusWaiting && seated == 2 {
			room.Status = StatusPlaying
			room.Turn = SideBlack
		}
		if room.Status == StatusPlaying && seated < 2 {
			room.Status = StatusWaiting
			room.Turn = SideBlack
		}
	}
	return s, nil
}

func cleanName(raw string) (string, *apiError) {
	name := strings.TrimSpace(raw)
	if name == "" {
		return "", newAPIError(400, "NAME_REQUIRED", "请输入昵称。")
	}
	if utf8.RuneCountInString(name) > maxNameRunes {
		return "", newAPIError(400, "NAME_TOO_LONG", fmt.Sprintf("昵称不能超过 %d 个字符。", maxNameRunes))
	}
	for _, r := range name {
		if r < 0x20 || r == 0x7f {
			return "", newAPIError(400, "NAME_INVALID", "昵称不能包含控制字符。")
		}
	}
	return name, nil
}

func normalizeKind(raw string) (string, *apiError) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "", KindHuman:
		return KindHuman, nil
	case KindAI:
		return KindAI, nil
	default:
		return "", newAPIError(400, "INVALID_KIND", "kind 只能是 human 或 ai。")
	}
}

func normalizeSide(raw string) (string, *apiError) {
	side := strings.ToLower(strings.TrimSpace(raw))
	if side == "" || side == SideBlack || side == SideWhite {
		return side, nil
	}
	return "", newAPIError(400, "INVALID_SIDE", "side 只能是 black 或 white。")
}

func normalizeCode(raw string) string {
	return strings.ToUpper(strings.TrimSpace(raw))
}

func otherSide(side string) string {
	if side == SideBlack {
		return SideWhite
	}
	return SideBlack
}

func sideValue(side string) int8 {
	if side == SideBlack {
		return 1
	}
	if side == SideWhite {
		return 2
	}
	return 0
}

func notation(x, y int) string {
	return fmt.Sprintf("%c%d", 'A'+x, y+1)
}

func inBounds(x, y int) bool {
	return x >= 0 && x < BoardSize && y >= 0 && y < BoardSize
}

func randomToken() (string, error) {
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(buf), nil
}

const codeAlphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

func randomCode() (string, error) {
	buf := make([]byte, 6)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	for i := range buf {
		buf[i] = codeAlphabet[int(buf[i])&31]
	}
	return string(buf), nil
}

func (s *Store) newCodeLocked() (string, error) {
	for attempt := 0; attempt < 60; attempt++ {
		code, err := randomCode()
		if err != nil {
			return "", err
		}
		if _, exists := s.rooms[code]; !exists {
			return code, nil
		}
	}
	return "", errors.New("could not allocate a unique room code")
}

func (r *Room) rebuildBoard() {
	r.board = [BoardSize][BoardSize]int8{}
	for _, move := range r.Moves {
		if inBounds(move.X, move.Y) {
			r.board[move.Y][move.X] = sideValue(move.Side)
		}
	}
}

func (r *Room) seatedCount() int {
	count := 0
	for _, side := range []string{SideBlack, SideWhite} {
		if r.Players[side] != nil {
			count++
		}
	}
	return count
}

func (r *Room) seatByToken(token string) string {
	if token == "" {
		return ""
	}
	for _, side := range []string{SideBlack, SideWhite} {
		if player := r.Players[side]; player != nil &&
			subtle.ConstantTimeCompare([]byte(player.Token), []byte(token)) == 1 {
			return side
		}
	}
	return ""
}

// winningLine reports whether the stone at (x, y) has five or more in a row.
func (r *Room) winningLine(x, y int, value int8) (bool, [][2]int) {
	if value == 0 {
		return false, nil
	}
	directions := [][2]int{{1, 0}, {0, 1}, {1, 1}, {1, -1}}
	for _, d := range directions {
		cells := [][2]int{{x, y}}
		for sign := -1; sign <= 1; sign += 2 {
			cx, cy := x+sign*d[0], y+sign*d[1]
			for inBounds(cx, cy) && r.board[cy][cx] == value {
				cells = append(cells, [2]int{cx, cy})
				cx += sign * d[0]
				cy += sign * d[1]
			}
		}
		if len(cells) >= 5 {
			return true, cells
		}
	}
	return false, nil
}

func (r *Room) viewLocked() *RoomView {
	view := &RoomView{
		Code:      r.Code,
		Version:   r.Version,
		Status:    r.Status,
		Turn:      r.Turn,
		Winner:    r.Winner,
		EndReason: r.EndReason,
		Board:     make([][]int, BoardSize),
		Players:   make([]PlayerView, 0, 2),
		Moves:     append(make([]Move, 0, len(r.Moves)), r.Moves...),
		Chat:      append(make([]ChatMessage, 0, len(r.Chat)), r.Chat...),
		CreatedAt: r.CreatedAt,
		UpdatedAt: r.UpdatedAt,
	}
	for y := 0; y < BoardSize; y++ {
		row := make([]int, BoardSize)
		for x := 0; x < BoardSize; x++ {
			row[x] = int(r.board[y][x])
		}
		view.Board[y] = row
	}
	for _, side := range []string{SideBlack, SideWhite} {
		if player := r.Players[side]; player != nil {
			view.Players = append(view.Players, PlayerView{Name: player.Name, Side: side, Kind: player.Kind})
		}
	}
	if n := len(r.Moves); n > 0 {
		last := r.Moves[n-1]
		view.LastMove = &last
	}
	return view
}

func (r *Room) summaryLocked() RoomSummary {
	summary := RoomSummary{
		Code:      r.Code,
		Version:   r.Version,
		Status:    r.Status,
		Turn:      r.Turn,
		Winner:    r.Winner,
		EndReason: r.EndReason,
		Players:   make([]PlayerView, 0, 2),
		MoveCount: len(r.Moves),
		CreatedAt: r.CreatedAt,
		UpdatedAt: r.UpdatedAt,
	}
	for _, side := range []string{SideBlack, SideWhite} {
		if player := r.Players[side]; player != nil {
			summary.Players = append(summary.Players, PlayerView{Name: player.Name, Side: side, Kind: player.Kind})
		}
	}
	if n := len(r.Moves); n > 0 {
		last := r.Moves[n-1]
		summary.LastMove = &last
	}
	return summary
}

func (s *Store) persistLocked() {
	payload := diskState{Format: 1, SavedAt: time.Now().UnixMilli(), Rooms: s.rooms}
	data, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		log.Printf("yam-gomoku: encode state: %v", err)
		return
	}
	if err := os.MkdirAll(s.dataDir, 0o700); err != nil {
		log.Printf("yam-gomoku: create data directory: %v", err)
		return
	}
	tmp, err := os.CreateTemp(s.dataDir, "rooms-*.tmp")
	if err != nil {
		log.Printf("yam-gomoku: create temp state: %v", err)
		return
	}
	name := tmp.Name()
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		os.Remove(name)
		log.Printf("yam-gomoku: write state: %v", err)
		return
	}
	_ = tmp.Chmod(0o600)
	if err := tmp.Close(); err != nil {
		os.Remove(name)
		log.Printf("yam-gomoku: close state: %v", err)
		return
	}
	if err := os.Rename(name, s.savePath); err != nil {
		os.Remove(name)
		log.Printf("yam-gomoku: replace state: %v", err)
	}
}

func (s *Store) notifyLocked(r *Room) {
	for ch := range r.subs {
		select {
		case ch <- struct{}{}:
		default:
		}
	}
}

// commitLocked bumps version/updatedAt, persists, then wakes waiters and streams.
func (s *Store) commitLocked(r *Room) {
	r.UpdatedAt = time.Now().UnixMilli()
	r.Version++
	s.persistLocked()
	s.notifyLocked(r)
}

func (s *Store) removeSub(code string, ch chan struct{}) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if room := s.rooms[code]; room != nil {
		delete(room.subs, ch)
	}
}

// CreateRoom creates a room with the creator seated on the requested side.
func (s *Store) CreateRoom(name, side, kind string) (*RoomView, string, string, *apiError) {
	clean, aerr := cleanName(name)
	if aerr != nil {
		return nil, "", "", aerr
	}
	kind, aerr = normalizeKind(kind)
	if aerr != nil {
		return nil, "", "", aerr
	}
	side, aerr = normalizeSide(side)
	if aerr != nil {
		return nil, "", "", aerr
	}
	if side == "" {
		side = SideBlack
	}
	token, err := randomToken()
	if err != nil {
		return nil, "", "", newAPIError(500, "INTERNAL", "无法生成玩家凭证，请重试。")
	}
	now := time.Now().UnixMilli()

	s.mu.Lock()
	defer s.mu.Unlock()
	code, err := s.newCodeLocked()
	if err != nil {
		return nil, "", "", newAPIError(500, "INTERNAL", "无法分配房间号，请重试。")
	}
	room := &Room{
		Code:       code,
		Version:    1,
		Status:     StatusWaiting,
		Turn:       SideBlack,
		Players:    map[string]*Player{side: {Name: clean, Kind: kind, Token: token, JoinedAt: now}},
		Moves:      make([]Move, 0),
		Chat:       make([]ChatMessage, 0),
		NextChatID: 1,
		CreatedAt:  now,
		UpdatedAt:  now,
		subs:       make(map[chan struct{}]struct{}),
	}
	s.rooms[code] = room
	s.persistLocked()
	return room.viewLocked(), side, token, nil
}

// JoinRoom seats a player, or returns the existing seat for a recognized token.
func (s *Store) JoinRoom(code, token, name, side, kind string) (*RoomView, string, string, *apiError) {
	code = normalizeCode(code)
	if code == "" {
		return nil, "", "", errRoomNotFound()
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, "", "", errRoomNotFound()
	}
	if token != "" {
		if existing := room.seatByToken(token); existing != "" {
			return room.viewLocked(), existing, token, nil
		}
	}
	if room.seatedCount() >= 2 {
		return nil, "", "", newAPIError(409, "ROOM_FULL", "这个房间的两个座位都已被占用。")
	}
	if room.Status == StatusFinished {
		return nil, "", "", newAPIError(409, "ROOM_FULL", "本局已经结束。")
	}
	clean, aerr := cleanName(name)
	if aerr != nil {
		return nil, "", "", aerr
	}
	kind, aerr = normalizeKind(kind)
	if aerr != nil {
		return nil, "", "", aerr
	}
	side, aerr = normalizeSide(side)
	if aerr != nil {
		return nil, "", "", aerr
	}
	if side == "" {
		if room.Players[SideBlack] == nil {
			side = SideBlack
		} else {
			side = SideWhite
		}
	}
	if room.Players[side] != nil {
		return nil, "", "", newAPIError(409, "SIDE_TAKEN", "这一方已经有玩家了。")
	}
	newToken, err := randomToken()
	if err != nil {
		return nil, "", "", newAPIError(500, "INTERNAL", "无法生成玩家凭证，请重试。")
	}
	room.Players[side] = &Player{Name: clean, Kind: kind, Token: newToken, JoinedAt: time.Now().UnixMilli()}
	if room.seatedCount() == 2 {
		room.Status = StatusPlaying
		room.Turn = SideBlack
	}
	s.commitLocked(room)
	return room.viewLocked(), side, newToken, nil
}

// MoveRoom validates and applies one stone placement.
func (s *Store) MoveRoom(code, token string, x, y int) (*RoomView, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, errRoomNotFound()
	}
	side := room.seatByToken(token)
	if side == "" {
		return nil, errUnauthorized()
	}
	if room.Status == StatusWaiting {
		return nil, newAPIError(409, "ROOM_NOT_READY", "等待另一位玩家加入后才能落子。")
	}
	if room.Status == StatusFinished {
		return nil, newAPIError(409, "GAME_OVER", "本局已经结束。")
	}
	if room.Turn != side {
		return nil, newAPIError(409, "NOT_YOUR_TURN", "现在不是你的回合。")
	}
	if !inBounds(x, y) {
		return nil, newAPIError(400, "OUT_OF_RANGE", fmt.Sprintf("坐标超出棋盘范围：x 和 y 都必须在 0 到 %d 之间。", BoardSize-1))
	}
	if room.board[y][x] != 0 {
		return nil, newAPIError(409, "CELL_OCCUPIED", "这个交叉点已经有棋子了。")
	}

	value := sideValue(side)
	room.board[y][x] = value
	now := time.Now().UnixMilli()
	move := Move{
		Seq:      len(room.Moves) + 1,
		X:        x,
		Y:        y,
		Side:     side,
		Player:   room.Players[side].Name,
		Notation: notation(x, y),
		Time:     now,
	}
	room.Moves = append(room.Moves, move)

	win, _ := room.winningLine(x, y, value)
	switch {
	case win:
		room.Status = StatusFinished
		room.Winner = side
		room.EndReason = "five"
		room.Turn = ""
	case len(room.Moves) >= BoardSize*BoardSize:
		room.Status = StatusFinished
		room.Winner = "draw"
		room.EndReason = "full"
		room.Turn = ""
	default:
		room.Turn = otherSide(side)
	}
	s.commitLocked(room)
	return room.viewLocked(), nil
}

// ChatRoom appends a chat message from a seated player.
func (s *Store) ChatRoom(code, token, text string) (*RoomView, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, errRoomNotFound()
	}
	side := room.seatByToken(token)
	if side == "" {
		return nil, errUnauthorized()
	}
	clean := strings.TrimSpace(text)
	if clean == "" {
		return nil, newAPIError(400, "EMPTY_MESSAGE", "消息不能为空。")
	}
	if utf8.RuneCountInString(clean) > maxChatRunes {
		return nil, newAPIError(400, "MESSAGE_TOO_LONG", fmt.Sprintf("消息不能超过 %d 个字符。", maxChatRunes))
	}
	player := room.Players[side]
	message := ChatMessage{
		ID:         room.NextChatID,
		PlayerName: player.Name,
		Side:       side,
		Kind:       player.Kind,
		Text:       clean,
		Time:       time.Now().UnixMilli(),
	}
	room.NextChatID++
	room.Chat = append(room.Chat, message)
	if len(room.Chat) > maxChatStored {
		room.Chat = room.Chat[len(room.Chat)-maxChatStored:]
	}
	s.commitLocked(room)
	return room.viewLocked(), nil
}

// ResignRoom ends a running game in favor of the other side.
func (s *Store) ResignRoom(code, token string) (*RoomView, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, errRoomNotFound()
	}
	side := room.seatByToken(token)
	if side == "" {
		return nil, errUnauthorized()
	}
	switch room.Status {
	case StatusWaiting:
		return nil, newAPIError(409, "ROOM_NOT_READY", "对局还没开始，无法认输。")
	case StatusFinished:
		return nil, newAPIError(409, "GAME_OVER", "本局已经结束。")
	}
	room.Status = StatusFinished
	room.Winner = otherSide(side)
	room.EndReason = "resign"
	room.Turn = ""
	s.commitLocked(room)
	return room.viewLocked(), nil
}

// RematchRoom resets a finished room for another round with the same seats.
func (s *Store) RematchRoom(code, token string) (*RoomView, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, errRoomNotFound()
	}
	if room.seatByToken(token) == "" {
		return nil, errUnauthorized()
	}
	if room.Status != StatusFinished {
		return nil, newAPIError(409, "GAME_NOT_FINISHED", "当前对局还没有结束。")
	}
	if room.seatedCount() < 2 {
		return nil, newAPIError(409, "NOT_ENOUGH_PLAYERS", "需要两位玩家才能再来一局。")
	}
	room.board = [BoardSize][BoardSize]int8{}
	room.Moves = make([]Move, 0)
	room.Winner = ""
	room.EndReason = ""
	room.Status = StatusPlaying
	room.Turn = SideBlack
	s.commitLocked(room)
	return room.viewLocked(), nil
}

// GetRoom returns the public state of one room.
func (s *Store) GetRoom(code string) (*RoomView, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	defer s.mu.Unlock()
	room := s.rooms[code]
	if room == nil {
		return nil, errRoomNotFound()
	}
	return room.viewLocked(), nil
}

// ListRooms returns rooms ordered by most recent activity.
func (s *Store) ListRooms(includeFinished bool) []RoomSummary {
	s.mu.Lock()
	defer s.mu.Unlock()
	summaries := make([]RoomSummary, 0, len(s.rooms))
	for _, room := range s.rooms {
		if !includeFinished && room.Status == StatusFinished {
			continue
		}
		summaries = append(summaries, room.summaryLocked())
	}
	sort.SliceStable(summaries, func(i, j int) bool {
		if summaries[i].UpdatedAt != summaries[j].UpdatedAt {
			return summaries[i].UpdatedAt > summaries[j].UpdatedAt
		}
		return summaries[i].Code < summaries[j].Code
	})
	return summaries
}

// RoomCount returns the number of rooms currently tracked.
func (s *Store) RoomCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.rooms)
}

// WaitRoom blocks until the room version moves past since, the timeout elapses,
// or ctx is canceled. A missing since is the caller's concern; since >= 0.
func (s *Store) WaitRoom(ctx context.Context, code string, since int64, timeout time.Duration) (*RoomView, bool, *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	room := s.rooms[code]
	if room == nil {
		s.mu.Unlock()
		return nil, false, errRoomNotFound()
	}
	if room.Version > since || timeout <= 0 {
		view := room.viewLocked()
		changed := room.Version > since
		s.mu.Unlock()
		return view, changed, nil
	}
	ch := make(chan struct{}, 1)
	room.subs[ch] = struct{}{}
	s.mu.Unlock()
	defer s.removeSub(code, ch)

	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case <-ch:
	case <-timer.C:
	case <-ctx.Done():
		return nil, false, nil
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	room = s.rooms[code]
	if room == nil {
		return nil, false, errRoomNotFound()
	}
	view := room.viewLocked()
	return view, room.Version > since, nil
}

// Subscribe returns a snapshot and a signal channel that fires on later changes.
// The caller must invoke cancel when it stops listening.
func (s *Store) Subscribe(code string) (*RoomView, <-chan struct{}, func(), *apiError) {
	code = normalizeCode(code)
	s.mu.Lock()
	room := s.rooms[code]
	if room == nil {
		s.mu.Unlock()
		return nil, nil, nil, errRoomNotFound()
	}
	ch := make(chan struct{}, 1)
	room.subs[ch] = struct{}{}
	view := room.viewLocked()
	s.mu.Unlock()

	var once sync.Once
	cancel := func() {
		once.Do(func() { s.removeSub(code, ch) })
	}
	return view, ch, cancel, nil
}
