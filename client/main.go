package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

const version = "1.3.0"

// ---------------------------------------------------------------- 界面语言
// MR_LANG=zh / zh-CN 用中文；其它（含默认 en）用英文。
// 只影响人看的提示，不影响配置格式、环境变量名、网络行为。
var langEN = func() bool {
	v := strings.ToLower(strings.TrimSpace(os.Getenv("MR_LANG")))
	return v == "" || !strings.HasPrefix(v, "zh")
}()

// 中文原句 -> 英文。格式串在 fmt 之前替换，%s/%d 原样对应。
var enMap = map[string]string{
	"  证书指纹没变：%s\n":           "  Certificate fingerprint unchanged: %s\n",
	"     已信任指纹 %s\n":         "     trusted fingerprint %s\n",
	"     这次收到   %s\n":        "     received now      %s\n",
	"     证书主体   %s\n":        "     subject           %s\n",
	"     有效期     %s → %s\n":  "     validity          %s -> %s\n",
	"     签发者     %s\n":       "     issuer            %s\n",
	"  !! 这台中继的证书换了，或者有人在冒充它": "  !! This relay's certificate changed, or someone is impersonating it",
	"     要是在 Ubuntu 上刚重跑过 sudo model-relay tls on，这是正常的换证书：": "     If you just re-ran sudo model-relay tls on, this is a normal renewal:",
	"     否则先别连，先问清楚那台机器谁在动。":                                 "     Otherwise do not connect: first find out who is touching that machine.",
	"  这台中继用的是 HTTPS 自签证书。自签没有公共 CA 可验，":                      "  This relay uses a self-signed HTTPS certificate. There is no public CA to check it,",
	"  所以这里把它的证书指纹打出来，你确认一次，以后只认这一把。":                         "  so here is its fingerprint: confirm once, and this exact certificate is trusted from then on.",
	"  对一眼：在 Ubuntu 上跑  sudo model-relay cert  看是不是同一串。":      "  Compare: on the Ubuntu box run  sudo model-relay cert  and check it matches.",
	"  客户端配置有问题：":                                             "  Client config is broken:",
	"  [3/4] 跳过：拿不到模型名":                                       "  [3/4] skipped: cannot get the model name",
	"用法: modelrelay init -base 192.168.1.23:8080 -token 你的令牌": "usage: modelrelay init -base 192.168.1.23:8080 -token YOUR_TOKEN",
	"      https 中继：加 -ca 你的CA.pem（推荐）或让它问你要不要信任指纹":           "      https relay: add -ca your-ca.pem (recommended) or let it ask about pinning",
	"CA 证书读不到:":                                               "cannot read CA cert:",
	"\n没有信任证书，配置没保存：":                                         "\nno trust established, config not saved:",
	"写配置失败:":                                                  "failed to write config:",
	"配置已保存到:":                                                 "config saved to:",
	"证书校验 : 用指定 CA 完整校验（":                                     "TLS check : full verification against the given CA (",
	"证书校验 : 指纹固定":                                             "TLS check : fingerprint pinned",
	"证书校验 : 系统根证书（自签会失败，需要先 trust）":                           "TLS check : system roots (self-signed fails; run trust first)",
	"（已同时写入系统环境变量，新开的程序会自动读到）":                                "(also written to your user environment variables; newly started programs pick it up)",
	"把上面两行填进 Cherry Studio / ChatBox / Cline 之类的":             "Put the two lines above into Cherry Studio / ChatBox / Cline or similar",
	"「OpenAI 兼容」设置里就能用了。":                                     "under their \"OpenAI compatible\" settings and it works.",
	"想再验一遍：modelrelay check":                                  "Re-check anytime: modelrelay check",
	"还没配对。直接双击 modelrelay.exe 走向导，或先跑 modelrelay init。":       "Not paired yet. Double-click modelrelay.exe for the wizard, or run modelrelay init.",
	"检查 %s\n":     "checking %s\n",
	"\n%d 项没过。\n": "\n%d check(s) failed.\n",
	"HTTPS 自签证书需要先确认一次指纹：modelrelay trust": "self-signed HTTPS needs a one-time fingerprint confirmation: modelrelay trust",
	"\n全部通过，可以用了。":                         "\nall checks passed, ready to use.",
	"还没配对。":                                "not paired yet.",
	"当前是 HTTP，没有证书要管。":                     "currently plain HTTP, no certificate involved.",
	"当前用指定 CA 校验（":                         "currently verifying against the given CA (",
	"要换回指纹固定：modelrelay init -base":        "to switch back to pinning: modelrelay init -base",
	"连不上:":          "cannot connect:",
	"指纹没变，不用重新确认：":  "fingerprint unchanged, no need to re-confirm:",
	"  已信任指纹":       "  trusted fingerprint",
	"  当前证书   %s\n": "  current cert      %s\n",
	"\n没信任，配置没改。":   "\nnot trusted, config unchanged.",
	"\n已信任：":        "\ntrusted:",
	"配置文件:":         "config file:",
	"CA 证书 :":       "CA cert  :",
	"证书指纹:":         "fingerprint:",
	"证书校验: 系统根证书（自签会连不上，先 modelrelay trust）": "TLS check: system roots (self-signed will fail; run trust first)",
	"=== model-relay 配对向导 v%s ===\n\n":       "=== model-relay setup wizard v%s ===\n\n",
	"[1/3] 找中继...":        "[1/3] finding the relay...",
	"      先扫局域网（约 2 秒）":  "      scanning the LAN first (~2s)",
	"      找到了：":          "      found:",
	"        0) 都不是，我手动输": "        0) none of these, I'll type it",
	"      局域网里没扫到（可能是远程连接，或者中继不在同一网段）":            "      nothing on the LAN (maybe remote, or the relay is on another subnet)",
	"      远程接入：填舅舅那台机器的 Tailscale 名字或地址":          "      remote: enter the Tailscale name or address of the Ubuntu box",
	"      例如  uncle-pc  或  100.88.12.34":          "      e.g.  uncle-pc  or  100.88.12.34",
	"      中继开了 HTTPS 就写成 https://uncle-pc:8080":   "      if the relay uses HTTPS write https://uncle-pc:8080",
	"没填地址，退出。":                                     "no address given, exiting.",
	"[2/3] 输令牌（Ubuntu 上跑 model-relay token 能看到）":   "[2/3] token (see: model-relay token on the Ubuntu box)",
	"没填令牌，退出。":                                     "no token given, exiting.",
	"\n证书这关没过：":                                    "\ncertificate step failed:",
	"没有信任它，配置没保存。":                                 "not trusted, config not saved.",
	"[3/3] 试一下通不通...":                              "[3/3] testing connectivity...",
	"\n有 %d 项没过。地址或令牌大概有一个不对。\n":                   "\n%d check(s) failed. The address or the token is probably wrong.\n",
	"改一下再试：modelrelay init -base <地址> -token <令牌>": "fix and retry: modelrelay init -base <address> -token <token>",
	"\n按回车退出...":                                   "\nPress Enter to exit...",
	"  确认信任这把证书 (y/N)":                             "  Trust this certificate? (y/N)",
	"  信任这把证书 (y/N)":                               "  Trust this certificate? (y/N)",
	"      选一个":                                    "      pick one",
	"      地址":                                     "      address",
	"      令牌":                                     "      token",
	"读不到 CA 证书 %s：%v":                              "cannot read CA cert %s: %v",
	"%s 里没有能用的 PEM 证书":                             "%s contains no usable PEM certificate",
	"服务器没给证书":                                      "the server sent no certificate",
	"证书指纹对不上：\n" +
		"      已信任 %s\n      这次收到 %s\n" +
		"      （真是换了证书就 modelrelay trust 重新确认；不是就别连）": "certificate fingerprint mismatch:\n" +
		"      trusted %s\n      received now %s\n" +
		"      (if the cert really was renewed run modelrelay trust; if not, do not connect)",
	"地址看不懂：%s":          "cannot parse address: %s",
	"连不上 %s 的 HTTPS：%v": "cannot reach HTTPS at %s: %v",
	"证书指纹不匹配":           "certificate fingerprint does not match",
	"没有确认，取消":           "not confirmed, cancelled",
}

