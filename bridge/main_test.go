package main

import (
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"
)

func TestGuard(t *testing.T) {
	h := guard("secret", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) }))
	cases := []struct {
		name, path, host string
		headers          map[string]string
		want             int
	}{
		{"health without token", "/health", "127.0.0.1:8765", nil, 200},
		{"send with token", "/send", "127.0.0.1:8765", map[string]string{"X-Bridge-Token": "secret"}, 200},
		{"send without token", "/send", "127.0.0.1:8765", nil, 401},
		{"send with wrong token", "/send", "127.0.0.1:8765", map[string]string{"X-Bridge-Token": "nope"}, 401},
		{"messages without token", "/messages", "localhost:8765", nil, 401},
		{"web page", "/send", "127.0.0.1:8765", map[string]string{"X-Bridge-Token": "secret", "Origin": "https://example.com"}, 403},
		{"web page, health", "/health", "127.0.0.1:8765", map[string]string{"Sec-Fetch-Site": "cross-site"}, 403},
		{"rebound DNS name", "/health", "evil.example:8765", nil, 403},
	}
	for _, c := range cases {
		r := httptest.NewRequest("POST", c.path, nil)
		r.Host = c.host
		for k, v := range c.headers {
			r.Header.Set(k, v)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != c.want {
			t.Errorf("%s: got %d, want %d", c.name, w.Code, c.want)
		}
	}
}

func TestLoadToken(t *testing.T) {
	p := filepath.Join(t.TempDir(), "api_token")
	a, err := loadToken(p)
	if err != nil || len(a) != 64 {
		t.Fatalf("first run: %q, %v", a, err)
	}
	if b, err := loadToken(p); err != nil || b != a {
		t.Fatalf("second run changed the token: %v", err)
	}
}
