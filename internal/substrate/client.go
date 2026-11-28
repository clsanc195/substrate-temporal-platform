// Package substrate is a small client for Agent Substrate, used from inside the
// cluster. It talks to two endpoints:
//
//   - the control plane (ate-api-server, gRPC), to manage an actor's lifecycle;
//     authenticated with a projected ServiceAccount token.
//   - the ingress router (atenet-router, HTTPS), to send requests to an actor;
//     authenticated with a pod certificate (mTLS).
//
// Substrate's own convenience client lives under internal/ in its module and
// cannot be imported, so this reimplements the dial logic on top of the
// generated stubs.
package substrate

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	ateapi "go.ate.dev/substrate/api/ateapi/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
)

type Config struct {
	// Control plane.
	APIEndpoint   string // e.g. dns:///api.ate-system.svc:443
	APIServerName string // e.g. api.ate-system.svc
	TokenFile     string // projected ServiceAccount token, audience api.ate-system.svc

	// Ingress router.
	RouterURL        string // e.g. https://atenet-router.ate-system.svc
	RouterServerName string // e.g. atenet-router.ate-system.svc
	CredentialBundle string // PEM file: private key followed by the certificate chain

	// CAFile is the servicedns trust bundle that signs both serving certificates.
	CAFile string
}

func ConfigFromEnv() Config {
	dir := envOr("ATE_CREDENTIALS_DIR", "/var/run/ate")
	return Config{
		APIEndpoint:      envOr("ATE_API_ENDPOINT", "dns:///api.ate-system.svc:443"),
		APIServerName:    envOr("ATE_API_SERVER_NAME", "api.ate-system.svc"),
		TokenFile:        dir + "/token",
		RouterURL:        envOr("ATE_ROUTER_URL", "https://atenet-router.ate-system.svc"),
		RouterServerName: envOr("ATE_ROUTER_SERVER_NAME", "atenet-router.ate-system.svc"),
		CredentialBundle: dir + "/credential-bundle.pem",
		CAFile:           dir + "/ca.crt",
	}
}

func envOr(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

type Client struct {
	Control ateapi.ControlClient
	conn    *grpc.ClientConn
	http    *http.Client
	cfg     Config
}

func New(cfg Config) (*Client, error) {
	conn, err := grpc.NewClient(cfg.APIEndpoint,
		grpc.WithTransportCredentials(credentials.NewTLS(&tls.Config{
			MinVersion: tls.VersionTLS13,
			ServerName: cfg.APIServerName,
			// The kubelet rotates the trust bundle file, so verify against a
			// freshly-read pool on every handshake instead of caching it.
			InsecureSkipVerify: true, // replaced by VerifyConnection below
			VerifyConnection:   verifyWith(cfg.CAFile, cfg.APIServerName),
		})),
		grpc.WithPerRPCCredentials(tokenFile(cfg.TokenFile)),
		// The api Service is headless: spread calls across replicas.
		grpc.WithDefaultServiceConfig(`{"loadBalancingConfig": [{"round_robin":{}}]}`),
	)
	if err != nil {
		return nil, fmt.Errorf("dial ate-api-server: %w", err)
	}

	tr := &http.Transport{
		TLSClientConfig: &tls.Config{
			MinVersion:         tls.VersionTLS12,
			ServerName:         cfg.RouterServerName,
			InsecureSkipVerify: true, // replaced by VerifyConnection below
			VerifyConnection:   verifyWith(cfg.CAFile, cfg.RouterServerName),
			// Reread the pod certificate on every handshake; it is short-lived.
			GetClientCertificate: func(*tls.CertificateRequestInfo) (*tls.Certificate, error) {
				pem, err := os.ReadFile(cfg.CredentialBundle)
				if err != nil {
					return nil, fmt.Errorf("read pod certificate: %w", err)
				}
				cert, err := tls.X509KeyPair(pem, pem)
				if err != nil {
					return nil, fmt.Errorf("parse pod certificate: %w", err)
				}
				return &cert, nil
			},
		},
		ForceAttemptHTTP2:   true,
		IdleConnTimeout:     30 * time.Second,
		TLSHandshakeTimeout: 10 * time.Second,
	}

	return &Client{
		Control: ateapi.NewControlClient(conn),
		conn:    conn,
		http:    &http.Client{Transport: tr},
		cfg:     cfg,
	}, nil
}

func (c *Client) Close() { _ = c.conn.Close() }

// CallActor sends one HTTP request to an actor through the router. The router
// picks the actor from the ate-target-actor header and resumes it first if it
// is suspended.
func (c *Client) CallActor(ctx context.Context, atespace, actor, method, path string, body []byte) (int, []byte, error) {
	var rdr io.Reader
	if body != nil {
		rdr = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(c.cfg.RouterURL, "/")+path, rdr)
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("ate-target-actor", atespace+"/"+actor)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	out, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	return resp.StatusCode, out, err
}

// verifyWith returns a VerifyConnection callback that checks the peer's chain
// against the CA file as it is on disk right now.
func verifyWith(caFile, serverName string) func(tls.ConnectionState) error {
	return func(cs tls.ConnectionState) error {
		pem, err := os.ReadFile(caFile)
		if err != nil {
			return fmt.Errorf("read trust bundle: %w", err)
		}
		roots := x509.NewCertPool()
		if !roots.AppendCertsFromPEM(pem) {
			return fmt.Errorf("trust bundle %s holds no certificates", caFile)
		}
		if len(cs.PeerCertificates) == 0 {
			return fmt.Errorf("server presented no certificate")
		}
		inter := x509.NewCertPool()
		for _, c := range cs.PeerCertificates[1:] {
			inter.AddCert(c)
		}
		_, err = cs.PeerCertificates[0].Verify(x509.VerifyOptions{
			Roots: roots, Intermediates: inter, DNSName: serverName,
		})
		return err
	}
}

// tokenFile sends the ServiceAccount token as a bearer token, rereading the
// file on every call because the kubelet refreshes it.
type tokenFile string

func (t tokenFile) GetRequestMetadata(context.Context, ...string) (map[string]string, error) {
	b, err := os.ReadFile(string(t))
	if err != nil {
		return nil, fmt.Errorf("read ServiceAccount token: %w", err)
	}
	return map[string]string{"authorization": "Bearer " + strings.TrimSpace(string(b))}, nil
}

func (tokenFile) RequireTransportSecurity() bool { return true }