func tr(s string) string {
	if !langEN || s == "" {
		return s
	}
	if v, ok := enMap[s]; ok {
		return v
	}
	return s
}

func trArgs(a []any) []any {
	out := make([]any, len(a))
	for i, v := range a {
		if s, ok := v.(string); ok {
			out[i] = tr(s)
		} else {
			out[i] = v
		}
	}
	return out
}

// say 系列 = fmt 系列 + 英文模式下翻一层文案
func sayln(a ...any)          { fmt.Println(trArgs(a)...) }
func sayp(a ...any)           { fmt.Print(trArgs(a)...) }
func sayf(f string, a ...any) { fmt.Printf(tr(f), a...) }

// ---------------------------------------------------------------- 证书信任
// 三档，从紧到松：
//   1) ca_file：给了 CA（PEM）就按它验整条链 + 验主机名，跟浏览器一个标准
//   2) pin    ：证书指纹固定。自签证书没法验链，就认"这一把证书本身"
//   3) 都没给 ：走系统根证书，完整校验（自签会直接失败，这是正确的失败）
//
// 以前那版无条件 InsecureSkipVerify 已经删掉了：加密 != 认对了人。
// 现在的 pin 是先把证书拿下来、把指纹打给用户看、用户确认后才记住，
// 以后每次连接都比对指纹，对不上就断，不静默接受。

