# For clash_forge testing purposes

Clash links only, all are found on the web.
No security guarantee.

## Links

<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/vless.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/vmess.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/ss.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/ssr.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/trojan.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/hysteria2.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/tuic.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/anytls.txt>
<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/fast.txt>

## sing-box

Use [`ghproxy.json`](./ghproxy.json) as the remote configuration in SFM/sing-box:

<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/ghproxy.json>

GitHub Actions refreshes this file from the upstream sing-box config every six hours at 00:00, 06:00, 12:00, and 18:00 UTC, and rewrites its `ghfast.top` rule-set URLs to `gh-proxy.com`.

<img src="./qr-ghproxy.png" width="200" alt="ghproxy.json QR code">

Use [`nodebuf-singbox.json`](./nodebuf-singbox.json) for the nodebuf subscription (kept up to date by `sfm_sync.sh`):

<https://raw.githubusercontent.com/activebook/clash/refs/heads/main/nodebuf-singbox.json>

<img src="./qr-nodebuf-singbox.png" width="200" alt="nodebuf-singbox.json QR code">

## License

None
