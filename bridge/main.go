// Claude inbox bridge: a WhatsApp linked device (whatsmeow) that mirrors ONE group into a local
// SQLite inbox and lets the Python tools send messages and reactions to that group.
//
// It replaces the two things the "macapp" backend needs from a Mac: the WhatsApp Mac app (whose
// database poll_whatsapp.py reads) and WhatsApp Web in Chrome (through which Claude replies), and it
// is the only backend on Windows and Linux. Nothing else changes: poll_bridge.py prints the same JSON as
// poll_whatsapp.py, media lands in the same state/audio and state/media folders, and
// transcribe.py / reminders.py / pending.py are untouched.
//
// Hard rule, enforced here and not only in the prompt: the bridge records and sends in the
// configured group only. Every other chat is ignored on receive and refused on send.
//
//	bridge -group Claude -state ../state/bridge -listen 127.0.0.1:8765
//	bridge -pair-phone <country code><number>   (link with a code instead of scanning the QR; digits only, no +)
//
// HTTP API (loopback only). Every call except /health needs the header X-Bridge-Token with the content of
// <state>/api_token, and requests that come from a web page are refused (see guard):
//
//	GET  /health                 {"connected","logged_in","group","group_name","others","needs_pairing"}
//	GET  /messages?limit=N       last N stored messages (oldest first)
//	POST /send   {"text": "..."} send text to the group        -> {"id","ts","unread"}
//	POST /react  {"id": "...", "emoji": "👀"}  react to a message ("" removes) -> {"ok":true}
package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"mime"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/mdp/qrterminal/v3"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	waCommon "go.mau.fi/whatsmeow/proto/waCommon"
	waE2E "go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
	_ "modernc.org/sqlite" // pure Go: no C compiler needed on any OS
)

var (
	cfgGroupName  = flag.String("group", "Claude", "name of the WhatsApp group to mirror (must be the only one with that name)")
	cfgStateDir   = flag.String("state", "../state/bridge", "directory for the session store, the inbox database and media")
	cfgListen     = flag.String("listen", "127.0.0.1:8765", "loopback address for the HTTP API")
	cfgPairPhone  = flag.String("pair-phone", "", "pair with an 8-letter code for this phone number (digits, country code, no +) instead of a QR code")
	cfgDeviceName = flag.String("device-name", "Claude inbox bridge", "name shown under Linked devices on the phone")
	cfgMarkUnread = flag.Bool("mark-unread", true, "mark the group as unread on the phone after each text the bridge sends")
	cfgVerbose    = flag.Bool("v", false, "verbose whatsmeow logs")
)

type bridge struct {
	client    *whatsmeow.Client
	inbox     *sql.DB
	mediaRoot string // the project's state/ dir: media goes to state/media and state/audio

	mu        sync.RWMutex
	groupJID  types.JID
	groupName string
	others    []string // active participants that are not this account
	needsPair bool

	unreadMu sync.Mutex // one chat-state change at a time
}

// ---------- inbox store ----------

func openInbox(path string) (*sql.DB, error) {
	db, err := sql.Open("sqlite", "file:"+filepath.ToSlash(path)+"?_pragma=busy_timeout(5000)&_pragma=journal_mode(WAL)")
	if err != nil {
		return nil, err
	}
	_, err = db.Exec(`
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY, chat TEXT NOT NULL, sender TEXT, from_me INTEGER NOT NULL DEFAULT 0,
  ts INTEGER NOT NULL, type TEXT NOT NULL, text TEXT NOT NULL DEFAULT '',
  media_path TEXT, media_mime TEXT, media_seconds INTEGER, media_bytes INTEGER, media_title TEXT,
  quoted_id TEXT, inserted INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(chat, ts);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);`)
	return db, err
}

func (b *bridge) setMeta(key string, v any) {
	j, _ := json.Marshal(v)
	if _, err := b.inbox.Exec(`INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value`, key, string(j)); err != nil {
		log.Printf("meta %s: %v", key, err)
	}
}

