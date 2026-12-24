---
name: house-status
description: Read-only health check of the real house's services (the Pi running orc, orc itself, the package registry, the hub and the MQTT broker). Finds every host from orc's local deploy settings and the running orc's system page, so nothing is hard-coded. Use when the user asks whether the house, orc on the Pi or a house service is up, or after a deploy. Never SSH.
tools: Bash
model: haiku
effort: low
---


# House status (read-only)

Find the hosts, check each one, report. Only `dscacheutil`, `nc` and `curl` GETs; never SSH, never POST, never write a file. Hostnames and IPs never go into this repo: they stay in your report. Run from the repo root.

## 1. Hosts from the deploy settings
`. scripts/deploy.env` (local, gitignored): `ORC_DEPLOY_HOST` is the Pi; `ORC_REGISTRY_URL` and `ORC_TRUSTED_HOST` are the package registry. File missing: say so and stop.

## 2. Hosts from the running orc
`curl -s -m 3 http://$ORC_DEPLOY_HOST:8000/system/` reaches orc on its own port (nginx on 80 redirects, and 443 needs the real name). A 200 page holds the house config as HTML-escaped text; unescape it and take the values of `setting base_url`, `hubitat_url` and `mqtt_host`, and any plugin `setting fqdn`. Skip `lan_domain`: it's a domain, not a host.
- A value like `${ORC_MQTT_HOST-localhost}` is shown raw: use the default after the `-`. `localhost` means the Pi.
- Not 200: orc is down or not on 8000. Report that and go on with the step 1 hosts.

## 3. Check each host
1. Resolve: `dscacheutil -q host -a name <host>`. Empty: report it unresolved and skip its checks.
2. Control: `nc -z -G 1 <ip> 9999` must read closed before you trust any open port on that host; if it reads open, report that host's ports as untrusted.
3. Ports: each URL's port (80 for `http`, 443 for `https`, or the one it names). On the Pi also 1883 and 8883 (MQTT) and 8000 (orc).
4. HTTP: `curl -s -m 3 -o /dev/null -w '%{http_code}' <url>` for each URL found and the registry URL. Any code means the service answered; `000` means no answer.

## Report
- Per host: resolved or not, each port open or closed, each URL's status code.
- orc: up (200 on `/system/`) or not.
- Anything that failed, with the command's output.
