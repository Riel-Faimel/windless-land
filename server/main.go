package main

import (
	"context"
	"embed"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

//go:embed web
var webFiles embed.FS

func main() {
	addr := flag.String("addr", "127.0.0.1:47901", "listen address; use 0.0.0.0:47901 to accept LAN players")
	dataDir := flag.String("data", "data", "directory holding rooms.json")
	showVersion := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Println("yam-gomoku " + serverVersion)
		return
	}

	static, err := fs.Sub(webFiles, "web")
	if err != nil {
		log.Fatalf("yam-gomoku: embedded web assets: %v", err)
	}
	store, err := NewStore(*dataDir)
	if err != nil {
		log.Fatalf("yam-gomoku: load state: %v", err)
	}

	server := &http.Server{
		Addr:              *addr,
		Handler:           newHandler(store, static),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       90 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdownCtx)
	}()

	log.Printf("yam-gomoku %s listening on http://%s (data: %s, rooms loaded: %d)",
		serverVersion, *addr, *dataDir, store.RoomCount())
	if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("yam-gomoku: %v", err)
	}
}