type row struct {
	ID, Chat, Sender, Type, Text               string
	FromMe                                     bool
	TS                                         int64
	MediaPath, MediaMime, MediaTitle, QuotedID *string
	MediaSeconds, MediaBytes                   *int64
}

func (b *bridge) insert(r row) {
	_, err := b.inbox.Exec(`INSERT INTO messages(id,chat,sender,from_me,ts,type,text,media_path,media_mime,media_seconds,media_bytes,media_title,quoted_id,inserted)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(id) DO UPDATE SET text=excluded.text, media_path=COALESCE(excluded.media_path, messages.media_path),
  media_mime=COALESCE(excluded.media_mime, messages.media_mime), media_bytes=COALESCE(excluded.media_bytes, messages.media_bytes)`,
		r.ID, r.Chat, r.Sender, boolInt(r.FromMe), r.TS, r.Type, r.Text, r.MediaPath, r.MediaMime, r.MediaSeconds, r.MediaBytes, r.MediaTitle, r.QuotedID, time.Now().Unix())
	if err != nil {
		log.Printf("insert %s: %v", r.ID, err)
	}
}

func boolInt(v bool) int {
	if v {
		return 1
	}
	return 0
}

func sptr(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func iptr(v int64) *int64 { return &v }

// ---------- group resolution ----------

func (b *bridge) ownUsers() map[string]bool {
	m := map[string]bool{}
	if b.client.Store.ID != nil {
		m[b.client.Store.ID.User] = true
	}
	if !b.client.Store.LID.IsEmpty() {
		m[b.client.Store.LID.User] = true
	}
	return m
}

func (b *bridge) resolveGroup(ctx context.Context) error {
	groups, err := b.client.GetJoinedGroups(ctx)
	if err != nil {
		return err
	}
	var found []*types.GroupInfo
	for _, g := range groups {
		if g.Name == *cfgGroupName {
			found = append(found, g)
		}
	}
	if len(found) != 1 {
		return fmt.Errorf("expected exactly one group named %q, found %d", *cfgGroupName, len(found))
	}
	b.applyGroup(found[0])
	return nil
}

func (b *bridge) applyGroup(g *types.GroupInfo) {
	own := b.ownUsers()
	var others []string
	for _, p := range g.Participants {
		if own[p.JID.User] || (!p.LID.IsEmpty() && own[p.LID.User]) {
			continue
		}
		others = append(others, p.JID.String())
	}
	b.mu.Lock()
	b.groupJID = g.JID
	b.groupName = g.Name
	b.others = others
	b.mu.Unlock()
	b.setMeta("group_jid", g.JID.String())
	b.setMeta("group_name", g.Name)
	b.setMeta("others", others)
	ownList := []string{}
	for u := range own {
		ownList = append(ownList, u)
	}
	b.setMeta("own_users", ownList)
	b.setMeta("resolved_at", time.Now().Format(time.RFC3339))
	log.Printf("group %q = %s, other members: %v", g.Name, g.JID, others)
}

func (b *bridge) group() (types.JID, bool) {
	b.mu.RLock()
	defer b.mu.RUnlock()
	return b.groupJID, !b.groupJID.IsEmpty()
}

// ---------- messages ----------

func extFor(kind, mimeType, fileName string) string {
	if fileName != "" {
		if e := strings.ToLower(strings.TrimPrefix(filepath.Ext(fileName), ".")); e != "" && len(e) <= 5 {
			return e
		}
	}
	switch kind {
	case "audio":
		return "opus"
	case "image":
		if strings.Contains(mimeType, "png") {
			return "png"
		}
		return "jpg"
	case "video", "gif":
		return "mp4"
	case "sticker":
		return "webp"
	}
	if mimeType != "" {
		if exts, _ := mime.ExtensionsByType(strings.Split(mimeType, ";")[0]); len(exts) > 0 {
			return strings.TrimPrefix(exts[0], ".")
		}
	}
	return "bin"
}

func (b *bridge) saveMedia(ctx context.Context, id, kind, mimeType, fileName string, dm whatsmeow.DownloadableMessage) (*string, *int64) {
	dir := filepath.Join(b.mediaRoot, "media")
	if kind == "audio" {
		dir = filepath.Join(b.mediaRoot, "audio")
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		log.Printf("mkdir %s: %v", dir, err)
		return nil, nil
	}
	out := filepath.Join(dir, id+"."+extFor(kind, mimeType, fileName))
	if st, err := os.Stat(out); err == nil && st.Size() > 0 {
		return sptr(out), iptr(st.Size())
	}
	data, err := b.client.Download(ctx, dm)
	if err != nil {
		log.Printf("download %s (%s): %v", id, kind, err)
		return nil, nil
	}
	if err := os.WriteFile(out, data, 0o644); err != nil {
		log.Printf("write %s: %v", out, err)
		return nil, nil
	}
	return sptr(out), iptr(int64(len(data)))
}

func (b *bridge) handleMessage(ctx context.Context, info types.MessageInfo, msg *waE2E.Message, fromHistory bool) {
	gj, ok := b.group()
	if !ok || info.Chat != gj {
		return // only the configured group, ever
	}
	r := row{ID: info.ID, Chat: info.Chat.String(), Sender: info.Sender.String(), FromMe: info.IsFromMe, TS: info.Timestamp.Unix()}
	ci := func(c *waE2E.ContextInfo) {
		if c != nil && c.GetStanzaID() != "" {
			r.QuotedID = sptr(c.GetStanzaID())
		}
	}
	switch {
	case msg.GetConversation() != "":
		r.Type, r.Text = "text", msg.GetConversation()
	case msg.GetExtendedTextMessage() != nil:
		m := msg.GetExtendedTextMessage()
		r.Type, r.Text = "text", m.GetText()
		ci(m.GetContextInfo())
	case msg.GetImageMessage() != nil:
		m := msg.GetImageMessage()
		r.Type, r.Text, r.MediaMime = "image", m.GetCaption(), sptr(m.GetMimetype())
		r.MediaTitle = sptr(m.GetCaption())
		r.MediaPath, r.MediaBytes = b.saveMedia(ctx, info.ID, "image", m.GetMimetype(), "", m)
		ci(m.GetContextInfo())
	case msg.GetVideoMessage() != nil:
		m := msg.GetVideoMessage()
		kind := "video"
		if m.GetGifPlayback() {
			kind = "gif"
		}
		r.Type, r.Text, r.MediaMime = kind, m.GetCaption(), sptr(m.GetMimetype())
		r.MediaTitle = sptr(m.GetCaption())
		r.MediaSeconds = iptr(int64(m.GetSeconds()))
		r.MediaPath, r.MediaBytes = b.saveMedia(ctx, info.ID, kind, m.GetMimetype(), "", m)
		ci(m.GetContextInfo())
	case msg.GetAudioMessage() != nil:
		m := msg.GetAudioMessage()
		r.Type, r.MediaMime = "audio", sptr(m.GetMimetype())
		r.MediaSeconds = iptr(int64(m.GetSeconds()))
		r.MediaPath, r.MediaBytes = b.saveMedia(ctx, info.ID, "audio", m.GetMimetype(), "", m)
		ci(m.GetContextInfo())
	case msg.GetDocumentMessage() != nil:
		m := msg.GetDocumentMessage()
		r.Type, r.Text, r.MediaMime = "document", m.GetCaption(), sptr(m.GetMimetype())
		r.MediaTitle = sptr(m.GetFileName())
		r.MediaPath, r.MediaBytes = b.saveMedia(ctx, info.ID, "document", m.GetMimetype(), m.GetFileName(), m)
		ci(m.GetContextInfo())
	case msg.GetStickerMessage() != nil:
		m := msg.GetStickerMessage()
		r.Type, r.MediaMime = "sticker", sptr(m.GetMimetype())
		r.MediaPath, r.MediaBytes = b.saveMedia(ctx, info.ID, "sticker", m.GetMimetype(), "", m)
		ci(m.GetContextInfo())
	case msg.GetReactionMessage() != nil:
		m := msg.GetReactionMessage()
		r.Type, r.Text = "reaction", m.GetText()
		r.QuotedID = sptr(m.GetKey().GetID())
	case msg.GetLocationMessage() != nil:
		m := msg.GetLocationMessage()
		r.Type, r.Text = "location", fmt.Sprintf("%f,%f %s", m.GetDegreesLatitude(), m.GetDegreesLongitude(), m.GetName())
	case msg.GetContactMessage() != nil:
		r.Type, r.Text = "contact", msg.GetContactMessage().GetDisplayName()
	default:
		return // protocol messages, edits, polls, system notices: not tasks
	}
	b.insert(r)
	if !fromHistory {
		log.Printf("message %s %s from_me=%v %q", r.ID, r.Type, r.FromMe, trunc(r.Text, 60))
	}
}

func trunc(s string, n int) string {
	rs := []rune(s)
	if len(rs) <= n {
		return s
	}
	return string(rs[:n]) + "…"
}

func (b *bridge) eventHandler(evt any) {
	ctx := context.Background()
	switch e := evt.(type) {
	case *events.Message:
		b.handleMessage(ctx, e.Info, e.Message, false)
	case *events.HistorySync:
		gj, ok := b.group()
		if !ok {
			return
		}
		n := 0
		for _, conv := range e.Data.GetConversations() {
			if conv.GetID() != gj.String() {
				continue
			}
			for _, hm := range conv.GetMessages() {
				parsed, err := b.client.ParseWebMessage(gj, hm.GetMessage())
				if err != nil {
					continue
				}
				b.handleMessage(ctx, parsed.Info, parsed.Message, true)
				n++
			}
		}
		if n > 0 {
			log.Printf("history sync: stored %d group messages", n)
		}
	case *events.Connected, *events.PushNameSetting:
		if _, ok := b.group(); !ok {
			go func() {
				for i := 0; i < 10; i++ {
					if err := b.resolveGroup(ctx); err == nil {
						return
					} else {
						log.Printf("resolve group: %v (retry %d)", err, i+1)
					}
					time.Sleep(3 * time.Second)
				}
			}()
		}
	case *events.MarkChatAsRead:
		if gj, ok := b.group(); ok && e.JID == gj {
			log.Printf("group marked read=%v", e.Action.GetRead())
		}
	case *events.GroupInfo:
		if gj, ok := b.group(); ok && e.JID == gj {
			if gi, err := b.client.GetGroupInfo(ctx, gj); err == nil {
				b.applyGroup(gi)
			}
		}
	case *events.PairSuccess:
		log.Printf("paired as %s (%s)", e.ID, e.BusinessName+e.Platform)
		b.mu.Lock()
		b.needsPair = false
		b.mu.Unlock()
	case *events.LoggedOut:
		log.Printf("logged out by the phone (reason %v): delete %s and pair again", e.Reason, filepath.Join(*cfgStateDir, "whatsmeow.db"))
		b.mu.Lock()
		b.needsPair = true
		b.mu.Unlock()
	case *events.Disconnected:
		log.Printf("disconnected; whatsmeow reconnects by itself")
	}
}

// markUnread puts the unread dot on the group. Replies are sent from the user's own account, so WhatsApp never
// shows them as new by itself. msgID is the message just sent. Only the configured group is ever touched.
func (b *bridge) markUnread(gj types.JID, msgID types.MessageID, ts time.Time) error {
	b.unreadMu.Lock()
	defer b.unreadMu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	key := &waCommon.MessageKey{RemoteJID: proto.String(gj.String()), FromMe: proto.Bool(true), ID: proto.String(string(msgID))}
	return b.client.SendAppState(ctx, appstate.BuildMarkChatAsRead(gj, false, ts, key))
}

// ---------- HTTP API ----------

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

// loadToken returns the API token kept in <state>/api_token, creating it on the first run. The Python
// tools read the same file, so nothing has to be configured.
func loadToken(path string) (string, error) {
	if raw, err := os.ReadFile(path); err == nil {
		if t := strings.TrimSpace(string(raw)); len(t) >= 32 {
			return t, nil
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return "", err
	}
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	t := hex.EncodeToString(buf)
	return t, os.WriteFile(path, []byte(t+"\n"), 0o600)
}

// guard keeps web pages away from the API. Listening on loopback is not enough: any page open in a browser on
// this machine can POST to 127.0.0.1, and a text posted to the group is a task for Claude. So:
//   - a request with an Origin or Sec-Fetch-Site header comes from a browser and is refused;
//   - the Host must be a loopback name (a DNS name rebound to 127.0.0.1 is refused);
//   - everything except /health needs the token, which only local programs that can read the state folder have.
func guard(token string, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host := r.Host
		if h, _, err := net.SplitHostPort(host); err == nil {
			host = h
		}
		if r.Header.Get("Origin") != "" || r.Header.Get("Sec-Fetch-Site") != "" || (host != "127.0.0.1" && host != "localhost") {
			writeJSON(w, 403, map[string]any{"error": "requests from web pages are refused"})
			return
		}
		if r.URL.Path != "/health" && subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Bridge-Token")), []byte(token)) != 1 {
			writeJSON(w, 401, map[string]any{"error": "missing or wrong X-Bridge-Token (see state/bridge/api_token)"})
			return
		}
		next.ServeHTTP(w, r)
	})
}

