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

const version = "1.2.2"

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
			return nil, fmt.Errorf("读不到 CA 证书 %s：%v", c.CAFile, err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, fmt.Errorf("%s 里没有能用的 PEM 证书", c.CAFile)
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
					return fmt.Errorf("服务器没给证书")
				}
				got := certPin(cs.PeerCertificates[0])
				if subtle.ConstantTimeCompare([]byte(got), []byte(want)) != 1 {
					return fmt.Errorf("证书指纹对不上：\n"+
						"      已信任 %s\n      这次收到 %s\n"+
						"      （真是换了证书就 modelrelay trust 重新确认；不是就别连）",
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
		return nil, fmt.Errorf("地址看不懂：%s", base)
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
		return nil, fmt.Errorf("服务器没给证书")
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
		return c, fmt.Errorf("连不上 %s 的 HTTPS：%v", c.Base, err)
	}
	got := certPin(cert)

	if c.Pin != "" {
		if subtle.ConstantTimeCompare([]byte(normalizePin(c.Pin)), []byte(got)) == 1 {
			if !quietWhenSame {
				fmt.Printf("  证书指纹没变：%s\n", fmtPin(got))
			}
			return c, nil
		}
		fmt.Println()
		fmt.Println("  !! 这台中继的证书换了，或者有人在冒充它")
		fmt.Printf("     已信任指纹 %s\n", fmtPin(normalizePin(c.Pin)))
		fmt.Printf("     这次收到   %s\n", fmtPin(got))
		fmt.Printf("     证书主体   %s\n", cert.Subject.String())
		fmt.Printf("     有效期     %s → %s\n",
			cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
		fmt.Println()
		fmt.Println("     要是在 Ubuntu 上刚重跑过 sudo model-relay tls on，这是正常的换证书：")
		fmt.Println("       modelrelay trust")
		fmt.Println("     否则先别连，先问清楚那台机器谁在动。")
		return c, fmt.Errorf("证书指纹不匹配")
	}

	fmt.Println()
	fmt.Println("  这台中继用的是 HTTPS 自签证书。自签没有公共 CA 可验，")
	fmt.Println("  所以这里把它的证书指纹打出来，你确认一次，以后只认这一把。")
	fmt.Printf("     证书主体   %s\n", cert.Subject.String())
	fmt.Printf("     签发者     %s\n", cert.Issuer.String())
	fmt.Printf("     有效期     %s → %s\n",
		cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
	fmt.Printf("     SHA-256    %s\n", fmtPin(got))
	fmt.Println()
	fmt.Println("  对一眼：在 Ubuntu 上跑  sudo model-relay cert  看是不是同一串。")
	ans := ask("  确认信任这把证书 (y/N)", "n")
	if a := strings.ToLower(strings.TrimSpace(ans)); a != "y" && a != "yes" {
		return c, fmt.Errorf("没有确认，取消")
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
		fmt.Println("  客户端配置有问题：", err)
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
		fmt.Println("  [3/4] 跳过：拿不到模型名")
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
		fmt.Println("用法: modelrelay init -base 192.168.1.23:8080 -token 你的令牌")
		fmt.Println("      https 中继：加 -ca 你的CA.pem（推荐）或让它问你要不要信任指纹")
		return
	}
	c := cfg{Base: normBase(*base, *port), Token: *token, Model: *model}
	if *caFile != "" {
		c.CAFile = *caFile
		if _, err := os.Stat(c.CAFile); err != nil {
			fmt.Println("CA 证书读不到:", err)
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
			fmt.Println("\n没有信任证书，配置没保存：", err)
			return
		}
		c = nc
	}
	if err := saveCfg(c); err != nil {
		fmt.Println("写配置失败:", err)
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
	fmt.Println("配置已保存到:", cfgPath())
	fmt.Println("--------------------------------------------------")
	fmt.Println("Base URL :", baseURL(c))
	fmt.Println("API Key  :", c.Token)
	if isHTTPS(c.Base) {
		if c.CAFile != "" {
			fmt.Println("证书校验 : 用指定 CA 完整校验（", c.CAFile, "）")
		} else if c.Pin != "" {
			fmt.Println("证书校验 : 指纹固定", fmtPin(c.Pin))
		} else {
			fmt.Println("证书校验 : 系统根证书（自签会失败，需要先 trust）")
		}
	}
	if writeEnv {
		fmt.Println("（已同时写入系统环境变量，新开的程序会自动读到）")
	}
	fmt.Println("--------------------------------------------------")
	fmt.Println("把上面两行填进 Cherry Studio / ChatBox / Cline 之类的")
	fmt.Println("「OpenAI 兼容」设置里就能用了。")
	fmt.Println("想再验一遍：modelrelay check")
}

func cmdCheck(args []string) {
	c := loadCfg()
	if c.Base == "" || c.Token == "" {
		fmt.Println("还没配对。直接双击 modelrelay.exe 走向导，或先跑 modelrelay init。")
		return
	}
	fmt.Printf("检查 %s\n", c.Base)
	if n := checkAll(c); n > 0 {
		fmt.Printf("\n%d 项没过。\n", n)
		if isHTTPS(c.Base) && c.Pin == "" && c.CAFile == "" {
			fmt.Println("HTTPS 自签证书需要先确认一次指纹：modelrelay trust")
		}
		os.Exit(1)
	}
	fmt.Println("\n全部通过，可以用了。")
}

// cmdTrust：证书换了以后重新确认一次指纹（问人，不自动接受）
func cmdTrust(args []string) {
	c := loadCfg()
	if c.Base == "" {
		fmt.Println("还没配对。")
		return
	}
	if !isHTTPS(c.Base) {
		fmt.Println("当前是 HTTP，没有证书要管。")
		return
	}
	if c.CAFile != "" {
		fmt.Println("当前用指定 CA 校验（", c.CAFile, "），不需要指纹。")
		fmt.Println("要换回指纹固定：modelrelay init -base", c.Base, "-token 你的令牌")
		return
	}
	old := normalizePin(c.Pin)
	cert, err := fetchCert(c.Base)
	if err != nil {
		fmt.Println("连不上:", err)
		return
	}
	got := certPin(cert)
	if old != "" && old == got {
		fmt.Println("指纹没变，不用重新确认：", fmtPin(got))
		return
	}
	fmt.Println()
	if old != "" {
		fmt.Println("  已信任指纹", fmtPin(old))
	}
	fmt.Printf("  当前证书   %s\n", cert.Subject.String())
	fmt.Printf("  有效期     %s → %s\n",
		cert.NotBefore.Format("2006-01-02"), cert.NotAfter.Format("2006-01-02"))
	fmt.Printf("  SHA-256    %s\n", fmtPin(got))
	fmt.Println()
	fmt.Println("  对一眼：在 Ubuntu 上跑  sudo model-relay cert  看是不是同一串。")
	if a := strings.ToLower(ask("  信任这把证书 (y/N)", "n")); a != "y" && a != "yes" {
		fmt.Println("\n没信任，配置没改。")
		return
	}
	c.Pin = got
	if err := saveCfg(c); err != nil {
		fmt.Println("写配置失败:", err)
		return
	}
	fmt.Println("\n已信任：", fmtPin(got))
}

func cmdShow(args []string) {
	c := loadCfg()
	if c.Base == "" {
		fmt.Println("还没配对。")
		return
	}
	t := c.Token
	if len(t) > 8 {
		t = t[:4] + "****" + t[len(t)-4:]
	}
	fmt.Println("配置文件:", cfgPath())
	fmt.Println("Base URL:", baseURL(c))
	fmt.Println("Token   :", t)
	if c.CAFile != "" {
		fmt.Println("CA 证书 :", c.CAFile)
	} else if c.Pin != "" {
		fmt.Println("证书指纹:", fmtPin(c.Pin))
	} else if isHTTPS(c.Base) {
		fmt.Println("证书校验: 系统根证书（自签会连不上，先 modelrelay trust）")
	}
}

// ---------------------------------------------------------------- 向导
func wizard() {
	fmt.Printf("=== model-relay 配对向导 v%s ===\n\n", version)
	port := 8080

	fmt.Println("[1/3] 找中继...")
	fmt.Println("      先扫局域网（约 2 秒）")
	list := scan(port, 450*time.Millisecond)

	var base string
	if len(list) > 0 {
		fmt.Println("      找到了：")
		for i, s := range list {
			fmt.Printf("        %d) %s\n", i+1, s)
		}
		fmt.Println("        0) 都不是，我手动输")
		sel := ask("      选一个", "1")
		idx := 0
		fmt.Sscanf(sel, "%d", &idx)
		if idx >= 1 && idx <= len(list) {
			base = "http://" + list[idx-1]
		}
	} else {
		fmt.Println("      局域网里没扫到（可能是远程连接，或者中继不在同一网段）")
	}

	if base == "" {
		fmt.Println()
		fmt.Println("      远程接入：填舅舅那台机器的 Tailscale 名字或地址")
		fmt.Println("      例如  uncle-pc  或  100.88.12.34")
		fmt.Println("      中继开了 HTTPS 就写成 https://uncle-pc:8080")
		v := ask("      地址", "")
		if v == "" {
			fmt.Println("没填地址，退出。")
			return
		}
		base = normBase(v, port)
	}

	fmt.Println()
	fmt.Println("[2/3] 输令牌（Ubuntu 上跑 model-relay token 能看到）")
	token := ask("      令牌", "")
	if token == "" {
		fmt.Println("没填令牌，退出。")
		return
	}

	c := cfg{Base: base, Token: token}

	// HTTPS：先把证书指纹给人看，确认了才往下走
	nc, err := pinHTTPS(c, true)
	if err != nil {
		fmt.Println("\n证书这关没过：", err)
		fmt.Println("没有信任它，配置没保存。")
		return
	}
	c = nc

	fmt.Println()
	fmt.Println("[3/3] 试一下通不通...")
	if n := checkAll(c); n > 0 {
		fmt.Printf("\n有 %d 项没过。地址或令牌大概有一个不对。\n", n)
		fmt.Println("改一下再试：modelrelay init -base <地址> -token <令牌>")
		return
	}
	if err := saveCfg(c); err != nil {
		fmt.Println("写配置失败:", err)
		return
	}
	finish(c, true)
}

func usage() {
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
		fmt.Print("\n按回车退出...")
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