type cfg struct {
	Base   string `json:"base"`
	Token  string `json:"token"`
	Model  string `json:"model"`
	CAFile string `json:"ca_file,omitempty"` // 指定 CA 证书（PEM 路径）
	Pin    string `json:"pin,omitempty"`     // sha256(叶子证书 DER) 的 hex，小写
}

func certPin(c *x509.Certificate) string {
	sum := sha256.Sum256(c.Raw)
	return hex.EncodeToString(sum[:])
}

// 显示用：把 hex 打成 AB:CD:... 让人好对
func fmtPin(pin string) string {
	p := normalizePin(pin)
	if len(p) < 2 {
		return p
	}
	var b strings.Builder
	for i := 0; i < len(p); i += 2 {
		if i > 0 {
			b.WriteByte(':')
		}
		b.WriteString(strings.ToUpper(p[i : i+2]))
	}
	return b.String()
}

// 用户粘进来的指纹可能带冒号、大写，统一成小写裸 hex
func normalizePin(s string) string {
	s = strings.ToLower(strings.TrimSpace(s))
	s = strings.ReplaceAll(s, ":", "")
	s = strings.ReplaceAll(s, " ", "")
	return s
}

func isHTTPS(base string) bool {
	return strings.HasPrefix(strings.ToLower(base), "https://")
}

func tlsFor(c cfg) (*tls.Config, error) {
	if !isHTTPS(c.Base) {
		return nil, nil
	}
	if c.CAFile != "" {
		pem, err := os.ReadFile(c.CAFile)
		if err != nil {
			return nil, fmt.Errorf(tr("读不到 CA 证书 %s：%v"), c.CAFile, err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, fmt.Errorf(tr("%s 里没有能用的 PEM 证书"), c.CAFile)
		}
		// 完整校验：链 + 主机名，一个都不省
		return &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}, nil
	}
	if c.Pin != "" {
		want := normalizePin(c.Pin)
		return &tls.Config{
			MinVersion: tls.VersionTLS12,
			// 自签证书没有可信链可验，这里不验链（只为能把握手做完），
			// 真正认身份的是下面这把指纹：不一致就返回错误，连接直接断。
			InsecureSkipVerify: true,
			VerifyConnection: func(cs tls.ConnectionState) error {
				if len(cs.PeerCertificates) == 0 {
					return fmt.Errorf(tr("服务器没给证书"))
				}
				got := certPin(cs.PeerCertificates[0])
				if subtle.ConstantTimeCompare([]byte(got), []byte(want)) != 1 {
					return fmt.Errorf(tr("证书指纹对不上：\n"+
						"      已信任 %s\n      这次收到 %s\n"+
						"      （真是换了证书就 modelrelay trust 重新确认；不是就别连）"),
						fmtPin(want), fmtPin(got))
				}
				return nil
			},
		}, nil
	}
	return &tls.Config{MinVersion: tls.VersionTLS12}, nil
}

func newClient(timeout time.Duration, c cfg) (*http.Client, error) {
	tl, err := tlsFor(c)
	if err != nil {
		return nil, err
	}
	tr := &http.Transport{}
	if tl != nil {
		tr.TLSClientConfig = tl
	}
	return &http.Client{Timeout: timeout, Transport: tr}, nil
}

// fetchCert 只为"把指纹打给人看"而连一次：这一步不做任何数据交换，
// 所以这里跳过校验是安全的（跳过的是这一眼，不是以后每次）。
func fetchCert(base string) (*x509.Certificate, error) {
	u, err := url.Parse(base)
	if err != nil || u.Hostname() == "" {
		return nil, fmt.Errorf(tr("地址看不懂：%s"), base)
	}
	addr := u.Host
	if u.Port() == "" {
		addr = net.JoinHostPort(u.Hostname(), "443")
	}
	d := &net.Dialer{Timeout: 10 * time.Second}
	conn, err := tls.DialWithDialer(d, "tcp", addr,
		&tls.Config{InsecureSkipVerify: true, MinVersion: tls.VersionTLS12})
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	st := conn.ConnectionState()
	if len(st.PeerCertificates) == 0 {
		return nil, fmt.Errorf(tr("服务器没给证书"))
	}
	return st.PeerCertificates[0], nil
}

