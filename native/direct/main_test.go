package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/pion/webrtc/v4"
)

func TestInvalidOfferTerminatesWithoutLeakingInput(t *testing.T) {
	for _, input := range []string{
		`{"op":"send","data":"AA=="}`,
		`{"op":"offer","sdp":"private-canary","ice_servers":[]}`,
		`{"op":"offer","sdp":"private-canary","ice_servers":["turn:user:pass@example.test"]}`,
		`{"op":"offer","sdp":"private-canary","unknown":"forbidden"}`,
		strings.Repeat("X", 128<<10),
	} {
		var stdout bytes.Buffer
		status := run(strings.NewReader(input+"\n"), &stdout, peerSettings())
		if status != 2 || stdout.String() != "{\"op\":\"closed\"}\n" {
			t.Fatalf("expected generic invalid-input termination, got status %d and %q", status, stdout.String())
		}
	}
}

func TestSendCommandRejectsOversizedChunks(t *testing.T) {
	body, err := json.Marshal(struct {
		Op   string `json:"op"`
		Data []byte `json:"data"`
	}{Op: "send", Data: bytes.Repeat([]byte("x"), (16<<10)+1)})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := parseSend(body); err == nil {
		t.Fatal("accepted an oversized DataChannel chunk")
	}
}

func TestSidecarOrderedBinaryRoundTrip(t *testing.T) {
	settings := peerSettings()
	settings.SetIncludeLoopbackCandidate(true)
	settings.SetInterfaceFilter(func(name string) bool {
		adapter, err := net.InterfaceByName(name)
		return err == nil && adapter.Flags&net.FlagLoopback != 0
	})
	api := webrtc.NewAPI(webrtc.WithSettingEngine(settings))
	remote, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	defer remote.Close()
	channel, err := remote.CreateDataChannel("sma-direct", nil)
	if err != nil {
		t.Fatal(err)
	}
	received := make(chan []byte, 2)
	channel.OnMessage(func(message webrtc.DataChannelMessage) {
		received <- bytes.Clone(message.Data)
	})
	offer, err := remote.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	gathered := webrtc.GatheringCompletePromise(remote)
	if err := remote.SetLocalDescription(offer); err != nil {
		t.Fatal(err)
	}
	select {
	case <-gathered:
	case <-time.After(8 * time.Second):
		t.Fatal("loopback offer gathering did not finish")
	}

	stdinRead, stdin := io.Pipe()
	stdout, stdoutWrite := io.Pipe()
	defer stdin.Close()
	defer stdout.Close()
	defer stdinRead.Close()
	defer stdoutWrite.Close()
	done := make(chan int, 1)
	go func() {
		defer stdoutWrite.Close()
		done <- run(stdinRead, stdoutWrite, settings)
	}()
	decoder := json.NewDecoder(stdout)
	encoder := json.NewEncoder(stdin)
	if err := encoder.Encode(map[string]any{"op": "offer", "sdp": remote.LocalDescription().SDP}); err != nil {
		t.Fatal(err)
	}
	read := func(kind string) struct {
		Op   string
		SDP  string
		Data []byte
	} {
		t.Helper()
		var value struct {
			Op   string
			SDP  string
			Data []byte
		}
		errs := make(chan error, 1)
		go func() { errs <- decoder.Decode(&value) }()
		select {
		case err := <-errs:
			if err != nil || value.Op != kind {
				t.Fatalf("sidecar event = %q, error = %v, expected %q", value.Op, err, kind)
			}
		case <-time.After(12 * time.Second):
			t.Fatalf("missing sidecar event %q", kind)
		}
		return value
	}
	answer := read("answer")
	if err := remote.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: answer.SDP}); err != nil {
		t.Fatal(err)
	}
	read("open")
	toHost := [][]byte{{0, 5, 195, 32, 255}, bytes.Repeat([]byte{177}, 16<<10)}
	for _, expected := range toHost {
		if err := channel.Send(expected); err != nil {
			t.Fatal(err)
		}
		if got := read("message").Data; !bytes.Equal(got, expected) {
			t.Fatal("host did not receive the exact binary message")
		}
	}
	for _, expected := range [][]byte{{4, 0, 8}, bytes.Repeat([]byte{88}, 16<<10)} {
		if err := encoder.Encode(map[string]any{"op": "send", "data": expected}); err != nil {
			t.Fatal(err)
		}
		select {
		case got := <-received:
			if !bytes.Equal(got, expected) {
				t.Fatal("peer did not receive the exact binary message")
			}
		case <-time.After(5 * time.Second):
			t.Fatal("missing remote binary message")
		}
	}
	if err := stdin.Close(); err != nil {
		t.Fatal(err)
	}
	read("closed")
	select {
	case status := <-done:
		if status != 0 {
			t.Fatalf("closing stdin returned status %d", status)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("sidecar did not close after stdin EOF")
	}
}
