# 透明说明（给普通用户看）

**中文** ｜ [English](TRANSPARENCY.en.md)

这份不写术语。就回答一个问题：这东西装上以后，到底会干什么。

## 它是什么

一座桥。你舅舅那台 Ubuntu 上的模型服务，本来只有那台机器自己能访问。
装了这个，你的 Windows 就能像用 ChatGPT 一样用它 —— 中间多一个门神，没钥匙进不来。

## 它不是什么

- **它不是代理软件**，不帮你上网、不改你的网络设置。
- **它不是挖矿/广告/统计软件**，不装任何额外东西，不传数据给作者（作者根本收不到）。
- **它不保证模型说的话对**，也不保证公司不会看你的对话（模型是公司的，话必然经过公司服务）。
- **它不是“绝对安全”的**。后面“还有哪些做不到”那节写得很直白。

## 安装会发生什么（Ubuntu 那台）

你敲 `sudo dpkg -i xxx.deb`，它会：

1. 建一个叫 `model-relay` 的系统用户（不能登录、没有家目录）—— 专用来跑这个服务，不用 root 跑。
2. 把两个程序放到 `/opt/model-relay/`，一个命令放 `/usr/bin/model-relay`。
3. 建 `/etc/model-relay/`：里面一个配置文件（600，只有 root 能读），一个令牌文件（640）。
4. 注册两个系统服务（开机自启），但**没配好之前不会真跑起来**。
5. 不改防火墙、不改 DNS、不改网络设置、不动你机器上其他东西。

然后你跑 `sudo model-relay setup`，它会问你三个问题：上游地址、上游 key、允许哪些模型。
问完把「接入地址」和「令牌」打给你。就完了。

## 运行会发生什么

- Ubuntu 上多两个后台进程（一个 8080 门神，一个 8081 翻译，后者可以不装）。它们只听端口，不扫你的文件。
- 你的 Windows 双击 `modelrelay.exe`，它会先在你家局域网“敲一圈门”：
  把自己同网段 254 个地址的 8080 端口各问一句“你是在跑中继吗”。
  这一步会真的发 254 个请求。扫不到就让你手输地址。
  **如果你不想让它扫，就不要双击进向导，用命令行 `modelrelay init -base ... -token ...`。**
- 配对成功后，它会在 `%AppData%\model-relay\config.json` 存一份配置（里面有你那把令牌），
  并在你的**用户环境变量**里写三个 `OPENAI_*`（方便其他软件直接用）。不想写就加 `-noenv`。

## 它会看哪些文件

| 哪边 | 看什么 | 为什么 |
| --- | --- | --- |
| Ubuntu | `/etc/model-relay/relay.env`、`tokens`、可选 `tls/` | 读配置和令牌，必须的 |
| Ubuntu | 不读你的家目录、不读 `/root`（`ProtectHome=true`） | — |
| Windows | 自己的 `config.json`；你自己指定的 `-ca` 证书文件 | 只此两个 |
| Windows | 不读浏览器数据、不读微信、不读 SSH 密钥 | — |

## 它会连哪些网

就四处：

1. **你那台 Ubuntu 上的中继**（你自己填的地址）。
2. Ubuntu 上的**内网模型服务**（安装时你填的上游地址）。
3. Windows 启动向导时的**同网段扫描**（只看 8080 的 `/healthz`，不发你的数据）。
4. **谷歌翻译** —— 默认关。只有你在配置里手写 `TRANS_BACKEND=google` 才会连，
   那时候你说的每句话都会被发给谷歌。默认不连。

没有遥测、没有崩溃上报、没有自动更新、没有广告 SDK。

## 你的话去了哪里（开翻译层时）

```
你说中文 → 翻成英文 → 问模型 → 模型回英文 → 翻回中文给你
```

“翻译”这活默认也是用你舅舅那个模型干的，所以话不外流。
翻译只动**你自己发的那几条消息**，模型的人设（system）、历史回答、工具结果都不动。

不开翻译层的话，你说什么就是什么，原样过去。

## 会不会收集你的数据

不收集。作者没有服务器，代码里也没有上传逻辑。
但你得知道两件事：

- 你的话一定会经公司那台机器，公司服务端能看到。这是模型在公司里决定的。
- 如果中继那台机器上有人有 root，他能直接看流量、改代码。这不是加密能解决的。

## 有后台进程吗

- Ubuntu：有，两个 systemd 服务。看得见：`systemctl status model-relay`。
- Windows：**没有**。双击跑完就退，不驻留、不开机自启。

## 怎么关

- 临时：`sudo model-relay off`（或 `systemctl stop model-relay model-relay-translate`）。
- 只关翻译：`sudo model-relay translate off`。
- Windows：不用就关窗口，没有东西在后台跑。

## 怎么卸载

**Ubuntu**

```bash
sudo apt purge model-relay      # 连配置、令牌、证书一起删
```

只想升级不要删配置，就用 `apt remove`（`/etc/model-relay` 会留着）。

**Windows**（现在没有一键卸载，手动三步）

```powershell
Remove-Item -Recurse -Force "$env:APPDATA\model-relay"
[Environment]::SetEnvironmentVariable("OPENAI_BASE_URL", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_BASE", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", $null, "User")
```

再把那个 exe 删了。

## 怎么确认没留尾巴

Ubuntu：

```bash
systemctl status model-relay          # 应该 not-found / inactive
ls /etc/model-relay 2>&1              # purge 后应该 No such file
ls /opt/model-relay 2>&1              # 同上
getent passwd model-relay             # 应该没输出
```

Windows：

```powershell
dir "$env:APPDATA\model-relay"        # 应该找不到
Get-ChildItem Env:OPENAI*             # 新开窗口应该空
```

## 还有哪些做不到（不看也得看）

1. **舅舅有 root 就能看全部**。同一台机器上，中继和模型服务跑在一起，他能抓包、能改代码。
2. **模型是公司的**。你的 prompt 必经公司服务端，客户端加密绕不过去。
3. **首次信任靠你的眼睛**。自签证书靠指纹比对，第一次对错了就全错。
4. **额度是内存里的**。服务重启就清零，不是持久配额。
5. **开局那 254 个探测请求会真的发出去**。不想发就用命令行模式。

如果你觉得其中任何一条不能接受，别装。这比装了以后后悔强。
