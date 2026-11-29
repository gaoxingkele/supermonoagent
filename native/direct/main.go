// The optional Direct responder carries binary records over one WebRTC peer.
// Its owner supplies an authenticated offer and controls application authorization.
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	"github.com/pion/ice/v4"
	"github.com/pion/logging"
	"github.com/pion/stun/v4"
	"github.com/pion/webrtc/v4"
)

const (
	channelLabel      = "sma-direct"
	maxSDP            = 64 << 10
	maxControlLine    = 128 << 10
	maxChunk          = 16 << 10
	maxBuffered       = 1 << 20
	negotiationWindow = 10 * time.Second
)

var errInvalidControl = errors.New("invalid direct control")

type offerCommand struct {
	Op         string   `json:"op"`
	SDP        string   `json:"sdp"`
	ICEServers []string `json:"ice_servers"`
}

type event struct {
	Op      string `json:"op"`
	SDP     string `json:"sdp,omitempty"`
	Data    []byte `json:"data,omitempty"`
	channel *webrtc.DataChannel
}

func decodeCommand(data []byte, target any) bool {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	return decoder.Decode(target) == nil && decoder.Decode(new(any)) == io.EOF
}

func parseOffer(data []byte) (webrtc.SessionDescription, webrtc.Configuration, error) {
	var command offerCommand
	if !decodeCommand(data, &command) || command.Op != "offer" ||
		len(command.SDP) == 0 || len(command.SDP) > maxSDP || len(command.ICEServers) > 4 {
		return webrtc.SessionDescription{}, webrtc.Configuration{}, errInvalidControl
	}
	offer := webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: command.SDP}
	parsed, err := offer.Unmarshal()
	if err != nil || len(parsed.MediaDescriptions) != 1 {
		return webrtc.SessionDescription{}, webrtc.Configuration{}, errInvalidControl
	}
	media := parsed.MediaDescriptions[0].MediaName
	if media.Media != "application" || strings.Join(media.Protos, "/") != "UDP/DTLS/SCTP" ||
		len(media.Formats) != 1 || media.Formats[0] != "webrtc-datachannel" {
		return webrtc.SessionDescription{}, webrtc.Configuration{}, errInvalidControl
	}
	config := webrtc.Configuration{}
	for _, raw := range command.ICEServers {
		if len(raw) > 256 || strings.ContainsAny(raw, "@/?#\\") ||
			strings.IndexFunc(raw, func(r rune) bool { return unicode.IsControl(r) || unicode.IsSpace(r) }) >= 0 {
			return webrtc.SessionDescription{}, webrtc.Configuration{}, errInvalidControl
		}
		uri, err := stun.ParseURI(raw)
		if err != nil || uri.Scheme != stun.SchemeTypeSTUN || uri.Proto != stun.ProtoTypeUDP ||
			uri.Host == "" || uri.Port < 1 || uri.Port > 65535 {
			return webrtc.SessionDescription{}, webrtc.Configuration{}, errInvalidControl
		}
		config.ICEServers = append(config.ICEServers, webrtc.ICEServer{URLs: []string{raw}})
	}
	return offer, config, nil
}

func parseSend(line []byte) ([]byte, error) {
	var command struct {
		Op   string `json:"op"`
		Data []byte `json:"data"`
	}
	if !decodeCommand(line, &command) || command.Op != "send" || len(command.Data) == 0 || len(command.Data) > maxChunk {
		return nil, errInvalidControl
	}
	return command.Data, nil
}

func peerSettings() webrtc.SettingEngine {
	settings := webrtc.SettingEngine{LoggerFactory: &logging.DefaultLoggerFactory{
		Writer: io.Discard, DefaultLogLevel: logging.LogLevelDisabled,
	}}
	settings.SetICEMulticastDNSMode(ice.MulticastDNSModeQueryOnly)
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4, webrtc.NetworkTypeUDP6})
	return settings
}

