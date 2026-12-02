package telemetry

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestRecordsWrittenExchangeThroughResponseBody(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "events.jsonl")
	scope := filepath.Join(dir, "scope.txt")
	started := make(chan struct{})
	release := make(chan struct{})
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/external" {
			w.WriteHeader(200)
			return
		}
		w.WriteHeader(429)
		w.(http.Flusher).Flush()
		close(started)
		<-release
		fmt.Fprint(w, "private-response")
	}))
	defer server.Close()
	if err := os.WriteFile(scope, []byte(server.URL+"/private-path\n"), 0600); err != nil {
		t.Fatal(err)
	}
	s := openLoadSink(path, scope, "katana")
	if s == nil {
		t.Fatal("no sink")
	}
	defer s.file.Close()
	client := &http.Client{Transport: &loadTransport{next: http.DefaultTransport, sink: s}}
	req, _ := http.NewRequest("GET", server.URL+"/private?token=private-secret", nil)
	req.Header.Set("Authorization", "private-header")
	observed := false
	trace := &httptrace.ClientTrace{GotFirstResponseByte: func() { observed = true }}
	response, err := client.Do(req.WithContext(httptrace.WithClientTrace(req.Context(), trace)))
	if err != nil {
		close(release)
		t.Fatal(err)
	}
	<-started
	before, err := os.ReadFile(path)
	if err != nil || len(before) != 0 {
		close(release)
		t.Fatalf("recorded before body finished: %s %v", before, err)
	}
	close(release)
	endedAfter := time.Now().UnixMicro()
	data, err := io.ReadAll(response.Body)
	if err != nil || string(data) != "private-response" || !observed {
		t.Fatalf("changed response or caller trace: %q, %v, %v", data, err, observed)
	}
	response.Body.Close()
	raw, err := os.ReadFile(path)
	if err != nil || strings.Contains(string(raw), "private") {
		t.Fatalf("unexpected serialized fields: %q %v", raw, err)
	}
	var event loadEvent
	if err := json.Unmarshal(raw, &event); err != nil || event.EndUs < endedAfter || event.StartUs > event.EndUs || event.Status == nil || *event.Status != 429 || event.Host != "127.0.0.1" || event.Outcome != "response" {
		t.Fatalf("event: %+v %v", event, err)
	}
	foreign, _ := url.Parse(server.URL)
	foreign.Host = strings.Replace(foreign.Host, "127.0.0.1", "localhost", 1)
	foreign.Path = "/external"
	ignored, err := client.Get(foreign.String())
	if err != nil {
		t.Fatal(err)
	}
	ignored.Body.Close()
	after, _ := os.ReadFile(path)
	if string(after) != string(raw) {
		t.Fatal("out-of-scope response was recorded")
	}
}

type loadFailureTransport struct{ write bool }

func (rt loadFailureTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if rt.write {
		httptrace.ContextClientTrace(r.Context()).WroteRequest(httptrace.WroteRequestInfo{})
	}
	return nil, io.ErrUnexpectedEOF
}

func TestFailuresBeforeAndAfterSending(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "events.jsonl")
	scope := filepath.Join(dir, "hosts.txt")
	if err := os.WriteFile(scope, []byte("site.example\n"), 0600); err != nil {
		t.Fatal(err)
	}
	s := openLoadSink(path, scope, "httpx")
	defer s.file.Close()
	req, _ := http.NewRequest("GET", "https://site.example/", nil)
	for _, written := range []bool{false, true} {
		tp := loadTransport{next: loadFailureTransport{written}, sink: s}
		if _, err := tp.RoundTrip(req); err != io.ErrUnexpectedEOF {
			t.Fatal("failure changed")
		}
	}
	raw, _ := os.ReadFile(path)
	var event loadEvent
	if err := json.Unmarshal(raw, &event); err != nil || event.ID == "" || event.Status != nil || event.Tool != "httpx" || event.Outcome != "failed" {
		t.Fatalf("expected exactly one failed written request: %q %v", raw, err)
	}
}

type loadTestTrip func(*http.Request) (*http.Response, error)

func (f loadTestTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

type loadTestBody struct{ cause error }

func (b loadTestBody) Read(p []byte) (int, error) { return 0, b.cause }
func (b loadTestBody) Close() error               { return b.cause }

func TestTimeoutsBodyFailuresAndMissingTrace(t *testing.T) {
	for _, item := range []struct {
		name   string
		cause  error
		status bool
		want   string
	}{
		{"transport-timeout", fmt.Errorf("wrapped: %w", context.DeadlineExceeded), false, "timeout"},
		{"body-timeout", &net.DNSError{IsTimeout: true}, true, "timeout"},
		{"truncated-body", io.ErrUnexpectedEOF, true, "failed"},
		{"no-write-trace", nil, true, ""},
	} {
		t.Run(item.name, func(t *testing.T) {
			dir := t.TempDir()
			scope := filepath.Join(dir, "hosts.txt")
			if err := os.WriteFile(scope, []byte("site.example"), 0600); err != nil {
				t.Fatal(err)
			}
			path := filepath.Join(dir, "events.jsonl")
			s := openLoadSink(path, scope, "httpx")
			defer s.file.Close()
			next := loadTestTrip(func(req *http.Request) (*http.Response, error) {
				if item.want != "" {
					httptrace.ContextClientTrace(req.Context()).WroteRequest(httptrace.WroteRequestInfo{})
				}
				if !item.status {
					return nil, item.cause
				}
				return &http.Response{StatusCode: 503, Body: loadTestBody{item.cause}}, nil
			})
			req, _ := http.NewRequest("GET", "https://site.example/", nil)
			trans := loadTransport{next: next, sink: s}
			resp, _ := trans.RoundTrip(req)
			if resp != nil {
				if item.cause != nil {
					_, _ = io.ReadAll(resp.Body)
				}
				_ = resp.Body.Close()
			}
			raw, _ := os.ReadFile(path)
			if item.want == "" {
				if _, err := os.Stat(path+".partial"); err != nil || len(raw) != 0 {
					t.Fatal("a response lacking write timing should mark coverage partial")
				}
				return
			}
			var event loadEvent
			if err := json.Unmarshal(raw, &event); err != nil || event.Outcome != item.want ||
				(item.status && (event.Status == nil || *event.Status != 503)) || (!item.status && event.Status != nil) {
				t.Fatalf("event %s: %v", raw, err)
			}
		})
	}
}
