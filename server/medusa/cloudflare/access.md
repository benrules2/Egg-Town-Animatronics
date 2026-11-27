# Cloudflare Access for the tunnel

The tunnel in `config.example.yml` publishes two hostnames. Without Access,
anyone who finds them can talk to the heads' WebSocket or change personas and
voices on the config page, and run up the Cohere bill. Put both behind
Cloudflare Access (Zero Trust, free for up to 50 users):

| Hostname | Who uses it | Access policy |
|---|---|---|
| `head.example.com` | the heads (firmware) | **Service Auth** with a service token |
| `robohead.example.com` | you, in a browser | **Allow** for your email (one-time PIN or your identity provider) |

Dashboard menu names move around between versions; the steps below use the
current Zero Trust names, with the older ones in brackets.

## 1. A service token for the heads

1. Zero Trust dashboard -> **Access controls -> Service credentials** (older:
   Access -> Service Auth) -> **Service Tokens** -> **Create Service Token**.
2. Name it `robo-head`, pick a duration (a year, or non-expiring).
3. Copy the **Client ID** and **Client Secret**. The secret is shown once.
   They go into the head's firmware config later, never into this repo.

Every request from a head then carries two headers:

```
CF-Access-Client-Id: <Client ID, which ends in .access>
CF-Access-Client-Secret: <Client Secret>
```

Cloudflare checks them at the edge, before anything reaches the desktop.

## 2. The head hostname: Service Auth

1. **Access controls -> Applications** (older: Access -> Applications) ->
   **Add an application** -> **Self-hosted**.
2. Name `robo-head heads`, domain `head.example.com`.
3. Add a policy:
   - Action: **Service Auth** (not Allow: Allow would send a head to a login page)
   - Include: **Service Token** -> `robo-head`
4. Save. Login methods and the app launcher don't matter for this one.

## 3. The config page: email login

1. **Add an application** -> **Self-hosted**, name `robo-head config`, domain
   `robohead.example.com`.
2. Add a policy:
   - Action: **Allow**
   - Include: **Emails** -> your address (and anyone else who should get in)
3. Login method: **One-time PIN** works with no setup (Cloudflare emails a
   code), or use Google / GitHub if you've connected them.
4. Session duration: a week or so, so you aren't logging in daily.

## 4. Check it

Without credentials both hostnames should refuse you:

```
curl -i https://head.example.com/ws
# HTTP/2 403 (or a redirect to a Cloudflare login page)
```

With the token, the request gets through to the server, which answers 426
because curl didn't open a WebSocket. That 426 means Access let you in:

```
curl -i -H "CF-Access-Client-Id: <id>" -H "CF-Access-Client-Secret: <secret>" https://head.example.com/ws
```

End to end, from any machine with the repo (it sends the same headers a head
will):

```
# PowerShell
$env:CF_ACCESS_CLIENT_ID = "<id>"; $env:CF_ACCESS_CLIENT_SECRET = "<secret>"
python server\fake_device.py wss://head.example.com/ws
```

Open `https://robohead.example.com` in a browser: you should get the Access
login, then the config page.

## The heads

The firmware (`../../firmware`) can connect through the tunnel: set the tunnel
host and the Access service token in its `.env`, or on the head's WiFi setup
page. Without them it finds the server over mDNS on the same LAN.
