package main

import (
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"strings"
	"testing"
)

// 这些测试跑在开发机上（GOOS 不限），只测纯函数与配置组装，
// 不碰注册表、不发网络包。

func TestTrEnglishAndChinese(t *testing.T) {
	old := langEN
	defer func() { langEN = old }()

	langEN = true
	if got := tr("配置已保存到:"); got != "config saved to:" {
		t.Fatalf("en: got %q", got)
	}
	if got := tr("这句话不在字典里"); got != "这句话不在字典里" {
		t.Fatalf("unknown string must pass through, got %q", got)
	}
	if got := tr(""); got != "" {
		t.Fatalf("empty must stay empty, got %q", got)
	}
	if got := tr("检查 %s\n"); got != "checking %s\n" {
		t.Fatalf("format string: got %q", got)
	}

	langEN = false
	if got := tr("配置已保存到:"); got != "配置已保存到:" {
		t.Fatalf("zh: got %q", got)
	}
}

func TestTrDoesNotTouchNonStrings(t *testing.T) {
	old := langEN
	defer func() { langEN = old }()
	langEN = true
	args := trArgs([]any{"配置已保存到:", 42, true})
	if args[0].(string) != "config saved to:" {
		t.Fatalf("string arg not translated: %v", args[0])
	}
	if args[1].(int) != 42 || args[2].(bool) != true {
		t.Fatalf("non-string args changed: %v", args)
	}
}

func TestNormalizePin(t *testing.T) {
	cases := map[string]string{
		"":                     "",
		"AB:CD:EF":             "abcdef",
		"ab cd ef":             "abcdef",
		"  abcdef  ":           "abcdef",
		"aa:bb:cc:dd:ee:ff:00": "aabbccddeeff00",
	}
	for in, want := range cases {
		if got := normalizePin(in); got != want {
			t.Fatalf("normalizePin(%q)=%q want %q", in, got, want)
		}
	}
}

func TestFmtPinGroups(t *testing.T) {
	p := "0123456789abcdef0123456789abcdef"
	got := fmtPin(p)
	if !strings.Contains(got, ":") {
		t.Fatalf("expected grouped fingerprint, got %q", got)
	}
	if fmtPin("") == "" {
		// 空指纹允许返回占位，但不许 panic
		t.Log("empty pin returns empty-ish string")
	}
}

func TestNormBase(t *testing.T) {
	if got := normBase("192.168.1.23:8080", 8080); got != "http://192.168.1.23:8080" {
		t.Fatalf("host:port -> %q", got)
	}
	if got := normBase("192.168.1.23", 8080); got != "http://192.168.1.23:8080" {
		t.Fatalf("host -> %q", got)
	}
	if got := normBase("https://uncle-pc:8443/", 8080); got != "https://uncle-pc:8443" {
		t.Fatalf("trailing slash -> %q", got)
	}
	if got := normBase("   ", 8080); got != "" {
		t.Fatalf("blank -> %q", got)
	}
}

func TestBaseURL(t *testing.T) {
	if got := baseURL(cfg{Base: "http://127.0.0.1:8080"}); got != "http://127.0.0.1:8080/v1" {
		t.Fatalf("no /v1 -> %q", got)
	}
	if got := baseURL(cfg{Base: "http://127.0.0.1:8080/v1"}); got != "http://127.0.0.1:8080/v1" {
		t.Fatalf("already /v1 -> %q", got)
	}
	if got := baseURL(cfg{Base: "http://127.0.0.1:8080/v1/"}); got != "http://127.0.0.1:8080/v1" {
		t.Fatalf("double slash -> %q", got)
	}
}

func TestIsHTTPS(t *testing.T) {
	if !isHTTPS("https://x:8080") || isHTTPS("http://x:8080") {
		t.Fatal("isHTTPS misclassifies")
	}
}

// 三档证书信任：plain / CA / pin。这里只验组装，不联网。
func TestTLSForModes(t *testing.T) {
	// HTTP 不需要 tls.Config
	tc, err := tlsFor(cfg{Base: "http://127.0.0.1:8080"})
	if err != nil || tc != nil {
		t.Fatalf("plain http should give nil,nil; got %v,%v", tc, err)
	}

	// 指了 CA 但文件不存在 -> 必须报错（不许静默降级）
	if _, err := tlsFor(cfg{Base: "https://h:8443", CAFile: "/nonexistent/ca.pem"}); err == nil {
		t.Fatal("missing CA file must fail, not fall back")
	}

	// pin 档：必须保留 InsecureSkipVerify + VerifyConnection（否则链验证会挡掉自签）
	tc, err = tlsFor(cfg{Base: "https://h:8443", Pin: "aa:bb:cc"})
	if err != nil || tc == nil {
		t.Fatalf("pin mode: %v %v", tc, err)
	}
	if !tc.InsecureSkipVerify || tc.VerifyConnection == nil {
		t.Fatal("pin mode must use fingerprint check")
	}
	if tc.MinVersion < tls.VersionTLS12 {
		t.Fatalf("min TLS version too low: %x", tc.MinVersion)
	}

	// pin 档下：证书对不上必须报错，对得上必须通过
	leaf := &x509.Certificate{Subject: pkix.Name{CommonName: "relay"}}
	st := tls.ConnectionState{PeerCertificates: []*x509.Certificate{leaf}}
	if err := tc.VerifyConnection(st); err == nil {
		t.Fatal("wrong fingerprint must be rejected")
	}
	good := certPin(leaf)
	tc2, _ := tlsFor(cfg{Base: "https://h:8443", Pin: good})
	if err := tc2.VerifyConnection(st); err != nil {
		t.Fatalf("matching fingerprint must pass, got %v", err)
	}

	// 没给证书时必须报错，不许当成"通过"
	if err := tc2.VerifyConnection(tls.ConnectionState{}); err == nil {
		t.Fatal("missing peer certificate must be rejected")
	}

	// 系统根档：不 pin、不给 CA -> 走完整校验（不许 InsecureSkipVerify）
	tc3, err := tlsFor(cfg{Base: "https://h:8443"})
	if err != nil || tc3 == nil {
		t.Fatalf("system roots mode: %v %v", tc, err)
	}
	if tc3.InsecureSkipVerify {
		t.Fatal("system-roots mode must verify the chain")
	}
}
