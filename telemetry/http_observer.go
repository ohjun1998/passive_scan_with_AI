// This file is also embedded in both upstream tools by install_http_tool.py.
// It delegates to the original transports and never initiates a request.
package telemetry

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type loadEvent struct {
	ID      string `json:"id"`
	Tool    string `json:"tool"`
	Host    string `json:"host"`
	StartUs int64  `json:"startUs"`
	EndUs   int64  `json:"endUs"`
	Status  *int   `json:"status"`
	Outcome string `json:"outcome"`
}

type loadSink struct {
	file    *os.File
	path    string
	tool    string
	prefix  string
	hosts   map[string]bool
	serial  atomic.Uint64
	failure sync.Once
}

func (s *loadSink) incomplete() {
	s.failure.Do(func() {
		_ = os.WriteFile(s.path+".partial", nil, 0600)
		fmt.Fprintln(os.Stderr, "request load: some request timings could not be recorded")
	})
}

func openLoadSink(path, scope, tool string) *loadSink {
	if path == "" || (tool != "katana" && tool != "httpx") {
		return nil
	}
	s := &loadSink{path: path, tool: tool, hosts: make(map[string]bool)}
	f, err := os.Open(scope)
	if err != nil {
		s.incomplete()
		return nil
	}
	defer f.Close()
	lines := bufio.NewScanner(f)
	lines.Buffer(make([]byte, 4096), 1024*1024)
	for lines.Scan() {
		value := strings.TrimSpace(lines.Text())
		if !strings.Contains(value, "://") {
			value = "//" + value
		}
		u, err := url.Parse(value)
		if err == nil && u.User == nil && u.Hostname() != "" {
			s.hosts[strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))] = true
		}
	}
	var random [12]byte
	if _, err := rand.Read(random[:]); err != nil || lines.Err() != nil {
		s.incomplete()
		return nil
	}
	s.prefix = hex.EncodeToString(random[:])
	s.file, err = os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600)
	if err != nil {
		s.incomplete()
		return nil
	}
	return s
}

var loadOnce sync.Once
var activeLoadSink *loadSink

func observeHTTPClients(clients ...*http.Client) {
	loadOnce.Do(func() {
		activeLoadSink = openLoadSink(os.Getenv("REQUEST_LOAD_FILE"), os.Getenv("REQUEST_LOAD_SCOPE_FILE"), os.Getenv("REQUEST_LOAD_TOOL"))
	})
	if activeLoadSink == nil {
		return
	}
	for _, client := range clients {
		if client == nil {
			continue
		}
		if _, alreadyWrapped := client.Transport.(*loadTransport); alreadyWrapped {
			continue
		}
		next := client.Transport
		if next == nil {
			next = http.DefaultTransport
		}
		client.Transport = &loadTransport{next: next, sink: activeLoadSink}
	}
}

type loadTransport struct {
	next http.RoundTripper
	sink *loadSink
}

func (t *loadTransport) CloseIdleConnections() {
	if closer, ok := t.next.(interface{ CloseIdleConnections() }); ok {
		closer.CloseIdleConnections()
	}
}

func (t *loadTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	host := strings.ToLower(strings.TrimSuffix(req.URL.Hostname(), "."))
	if !t.sink.hosts[host] {
		return t.next.RoundTrip(req)
	}
	// Record after the HTTP request was written. DNS, TLS setup and connection
	// queue time before a write do not count toward the target's HTTP concurrency.
	var sent atomic.Int64
	trace := &httptrace.ClientTrace{WroteRequest: func(info httptrace.WroteRequestInfo) {
		if info.Err == nil {
			sent.CompareAndSwap(0, time.Now().UnixMicro())
		}
	}}
	resp, err := t.next.RoundTrip(req.WithContext(httptrace.WithClientTrace(req.Context(), trace)))
	var done sync.Once
	finish := func(cause error) {
		done.Do(func() {
			end := time.Now().UnixMicro()
			start := sent.Load()
			if start == 0 {
				if resp != nil {
					t.sink.incomplete()
				}
				return
			}
			var status *int
			if resp != nil {
				code := resp.StatusCode
				status = &code
			}
			event := loadEvent{ID: fmt.Sprintf("%s-%d", t.sink.prefix, t.sink.serial.Add(1)),
				Tool: t.sink.tool, Host: host, StartUs: start, EndUs: end, Status: status, Outcome: "response"}
			if cause != nil || status == nil {
				event.Outcome = "failed"
				var networkError net.Error
				if errors.Is(cause, context.DeadlineExceeded) || (errors.As(cause, &networkError) && networkError.Timeout()) {
					event.Outcome = "timeout"
				}
			}
			data, marshalErr := json.Marshal(event)
			if marshalErr != nil {
				t.sink.incomplete()
				return
			}
			if _, writeErr := t.sink.file.Write(append(data, '\n')); writeErr != nil {
				t.sink.incomplete()
			}
		})
	}
	if err != nil || resp == nil || resp.Body == nil || resp.Body == http.NoBody {
		finish(err)
		return resp, err
	}
	body := &loadBody{reader: resp.Body, finish: finish}
	// Preserve protocol upgrade behavior for callers that can write to the connection.
	if writer, ok := resp.Body.(io.Writer); ok {
		resp.Body = struct {
			io.ReadCloser
			io.Writer
		}{body, writer}
	} else {
		resp.Body = body
	}
	return resp, err
}

type loadBody struct {
	reader io.ReadCloser
	finish func(error)
}

func (b *loadBody) Read(p []byte) (int, error) {
	n, err := b.reader.Read(p)
	if errors.Is(err, io.EOF) {
		b.finish(nil)
	} else if err != nil {
		b.finish(err)
	}
	return n, err
}

func (b *loadBody) Close() error {
	err := b.reader.Close()
	if errors.Is(err, io.EOF) {
		b.finish(nil)
	} else {
		b.finish(err)
	}
	return err
}
