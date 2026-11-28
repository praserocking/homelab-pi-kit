# Pi-hole + dnscrypt-proxy

Clients talk only to Pi-hole. Pi-hole does not recurse on the public internet; it forwards to a local dnscrypt-proxy, which speaks DNS-over-HTTPS to an upstream you choose.

    LAN clients → Pi-hole :53 → 127.0.0.1#5053 (dnscrypt-proxy) → DoH resolver

## Pi-hole

- Install Pi-hole; keep it as the LAN’s DNS (reserve the Pi’s address on the router).
- v6 serves the admin UI itself on :80. Leave lighttpd disabled so nothing else fights for that port.
- Custom upstream: `127.0.0.1#5053` only. Do not also list 1.1.1.1 / 8.8.8.8 in Pi-hole or you bypass the proxy.
- Gravity updates: leave Pi-hole’s own cron. Nightly cleanup in this kit does not rebuild gravity.
- If the LAN has no useful IPv6, add `filter-AAAA` in Pi-hole’s extra dnsmasq lines so clients get IPv4 only.

## dnscrypt-proxy

- Listen on `127.0.0.1:5053` (not on the LAN).
- Pick a resolver from the public list (`cloudflare`, `cloudflare-security`, Quad9, etc.).
- Restart order: dnscrypt-proxy first, then pihole-FTL.

## Checks

    dig @127.0.0.1 example.com +short
    ss -lntp | grep -E ':53|:5053'
    pihole status

If DNS dies after a reboot, dnscrypt-proxy often came up after Pi-hole — add `After=dnscrypt-proxy.service` on `pihole-FTL` if needed.