// pinHTTPS：https 且还没信任过就把指纹打出来让用户确认；已信任就只核对。
// 证书变了返回错误，不自动接受。
func pinHTTPS(c cfg, quietWhenSame bool) (cfg, error) {
	if !isHTTPS(c.Base) || c.CAFile != "" {
		return c, nil
	}
	cert, err := fetchCert(c.Base)
	if err != nil {
		return c, fmt.Errorf(tr("连不上 %s 的 HTTPS：%v"), c.Base, err)
	}
	got := certPin(cert)

	if c.Pin != "" {
		if subtle.ConstantTimeCompare([]byte(normalizePin(c.Pin)), []byte(got)) == 1 {
			if !quietWhenSame {
				sayf("  证书指纹没变：%s\n", fmtPin(got))
			}
			return c, nil
		}
		fmt.Println()
		sayln("  !! 这台中继的证书换了，或者有人在冒充它")
		sayf("     已信任指纹 %s\n", fmtPin(normalizePin(c.Pin)))
		sayf("     这次收到   %s\n", fmtPin(got))
		sayf("     证书主体   %s\n", cert.Subject.String())
		sayf("     有效期     %s → %s\n",
			cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
		fmt.Println()
		sayln("     要是在 Ubuntu 上刚重跑过 sudo model-relay tls on，这是正常的换证书：")
		fmt.Println("       modelrelay trust")
		sayln("     否则先别连，先问清楚那台机器谁在动。")
		return c, fmt.Errorf(tr("证书指纹不匹配"))
	}

	fmt.Println()
	sayln("  这台中继用的是 HTTPS 自签证书。自签没有公共 CA 可验，")
	sayln("  所以这里把它的证书指纹打出来，你确认一次，以后只认这一把。")
	sayf("     证书主体   %s\n", cert.Subject.String())
	sayf("     签发者     %s\n", cert.Issuer.String())
	sayf("     有效期     %s → %s\n",
		cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
	fmt.Printf("     SHA-256    %s\n", fmtPin(got))
	fmt.Println()
	sayln("  对一眼：在 Ubuntu 上跑  sudo model-relay cert  看是不是同一串。")
	ans := ask(tr("  确认信任这把证书 (y/N)"), "n")
	if a := strings.ToLower(strings.TrimSpace(ans)); a != "y" && a != "yes" {
		return c, fmt.Errorf(tr("没有确认，取消"))
	}
	c.Pin = got
	return c, nil
}

// ---------------------------------------------------------------- 配置
func cfgPath() string {
	d, err := os.UserConfigDir()
	if err != nil {
		d = "."
	}
	d = filepath.Join(d, "model-relay")
	os.MkdirAll(d, 0o700)
	return filepath.Join(d, "config.json")
}

func loadCfg() cfg {
	var c cfg
	if b, err := os.ReadFile(cfgPath()); err == nil {
		json.Unmarshal(b, &c)
	}
	return c
}

func saveCfg(c cfg) error {
	b, _ := json.MarshalIndent(c, "", "  ")
	return os.WriteFile(cfgPath(), b, 0o600)
}

var stdin = bufio.NewReader(os.Stdin)

func readLine() string {
	s, _ := stdin.ReadString('\n')
	return strings.TrimSpace(s)
}

func ask(prompt, def string) string {
	fmt.Print(prompt)
	if def != "" {
		fmt.Printf(" [%s]", def)
	}
	fmt.Print(": ")
	s := readLine()
	if s == "" {
		return def
	}
	return s
}

// 把 192.168.1.5 / pc.local / http://x:8080 统一成 http://host:port
func normBase(s string, port int) string {
	s = strings.TrimSpace(strings.TrimRight(s, "/"))
	if s == "" {
		return ""
	}
	if !strings.Contains(s, "://") {
		if _, _, err := net.SplitHostPort(s); err == nil {
			return "http://" + s
		}
		return fmt.Sprintf("http://%s:%d", s, port)
	}
	return s
}

func baseURL(c cfg) string {
	b := strings.TrimRight(c.Base, "/")
	if strings.HasSuffix(b, "/v1") {
		return b
	}
	return b + "/v1"
}

// ---------------------------------------------------------------- 局域网发现
func localNets() []net.IP {
	var out []net.IP
	ifaces, _ := net.Interfaces()
	for _, ifc := range ifaces {
		if ifc.Flags&net.FlagUp == 0 || ifc.Flags&net.FlagLoopback != 0 {
			continue
		}
		addrs, _ := ifc.Addrs()
		for _, a := range addrs {
			ipn, ok := a.(*net.IPNet)
			if !ok {
				continue
			}
			if ip4 := ipn.IP.To4(); ip4 != nil && !ip4.IsLoopback() && !ip4.IsLinkLocalUnicast() {
				out = append(out, ip4)
			}
		}
	}
	return out
}

// 扫本机所在的 /24 段，找端口上回 {"ok":true,...} 的中继
func scan(port int, timeout time.Duration) []string {
	var mu sync.Mutex
	var found []string
	seen := map[string]bool{}
	var hosts []string
	for _, ip := range localNets() {
		for i := 1; i <= 254; i++ {
			p := make(net.IP, 4)
			copy(p, ip)
			p[3] = byte(i)
			s := p.String()
			if s == ip.String() || seen[s] {
				continue
			}
			seen[s] = true
			hosts = append(hosts, s)
		}
	}
	var wg sync.WaitGroup
	sem := make(chan struct{}, 128)
	cl := &http.Client{Timeout: timeout}
	for _, h := range hosts {
		wg.Add(1)
		sem <- struct{}{}
		go func(h string) {
			defer wg.Done()
			defer func() { <-sem }()
			resp, err := cl.Get(fmt.Sprintf("http://%s:%d/healthz", h, port))
			if err != nil {
				return
			}
			defer resp.Body.Close()
			b, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
			if resp.StatusCode == 200 && bytes.Contains(b, []byte(`"ok":true`)) {
				mu.Lock()
				found = append(found, fmt.Sprintf("%s:%d", h, port))
				mu.Unlock()
			}
		}(h)
	}
	wg.Wait()
	sort.Strings(found)
	return found
}

// ---------------------------------------------------------------- 自检
func get(cl *http.Client, url, token string) (int, []byte, error) {
	req, _ := http.NewRequest("GET", url, nil)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := cl.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return resp.StatusCode, b, nil
}

func post(cl *http.Client, url, token string, body []byte) (*http.Response, error) {
	req, _ := http.NewRequest("POST", url, bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	return cl.Do(req)
}

func checkAll(c cfg) int {
	cl, err := newClient(10*time.Second, c)
	if err != nil {
		sayln("  客户端配置有问题：", err)
		return 4
	}
	fail := 0
	ok := func(n string, f func() string) {
		fmt.Printf("  %-2s ", n)
		if msg := f(); msg != "" {
			fmt.Println(msg)
		} else {
			fail++
		}
	}

	ok("[1/4] 健康检查", func() string {
		code, body, err := get(cl, strings.TrimRight(c.Base, "/")+"/healthz", "")
		if err != nil {
			return fmt.Sprint("失败：连不上 ", c.Base, "（", err, "）")
		}
		if code != 200 {
			return fmt.Sprint("失败：HTTP ", code)
		}
		var h struct {
			Version string `json:"version"`
			Role    string `json:"role"`
		}
		json.Unmarshal(body, &h)
		return fmt.Sprint("通  relay ", h.Version)
	})

	model := c.Model
	ok("[2/4] 模型列表", func() string {
		code, body, err := get(cl, baseURL(c)+"/models", c.Token)
		if err != nil {
			return fmt.Sprint("失败：", err)
		}
		if code == 401 {
			return "失败：令牌不对（401）"
		}
		if code != 200 {
			return fmt.Sprint("失败：HTTP ", code)
		}
		var m struct {
			Data []struct {
				ID string `json:"id"`
			} `json:"data"`
		}
		json.Unmarshal(body, &m)
		var ids []string
		for _, d := range m.Data {
			ids = append(ids, d.ID)
		}
		if len(ids) == 0 {
			return "失败：一个模型都没有"
		}
		if model == "" {
			model = ids[0]
		}
		return "通  " + strings.Join(ids, ", ")
	})

	if model == "" {
		sayln("  [3/4] 跳过：拿不到模型名")
		return fail + 1
	}

	ok("[3/4] 普通对话", func() string {
		body, _ := json.Marshal(map[string]any{
			"model":    model,
			"messages": []map[string]string{{"role": "user", "content": "用一句话介绍你自己"}},
		})
		cl3, err := newClient(90*time.Second, c)
		if err != nil {
			return fmt.Sprint("失败：", err)
		}
		resp, err := post(cl3, baseURL(c)+"/chat/completions", c.Token, body)
		if err != nil {
			return fmt.Sprint("失败：", err)
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
		if resp.StatusCode != 200 {
			return fmt.Sprint("失败：HTTP ", resp.StatusCode, " ", string(b[:min(len(b), 160)]))
		}
		var r struct {
			Choices []struct {
				Message struct {
					Content string `json:"content"`
				} `json:"message"`
			} `json:"choices"`
		}
		json.Unmarshal(b, &r)
		if len(r.Choices) == 0 {
			return "失败：回复里没有内容"
		}
		return "通  " + strings.TrimSpace(r.Choices[0].Message.Content)
	})

	ok("[4/4] 流式对话", func() string {
		body, _ := json.Marshal(map[string]any{
			"model":    model,
			"stream":   true,
			"messages": []map[string]string{{"role": "user", "content": "数 1 到 10"}},
		})
		cl4, err := newClient(120*time.Second, c)
		if err != nil {
			return fmt.Sprint("失败：", err)
		}
		t0 := time.Now()
		resp, err := post(cl4, baseURL(c)+"/chat/completions", c.Token, body)
		if err != nil {
			return fmt.Sprint("失败：", err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != 200 {
			return fmt.Sprint("失败：HTTP ", resp.StatusCode)
		}
		br := bufio.NewReader(resp.Body)
		var first, last time.Duration
		n := 0
		var sb strings.Builder
		for {
			line, err := br.ReadString('\n')
			if strings.HasPrefix(line, "data:") && !strings.Contains(line, "[DONE]") {
				now := time.Since(t0)
				if n == 0 {
					first = now
				}
				last = now
				n++
				var ev struct {
					Choices []struct {
						Delta struct {
							Content string `json:"content"`
						} `json:"delta"`
					} `json:"choices"`
				}
				if json.Unmarshal([]byte(strings.TrimSpace(strings.TrimPrefix(line, "data:"))), &ev) == nil && len(ev.Choices) > 0 {
					sb.WriteString(ev.Choices[0].Delta.Content)
				}
			}
			if err != nil {
				break
			}
		}
		if n == 0 {
			return "失败：一个数据块都没收到"
		}
		msg := fmt.Sprintf("通  首块 %dms，共 %d 块，总 %dms", first.Milliseconds(), n, last.Milliseconds())
		if n > 3 && last-first < 60*time.Millisecond {
			msg += "  ⚠ 所有块几乎同时到，中间可能有缓冲"
		}
		return msg
	})

	return fail
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}

// ---------------------------------------------------------------- 环境变量
func setEnv(name, val string) {
	if runtime.GOOS != "windows" {
		os.Setenv(name, val)
		return
	}
	c := exec.Command("setx", name, val)
	c.Stdout, c.Stderr = nil, nil
	c.Run()
}

// ---------------------------------------------------------------- 子命令
func cmdInit(args []string) {
	fs := flag.NewFlagSet("init", flag.ExitOnError)
	base := fs.String("base", "", "中继地址，如 192.168.1.23:8080 或 https://100.64.0.5:8080")
	token := fs.String("token", "", "配对令牌")
	model := fs.String("model", "", "默认模型（可空）")
	port := fs.Int("port", 8080, "地址里没写端口时用的端口")
	noenv := fs.Bool("noenv", false, "不写系统环境变量")
	caFile := fs.String("ca", "", "用指定 CA 证书（PEM）做完整校验，给真证书场景用")
	pin := fs.String("pin", "", "直接指定证书指纹（sha256 hex），跳过首次确认")
	fs.Parse(args)
	if *base == "" || *token == "" {
		sayln("用法: modelrelay init -base 192.168.1.23:8080 -token 你的令牌")
		sayln("      https 中继：加 -ca 你的CA.pem（推荐）或让它问你要不要信任指纹")
		return
	}
	c := cfg{Base: normBase(*base, *port), Token: *token, Model: *model}
	if *caFile != "" {
		c.CAFile = *caFile
		if _, err := os.Stat(c.CAFile); err != nil {
			sayln("CA 证书读不到:", err)
			return
		}
	}
	if *pin != "" && c.CAFile == "" {
		c.Pin = normalizePin(*pin)
	}
	// https 又没指定 CA、也没指定指纹：走一次"首次信任"，
	// 把指纹打出来让人确认，确认才写进配置。
	if isHTTPS(c.Base) && c.CAFile == "" && c.Pin == "" {
		nc, err := pinHTTPS(c, false)
		if err != nil {
			sayln("\n没有信任证书，配置没保存：", err)
			return
		}
		c = nc
	}
	if err := saveCfg(c); err != nil {
		sayln("写配置失败:", err)
		return
	}
	finish(c, !*noenv)
}

func finish(c cfg, writeEnv bool) {
	if writeEnv {
		setEnv("OPENAI_BASE_URL", baseURL(c))
		setEnv("OPENAI_API_KEY", c.Token)
		setEnv("OPENAI_API_BASE", baseURL(c))
	}
	fmt.Println()
	sayln("配置已保存到:", cfgPath())
	fmt.Println("--------------------------------------------------")
	fmt.Println("Base URL :", baseURL(c))
	fmt.Println("API Key  :", c.Token)
	if isHTTPS(c.Base) {
		if c.CAFile != "" {
			sayln("证书校验 : 用指定 CA 完整校验（", c.CAFile, "）")
		} else if c.Pin != "" {
			sayln("证书校验 : 指纹固定", fmtPin(c.Pin))
		} else {
			sayln("证书校验 : 系统根证书（自签会失败，需要先 trust）")
		}
	}
	if writeEnv {
		sayln("（已同时写入系统环境变量，新开的程序会自动读到）")
	}
	fmt.Println("--------------------------------------------------")
	sayln("把上面两行填进 Cherry Studio / ChatBox / Cline 之类的")
	sayln("「OpenAI 兼容」设置里就能用了。")
	sayln("想再验一遍：modelrelay check")
}

func cmdCheck(args []string) {
	c := loadCfg()
	if c.Base == "" || c.Token == "" {
		sayln("还没配对。直接双击 modelrelay.exe 走向导，或先跑 modelrelay init。")
		return
	}
	sayf("检查 %s\n", c.Base)
	if n := checkAll(c); n > 0 {
		sayf("\n%d 项没过。\n", n)
		if isHTTPS(c.Base) && c.Pin == "" && c.CAFile == "" {
			sayln("HTTPS 自签证书需要先确认一次指纹：modelrelay trust")
		}
		os.Exit(1)
	}
	sayln("\n全部通过，可以用了。")
}

// cmdTrust：证书换了以后重新确认一次指纹（问人，不自动接受）
func cmdTrust(args []string) {
	c := loadCfg()
	if c.Base == "" {
		sayln("还没配对。")
		return
	}
	if !isHTTPS(c.Base) {
		sayln("当前是 HTTP，没有证书要管。")
		return
	}
	if c.CAFile != "" {
		sayln("当前用指定 CA 校验（", c.CAFile, "），不需要指纹。")
		sayln("要换回指纹固定：modelrelay init -base", c.Base, "-token 你的令牌")
		return
	}
	old := normalizePin(c.Pin)
	cert, err := fetchCert(c.Base)
	if err != nil {
		sayln("连不上:", err)
		return
	}
	got := certPin(cert)
	if old != "" && old == got {
		sayln("指纹没变，不用重新确认：", fmtPin(got))
		return
	}
	fmt.Println()
	if old != "" {
		sayln("  已信任指纹", fmtPin(old))
	}
	sayf("  当前证书   %s\n", cert.Subject.String())
	sayf("  有效期     %s → %s\n",
		cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
	fmt.Printf("  SHA-256    %s\n", fmtPin(got))
	fmt.Println()
	sayln("  对一眼：在 Ubuntu 上跑  sudo model-relay cert  看是不是同一串。")
	if a := strings.ToLower(ask(tr("  信任这把证书 (y/N)"), "n")); a != "y" && a != "yes" {
		sayln("\n没信任，配置没改。")
		return
	}
	c.Pin = got
	if err := saveCfg(c); err != nil {
		sayln("写配置失败:", err)
		return
	}
	sayln("\n已信任：", fmtPin(got))
}

func cmdShow(args []string) {
	c := loadCfg()
	if c.Base == "" {
		sayln("还没配对。")
		return
	}
	t := c.Token
	if len(t) > 8 {
		t = t[:4] + "****" + t[len(t)-4:]
	}
	sayln("配置文件:", cfgPath())
	fmt.Println("Base URL:", baseURL(c))
	fmt.Println("Token   :", t)
	if c.CAFile != "" {
		sayln("CA 证书 :", c.CAFile)
	} else if c.Pin != "" {
		sayln("证书指纹:", fmtPin(c.Pin))
	} else if isHTTPS(c.Base) {
		sayln("证书校验: 系统根证书（自签会连不上，先 modelrelay trust）")
	}
}

// ---------------------------------------------------------------- 向导
func wizard() {
	sayf("=== model-relay 配对向导 v%s ===\n\n", version)
	port := 8080

	sayln("[1/3] 找中继...")
	sayln("      先扫局域网（约 2 秒）")
	list := scan(port, 450*time.Millisecond)

	var base string
	if len(list) > 0 {
		sayln("      找到了：")
		for i, s := range list {
			fmt.Printf("        %d) %s\n", i+1, s)
		}
		sayln("        0) 都不是，我手动输")
		sel := ask(tr("      选一个"), "1")
		idx := 0
		fmt.Sscanf(sel, "%d", &idx)
		if idx >= 1 && idx <= len(list) {
			base = "http://" + list[idx-1]
		}
	} else {
		sayln("      局域网里没扫到（可能是远程连接，或者中继不在同一网段）")
	}

	if base == "" {
		fmt.Println()
		sayln("      远程接入：填舅舅那台机器的 Tailscale 名字或地址")
		sayln("      例如  uncle-pc  或  100.88.12.34")
		sayln("      中继开了 HTTPS 就写成 https://uncle-pc:8080")
		v := ask(tr("      地址"), "")
		if v == "" {
			sayln("没填地址，退出。")
			return
		}
		base = normBase(v, port)
	}

	fmt.Println()
	sayln("[2/3] 输令牌（Ubuntu 上跑 model-relay token 能看到）")
	token := ask(tr("      令牌"), "")
	if token == "" {
		sayln("没填令牌，退出。")
		return
	}

	c := cfg{Base: base, Token: token}

	// HTTPS：先把证书指纹给人看，确认了才往下走
	nc, err := pinHTTPS(c, true)
	if err != nil {
		sayln("\n证书这关没过：", err)
		sayln("没有信任它，配置没保存。")
		return
	}
	c = nc

	fmt.Println()
	sayln("[3/3] 试一下通不通...")
	if n := checkAll(c); n > 0 {
		sayf("\n有 %d 项没过。地址或令牌大概有一个不对。\n", n)
		sayln("改一下再试：modelrelay init -base <地址> -token <令牌>")
		return
	}
	if err := saveCfg(c); err != nil {
		sayln("写配置失败:", err)
		return
	}
	finish(c, true)
}

func usage() {
	if langEN {
		fmt.Printf(`model-relay client v%s

Double-click = setup wizard

  modelrelay            setup wizard
  modelrelay check      self-test (4 checks)
  modelrelay show       show current config
  modelrelay trust      HTTPS cert changed: confirm the new fingerprint
  modelrelay init -base 192.168.1.23:8080 -token xxx [-model m] [-noenv]
  modelrelay init -base https://uncle-pc:8080 -token xxx -ca my-ca.pem
  modelrelay version

HTTPS: with -ca the chain is fully verified; without it, the SHA-256
fingerprint of the self-signed cert is printed once for you to confirm,
and every later connection is compared against it (mismatch = error).

config file: %s
`, version, cfgPath())
		return
	}
	fmt.Printf(`model-relay 客户端 v%s

双击直接跑 = 配对向导

  modelrelay            配对向导
  modelrelay check      自检（四项）
  modelrelay show       看当前配置
  modelrelay trust      HTTPS 证书换了：重新确认一次指纹
  modelrelay init -base 192.168.1.23:8080 -token xxx [-model m] [-noenv]
  modelrelay init -base https://uncle-pc:8080 -token xxx -ca my-ca.pem
  modelrelay version

HTTPS 说明：给了 -ca 就按它完整校验；没给就把自签证书的
SHA-256 指纹打给你确认一次，以后每次连接都比对，变了就报错。

配置文件: %s
`, version, cfgPath())
}

func main() {
	initConsole()
	if len(os.Args) < 2 {
		wizard()
		sayp("\n按回车退出...")
		readLine()
		return
	}
	switch os.Args[1] {
	case "init":
		cmdInit(os.Args[2:])
	case "check":
		cmdCheck(os.Args[2:])
	case "show":
		cmdShow(os.Args[2:])
	case "trust":
		cmdTrust(os.Args[2:])
	case "version", "-v", "--version":
		fmt.Println("modelrelay " + version)
	case "help", "-h", "--help":
		usage()
	default:
		usage()
	}
}