func (b *bridge) serve(token string) {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		b.mu.RLock()
		out := map[string]any{
			"connected": b.client.IsConnected(), "logged_in": b.client.IsLoggedIn(),
			"group": b.groupJID.String(), "group_name": b.groupName, "others": b.others,
			"needs_pairing": b.needsPair || b.client.Store.ID == nil, "device": *cfgDeviceName,
		}
		b.mu.RUnlock()
		writeJSON(w, 200, out)
	})
	mux.HandleFunc("/messages", func(w http.ResponseWriter, r *http.Request) {
		gj, ok := b.group()
		if !ok {
			writeJSON(w, 503, map[string]any{"error": "group not resolved yet"})
			return
		}
		limit := 20
		fmt.Sscanf(r.URL.Query().Get("limit"), "%d", &limit)
		rows, err := b.inbox.Query(`SELECT id,sender,from_me,ts,type,text,media_path,media_mime,media_seconds,media_bytes,media_title,quoted_id
			FROM (SELECT * FROM messages WHERE chat=? ORDER BY ts DESC LIMIT ?) ORDER BY ts ASC`, gj.String(), limit)
		if err != nil {
			writeJSON(w, 500, map[string]any{"error": err.Error()})
			return
		}
		defer rows.Close()
		var out []map[string]any
		for rows.Next() {
			var id, sender, typ, text string
			var fromMe int
			var ts int64
			var mp, mm, mt, q sql.NullString
			var ms, mb sql.NullInt64
			if err := rows.Scan(&id, &sender, &fromMe, &ts, &typ, &text, &mp, &mm, &ms, &mb, &mt, &q); err != nil {
				continue
			}
			out = append(out, map[string]any{"id": id, "sender": sender, "from_me": fromMe == 1, "ts": ts, "type": typ, "text": text,
				"media_path": nullStr(mp), "media_mime": nullStr(mm), "media_seconds": nullInt(ms), "media_bytes": nullInt(mb), "media_title": nullStr(mt), "quoted_id": nullStr(q)})
		}
		if out == nil {
			out = []map[string]any{}
		}
		writeJSON(w, 200, out)
	})
	mux.HandleFunc("/send", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeJSON(w, 405, map[string]any{"error": "POST"})
			return
		}
		var req struct {
			Text string `json:"text"`
		}
		if err := json.NewDecoder(io.LimitReader(r.Body, 1<<20)).Decode(&req); err != nil || strings.TrimSpace(req.Text) == "" {
			writeJSON(w, 400, map[string]any{"error": "body must be {\"text\": \"...\"}"})
			return
		}
		gj, ok := b.group()
		if !ok {
			writeJSON(w, 503, map[string]any{"error": "group not resolved yet"})
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
		defer cancel()
		resp, err := b.client.SendMessage(ctx, gj, &waE2E.Message{Conversation: proto.String(req.Text)})
		if err != nil {
			writeJSON(w, 502, map[string]any{"error": err.Error()})
			return
		}
		sender := ""
		if b.client.Store.ID != nil {
			sender = b.client.Store.ID.String()
		}
		b.insert(row{ID: resp.ID, Chat: gj.String(), Sender: sender, FromMe: true, TS: resp.Timestamp.Unix(), Type: "text", Text: req.Text})
		log.Printf("sent %s %q", resp.ID, trunc(req.Text, 60))
		out := map[string]any{"id": resp.ID, "ts": resp.Timestamp.Unix()}
		if *cfgMarkUnread {
			// The message is already out: a failure here is reported, never turned into a failed send.
			err := b.markUnread(gj, resp.ID, resp.Timestamp)
			out["unread"] = err == nil
			if err != nil {
				log.Printf("mark unread: %v", err)
			}
		}
		writeJSON(w, 200, out)
	})
	mux.HandleFunc("/react", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeJSON(w, 405, map[string]any{"error": "POST"})
			return
		}
		var req struct {
			ID    string `json:"id"`
			Emoji string `json:"emoji"`
		}
		if err := json.NewDecoder(io.LimitReader(r.Body, 1<<16)).Decode(&req); err != nil || req.ID == "" {
			writeJSON(w, 400, map[string]any{"error": "body must be {\"id\": \"...\", \"emoji\": \"👀\"}"})
			return
		}
		gj, ok := b.group()
		if !ok {
			writeJSON(w, 503, map[string]any{"error": "group not resolved yet"})
			return
		}
		var sender string
		var fromMe int
		err := b.inbox.QueryRow(`SELECT sender, from_me FROM messages WHERE id=? AND chat=?`, req.ID, gj.String()).Scan(&sender, &fromMe)
		if err != nil {
			writeJSON(w, 404, map[string]any{"error": "unknown message id in this group"})
			return
		}
		senderJID := *b.client.Store.ID
		if fromMe == 0 {
			if j, err := types.ParseJID(sender); err == nil {
				senderJID = j
			}
		}
		ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
		defer cancel()
		msg := b.client.BuildReaction(gj, senderJID, types.MessageID(req.ID), req.Emoji)
		if _, err := b.client.SendMessage(ctx, gj, msg); err != nil {
			writeJSON(w, 502, map[string]any{"error": err.Error()})
			return
		}
		log.Printf("reaction %q on %s", req.Emoji, req.ID)
		writeJSON(w, 200, map[string]any{"ok": true, "id": req.ID, "emoji": req.Emoji})
	})
	srv := &http.Server{Addr: *cfgListen, Handler: guard(token, mux), ReadHeaderTimeout: 5 * time.Second}
	log.Printf("API on http://%s", *cfgListen)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("http: %v (is another copy of the bridge still running?)", err)
	}
}