func observePeer(peer *webrtc.PeerConnection, events chan<- event, stopped chan<- int) {
	stop := func(status int) {
		select {
		case stopped <- status:
		default:
		}
	}
	emit := func(value event) {
		select {
		case events <- value:
		default:
			stop(1)
		}
	}
	var accepted atomic.Bool
	peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		switch state {
		case webrtc.PeerConnectionStateClosed, webrtc.PeerConnectionStateDisconnected:
			stop(0)
		case webrtc.PeerConnectionStateFailed:
			stop(1)
		}
	})
	peer.OnDataChannel(func(channel *webrtc.DataChannel) {
		if channel.Label() != channelLabel || channel.Protocol() != "" || !channel.Ordered() ||
			channel.Negotiated() || channel.MaxPacketLifeTime() != nil || channel.MaxRetransmits() != nil ||
			!accepted.CompareAndSwap(false, true) {
			stop(1)
			return
		}
		var opened sync.Once
		onOpen := func() {
			opened.Do(func() { emit(event{Op: "open", channel: channel}) })
		}
		channel.OnOpen(onOpen)
		channel.OnClose(func() { stop(0) })
		channel.OnError(func(error) { stop(1) })
		channel.OnMessage(func(message webrtc.DataChannelMessage) {
			if message.IsString || len(message.Data) == 0 || len(message.Data) > maxChunk {
				stop(1)
				return
			}
			onOpen()
			emit(event{Op: "message", Data: bytes.Clone(message.Data)})
		})
	})
}

func readCommands(scanner *bufio.Scanner, outgoing chan<- []byte, stopped chan<- int, done <-chan struct{}) {
	for scanner.Scan() {
		payload, err := parseSend(scanner.Bytes())
		if err != nil {
			select {
			case stopped <- 2:
			default:
			}
			return
		}
		select {
		case outgoing <- payload:
		case <-done:
			return
		}
	}
	status := 0
	if scanner.Err() != nil {
		status = 2
	}
	select {
	case stopped <- status:
	default:
	}
}

func run(input io.Reader, output io.Writer, settings webrtc.SettingEngine) int {
	encoder := json.NewEncoder(output)
	defer encoder.Encode(event{Op: "closed"})
	scanner := bufio.NewScanner(input)
	scanner.Buffer(make([]byte, 4096), maxControlLine)
	if !scanner.Scan() {
		if scanner.Err() != nil {
			return 2
		}
		return 0
	}
	offer, config, err := parseOffer(scanner.Bytes())
	if err != nil {
		return 2
	}
	peer, err := webrtc.NewAPI(webrtc.WithSettingEngine(settings), webrtc.WithMediaEngine(&webrtc.MediaEngine{})).NewPeerConnection(config)
	if err != nil {
		return 1
	}
	defer peer.Close()
	timeout := time.NewTimer(negotiationWindow)
	defer timeout.Stop()
	deadline := timeout.C
	events := make(chan event, 32)
	stopped := make(chan int, 1)
	outgoing := make(chan []byte)
	done := make(chan struct{})
	defer close(done)
	observePeer(peer, events, stopped)
	go readCommands(scanner, outgoing, stopped, done)

	if err := peer.SetRemoteDescription(offer); err != nil {
		return 2
	}
	answer, err := peer.CreateAnswer(nil)
	if err != nil {
		return 1
	}
	gathered := webrtc.GatheringCompletePromise(peer)
	if err := peer.SetLocalDescription(answer); err != nil {
		return 1
	}
	select {
	case <-gathered:
	case status := <-stopped:
		return status
	case <-deadline:
		return 1
	}
	local := peer.LocalDescription()
	if local == nil || len(local.SDP) == 0 || len(local.SDP) > maxSDP ||
		encoder.Encode(event{Op: "answer", SDP: local.SDP}) != nil {
		return 1
	}

	var channel *webrtc.DataChannel
	for {
		select {
		case value := <-events:
			if value.Op == "open" {
				channel = value.channel
				timeout.Stop()
				deadline = nil
			}
			if err := encoder.Encode(value); err != nil {
				return 1
			}
		case payload := <-outgoing:
			if channel == nil {
				return 2
			}
			if channel.BufferedAmount() > maxBuffered-uint64(len(payload)) || channel.Send(payload) != nil {
				return 1
			}
		case status := <-stopped:
			return status
		case <-deadline:
			return 1
		}
	}
}

func main() {
	if len(os.Args) != 1 {
		_ = json.NewEncoder(os.Stdout).Encode(event{Op: "closed"})
		os.Exit(2)
	}
	os.Exit(run(os.Stdin, os.Stdout, peerSettings()))
}
