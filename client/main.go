package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"crypto/tls"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

const version = "1.2.1"

var warnedSelfSigned bool

// newClient：https 时对自签证书网开一面（自签本来就没人签，硬校验等于连不上）。
// 流量照旧加密，只是防不了"有人冒充这台中继"。第一次会明说一句，不闷声降级。
func newClient(timeout time.Duration, base string) *http.Client {
	tr := &http.Transport{}
	if strings.HasPrefix(strings.ToLower(base), "https://") {
		tr.TLSClientConfig = &tls.Config{InsecureSkipVerify: true}
		if !warnedSelfSigned {
			warnedSelfSigned = true
			fmt.Println("  ! HTTPS 自签证书：已跳过证书校验（流量仍加密，防不了冒充这台机器）")
		}
	}
	return &http.Client{Timeout: timeout, Transport: tr}
}

type cfg struct {
	Base  string `json:"base"`
	Token string `json:"token"`
	Model string `json:"model"`
}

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
	cl := newClient(10*time.Second, c.Base)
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
		resp, err := post(newClient(90*time.Second, c.Base), baseURL(c)+"/chat/completions", c.Token, body)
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
		t0 := time.Now()
		resp, err := post(newClient(120*time.Second, c.Base), baseURL(c)+"/chat/completions", c.Token, body)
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
	base := fs.String("base", "", "中继地址，如 192.168.1.23:8080 或 http://100.64.0.5:8080")
	token := fs.String("token", "", "配对令牌")
	model := fs.String("model", "", "默认模型（可空）")
	port := fs.Int("port", 8080, "地址里没写端口时用的端口")
	noenv := fs.Bool("noenv", false, "不写系统环境变量")
	fs.Parse(args)
	if *base == "" || *token == "" {
		fmt.Println("用法: modelrelay init -base 192.168.1.23:8080 -token 你的令牌")
		return
	}
	c := cfg{Base: normBase(*base, *port), Token: *token, Model: *model}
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
		os.Exit(1)
	}
	fmt.Println("\n全部通过，可以用了。")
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

	fmt.Println()
	fmt.Println("[3/3] 试一下通不通...")
	c := cfg{Base: base, Token: token}
	if n := checkAll(c); n > 0 {
		fmt.Printf("\n有 %d 项没过。地址或令牌大概有一个不对。\n", n)
		fmt.Println("改一下再试：modelrelay init -base <地址> -token <令牌>")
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
  modelrelay init -base 192.168.1.23:8080 -token xxx [-model m] [-noenv]
  modelrelay version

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
	case "version", "-v", "--version":
		fmt.Println("modelrelay " + version)
	case "help", "-h", "--help":
		usage()
	default:
		usage()
	}
}