func nullStr(v sql.NullString) any {
	if v.Valid {
		return v.String
	}
	return nil
}

func nullInt(v sql.NullInt64) any {
	if v.Valid {
		return v.Int64
	}
	return nil
}

// pairClientDisplay is the browser/OS label the phone shows for a phone-number pairing.
func pairClientDisplay() string {
	switch runtime.GOOS {
	case "darwin":
		return "Chrome (macOS)"
	case "windows":
		return "Chrome (Windows)"
	default:
		return "Chrome (Linux)"
	}
}

// ---------- main ----------

func main() {
	flag.Parse()
	log.SetFlags(log.Ldate | log.Ltime)
	if !strings.HasPrefix(*cfgListen, "127.0.0.1:") && !strings.HasPrefix(*cfgListen, "localhost:") {
		log.Fatal("-listen must be a loopback address")
	}
	stateDir, err := filepath.Abs(*cfgStateDir)
	if err != nil {
		log.Fatal(err)
	}
	if err := os.MkdirAll(stateDir, 0o755); err != nil {
		log.Fatal(err)
	}
	ctx := context.Background()

	level := "WARN"
	if *cfgVerbose {
		level = "DEBUG"
	}
	store.SetOSInfo(*cfgDeviceName, [3]uint32{1, 0, 0})
	container, err := sqlstore.New(ctx, "sqlite", "file:"+filepath.ToSlash(filepath.Join(stateDir, "whatsmeow.db"))+"?_pragma=foreign_keys(1)&_pragma=busy_timeout(5000)", waLog.Stdout("Store", level, false))
	if err != nil {
		log.Fatalf("session store: %v", err)
	}
	device, err := container.GetFirstDevice(ctx)
	if err != nil {
		log.Fatalf("device: %v", err)
	}
	inbox, err := openInbox(filepath.Join(stateDir, "inbox.db"))
	if err != nil {
		log.Fatalf("inbox: %v", err)
	}

	b := &bridge{client: whatsmeow.NewClient(device, waLog.Stdout("WA", level, false)), inbox: inbox, mediaRoot: filepath.Dir(stateDir)}
	b.client.AddEventHandler(b.eventHandler)

	// Reuse the last known group so history-sync events right after a restart are not lost.
	var gjStr, gname string
	if err := inbox.QueryRow(`SELECT value FROM meta WHERE key='group_jid'`).Scan(&gjStr); err == nil {
		_ = json.Unmarshal([]byte(gjStr), &gjStr)
		if j, err := types.ParseJID(gjStr); err == nil {
			_ = inbox.QueryRow(`SELECT value FROM meta WHERE key='group_name'`).Scan(&gname)
			_ = json.Unmarshal([]byte(gname), &gname)
			b.mu.Lock()
			b.groupJID, b.groupName = j, gname
			b.mu.Unlock()
		}
	}

	token, err := loadToken(filepath.Join(stateDir, "api_token"))
	if err != nil {
		log.Fatalf("api token: %v", err)
	}
	go b.serve(token)

	if b.client.Store.ID == nil {
		b.mu.Lock()
		b.needsPair = true
		b.mu.Unlock()
		fmt.Fprintln(os.Stderr, "Not linked yet. On the phone: WhatsApp → Settings → Linked devices → Link a device.")
		// The server hands out a handful of pairing refs per connection (one QR code each, ~20 s apart) and
		// then drops the connection. A phone code is requested ONCE per connection (every new request
		// invalidates the previous code), and when the refs run out we reconnect and print a fresh code,
		// until the phone confirms or the user stops the process.
	pairing:
		for attempt := 1; ; attempt++ {
			qrChan, _ := b.client.GetQRChannel(ctx)
			if err := b.client.Connect(); err != nil {
				log.Fatalf("connect: %v", err)
			}
			codeShown := false
			for evt := range qrChan {
				switch evt.Event {
				case "code":
					if *cfgPairPhone != "" {
						if codeShown {
							continue
						}
						code, err := b.client.PairPhone(ctx, *cfgPairPhone, true, whatsmeow.PairClientChrome, pairClientDisplay())
						if err != nil {
							log.Fatalf("pair-phone: %v", err)
						}
						codeShown = true
						fmt.Fprintf(os.Stderr, "\nOn the phone choose \"Link with phone number instead\" and enter this code (valid about 2 minutes):\n\n    %s\n\n", code)
					} else {
						fmt.Fprint(os.Stderr, "\nScan this QR code with the phone (it refreshes every ~20 s):\n\n")
						qrterminal.GenerateHalfBlock(evt.Code, qrterminal.L, os.Stderr)
					}
				case "success":
					fmt.Fprintln(os.Stderr, "Linked. The first history sync may take a minute.")
					break pairing
				case "timeout":
					log.Printf("pairing refs exhausted (attempt %d); reconnecting for a fresh code", attempt)
					b.client.Disconnect()
					time.Sleep(2 * time.Second)
					continue pairing
				default:
					log.Printf("pairing: %s", evt.Event)
				}
			}
			if b.client.Store.ID != nil {
				break
			}
			log.Printf("pairing channel closed without success; retrying")
			b.client.Disconnect()
			time.Sleep(2 * time.Second)
		}
	} else {
		if err := b.client.Connect(); err != nil {
			log.Fatalf("connect: %v", err)
		}
		log.Printf("connecting as %s", b.client.Store.ID)
	}

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	<-sig
	log.Print("shutting down")
	b.client.Disconnect()
	_ = inbox.Close()
}
