# Deploying DataPilot on a Hostinger VPS

This guide takes you from a fresh Hostinger VPS to DataPilot running at `https://YOUR_DOMAIN`, behind Nginx with a free Let's Encrypt certificate.

**Placeholders to replace everywhere:**

| Placeholder | Meaning | Example |
|---|---|---|
| `YOUR_SERVER_IP` | your VPS public IPv4 address (hPanel → VPS → Overview) | `203.0.113.10` |
| `YOUR_DOMAIN` | the (sub)domain for the app | `datapilot.example.com` |
| `YOUR_EMAIL` | email for Let's Encrypt expiry notices | `you@example.com` |
| `YOUR_LINUX_USER` | the non-root user you'll create | `deploy` |
| `YOUR_GITHUB_USER/YOUR_REPO` | your GitHub repository | `jane/datapilot` |

> Every command marked **(VPS)** runs on the server over SSH, and every command marked **(PC)** runs on your own computer. Read each step before running it.

---

## 0. What you need

**VPS:** a Hostinger **KVM VPS** with **Ubuntu 24.04 LTS** (choose the OS template in hPanel).

| Plan | Use |
|---|---|
| 2 vCPU / 8 GB RAM (e.g. KVM 2) | recommended |
| 1 vCPU / 4 GB | works for 1–2 users |

The images need about 3 GB of disk, and each analysis runs in its own sandbox container (512 MB RAM and 1 CPU by default).

**Other requirements:**

- a domain or subdomain you can add DNS records to;
- your OpenAI API key;
- the project in a **private** GitHub repository (step 1).

---

## 1. Push the project to GitHub **(PC)**

Create an **empty private** repository on GitHub, then in the project folder:

```bash
git check-ignore -q .env && git check-ignore -q secrets/openai_api_key.txt && echo "ok: secrets are ignored" || echo "STOP: fix .gitignore first"
git add .
git commit -m "DataPilot"
git branch -M main
git remote add origin https://github.com/YOUR_GITHUB_USER/YOUR_REPO.git
git push -u origin main
```

`.env`, `secrets/`, `.venv/` and `outputs/` are git-ignored, so your key never goes to GitHub. The first command double-checks that.

## 2. Point your domain at the VPS **(DNS)**

At your DNS provider (for a Hostinger domain: hPanel → Domains → DNS / Nameservers), add:

| Type | Name | Value | TTL |
|---|---|---|---|
| A | `datapilot` (or `@` for the bare domain) | `YOUR_SERVER_IP` | 300 |

Check it from your PC with `nslookup YOUR_DOMAIN`. It must return `YOUR_SERVER_IP` before step 9.

## 3. Connect with SSH and create a non-root user

hPanel → VPS → **SSH access** shows the root login. From your PC (Windows Terminal, macOS or Linux):

```bash
ssh root@YOUR_SERVER_IP                     # (PC) accept the fingerprint, enter the root password
```

**(VPS)** Create your user and give it sudo:

```bash
adduser YOUR_LINUX_USER
usermod -aG sudo YOUR_LINUX_USER
```

**(PC)** Recommended: use an SSH key instead of a password:

```bash
ssh-keygen -t ed25519                       # (PC) press Enter for the defaults
ssh-copy-id YOUR_LINUX_USER@YOUR_SERVER_IP  # (PC; on Windows, paste ~/.ssh/id_ed25519.pub into
                                            #  /home/YOUR_LINUX_USER/.ssh/authorized_keys instead)
ssh YOUR_LINUX_USER@YOUR_SERVER_IP          # (PC) must log in WITHOUT a password before you continue
```

**(VPS)** Optional, only once key login works: disable password and root SSH logins.

```bash
sudo sed -i -E 's/^#?PasswordAuthentication .*/PasswordAuthentication no/; s/^#?PermitRootLogin .*/PermitRootLogin no/' /etc/ssh/sshd_config
sudo systemctl restart ssh
```

> Keep your current SSH session open and test a **new** login before closing it. hPanel's browser terminal is your fallback if you lock yourself out.

## 4. Install Docker, Nginx, Certbot and the firewall **(VPS)**

As `YOUR_LINUX_USER`, clone the project first (step 5), then run the setup script. **Read it first**: `less deploy/scripts/server_setup.sh`.

```bash
sudo bash deploy/scripts/server_setup.sh YOUR_LINUX_USER
exit                                        # log out and back in so the docker group applies
ssh YOUR_LINUX_USER@YOUR_SERVER_IP
docker run --rm hello-world                 # should work without sudo
```

The script:

- updates Ubuntu and enables automatic security updates;
- installs Docker Engine with the Compose plugin (from Docker's official repository), plus Nginx, Certbot, Git and Fail2ban;
- sets up the UFW firewall to allow **only** SSH, 80 and 443;
- creates `/srv/datapilot/outputs` and `/var/www/certbot`.

<details><summary>Doing it by hand instead</summary>

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y ca-certificates curl git ufw nginx certbot fail2ban unattended-upgrades
curl -fsSL https://get.docker.com | sudo sh          # Docker's convenience script
sudo usermod -aG docker YOUR_LINUX_USER
sudo ufw allow OpenSSH && sudo ufw allow 'Nginx Full' && sudo ufw --force enable
sudo mkdir -p /srv/datapilot/outputs /var/www/certbot
```
</details>

## 5. Clone the project **(VPS)**

```bash
sudo mkdir -p /opt/datapilot && sudo chown YOUR_LINUX_USER: /opt/datapilot
git clone https://github.com/YOUR_GITHUB_USER/YOUR_REPO.git /opt/datapilot
cd /opt/datapilot
```

For a private repository, use either:

- a **fine-grained personal access token** (read-only "Contents" on that repo) as the password when Git asks; or
- a **deploy key**:
  ```bash
  ssh-keygen -t ed25519 -f ~/.ssh/datapilot_deploy   # add the .pub file in GitHub → Settings → Deploy keys
  ```

## 6. Configure secrets and settings **(VPS)**

```bash
cd /opt/datapilot
cp .env.example .env
chmod 600 .env
python3 -c "import secrets; print(secrets.token_hex(32))"   # copy the output
nano .env
```

Set at least these in `.env`:

| Variable | Value |
|---|---|
| `SANDBOX_RUNNER_TOKEN` | the 64-character value you just generated |
| `APP_PASSWORD` | a strong password for the app's login screen (**required** on a public server) |
| `OPENAI_MODEL` | keep `gpt-4.1-mini` or choose another |
| `OPENAI_API_KEY` | **leave empty**: the key goes in the secret file below |

Put the OpenAI key in its own file: one line, nothing else.

```bash
mkdir -p secrets && chmod 700 secrets
nano secrets/openai_api_key.txt          # paste the key, save (Ctrl+O, Enter, Ctrl+X)
sudo chown 10000:10000 secrets/openai_api_key.txt   # the app container runs as uid 10000
chmod 600 secrets/openai_api_key.txt
```

> Docker Compose mounts the secret **with the host file's owner and mode**. Leaving it as `root`/`600` makes it unreadable for the app, and `verify_deployment.sh` would then report *"app can read the OpenAI key secret: FAIL"*. Owned by uid 10000 with mode `600`, only the DataPilot app (and root) can read it.

## 7. Build the images **(VPS)**

```bash
cd /opt/datapilot
docker compose build                    # first build takes 5–10 minutes
```

This builds three images:

- `datapilot-app`: Streamlit and the agents;
- `datapilot-runner`: the internal sandbox launcher;
- `datapilot-sandbox`: the isolated Python image that runs generated code.

## 8. Start the containers **(VPS)**

```bash
docker compose up -d
docker compose ps                       # app and sandbox-runner → "healthy" after ~30 s
bash scripts/verify_deployment.sh       # 19 checks: isolation, secrets, network, a real sandbox job
```

All checks must pass. To prove the agents work end to end (costs about 1–2 cents):

```bash
bash scripts/verify_deployment.sh --llm
```

At this point the app listens only on `127.0.0.1:8501`, which isn't reachable from the internet. Nginx publishes it in the next step.

## 9. Configure Nginx **(VPS)**

First, a temporary HTTP-only site, so Let's Encrypt can verify the domain:

```bash
DOMAIN=datapilot.example.com             # ← your real domain (set once, used below and in step 10)
sudo cp deploy/nginx/datapilot-bootstrap.conf /etc/nginx/sites-available/datapilot
sudo sed -i "s/YOUR_DOMAIN/${DOMAIN}/g" /etc/nginx/sites-available/datapilot
sudo ln -sf /etc/nginx/sites-available/datapilot /etc/nginx/sites-enabled/datapilot
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
curl -I "http://${DOMAIN}"               # → 503 "being set up": correct for now
```

## 10. Enable HTTPS (Let's Encrypt) **(VPS)**

```bash
sudo certbot certonly --webroot -w /var/www/certbot -d "${DOMAIN}" \
     --email YOUR_EMAIL --agree-tos --no-eff-email
```

Then switch to the full HTTPS site:

```bash
sudo cp deploy/nginx/datapilot.conf /etc/nginx/sites-available/datapilot
sudo sed -i "s/YOUR_DOMAIN/${DOMAIN}/g" /etc/nginx/sites-available/datapilot
grep -c "${DOMAIN}" /etc/nginx/sites-available/datapilot    # should print 5 (and no YOUR_DOMAIN left)
sudo nginx -t && sudo systemctl reload nginx
```

Open **https://YOUR_DOMAIN**, sign in with `APP_PASSWORD`, click **Use sample sales dataset** and ask a question.

**Renewal is automatic** through the `certbot.timer` systemd timer. Make Nginx pick up renewed certificates, then test renewal:

```bash
echo -e '#!/bin/sh\nsystemctl reload nginx' | sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
sudo certbot renew --dry-run
```

The Nginx site provides:

- the HTTP→HTTPS redirect, TLS 1.2/1.3 and HSTS;
- the **WebSocket upgrade** Streamlit needs;
- the 30 MB upload limit and a per-IP rate limit;
- security headers, including a Content-Security-Policy that blocks images from other sites.

The config was tested locally with Nginx 1.24 and a real Chromium browser: the app rendered, the WebSocket connected, and there were no CSP violations. An optional extra login layer (`auth_basic`) is included, commented out, in `deploy/nginx/datapilot.conf`.

### 10b. Alternative: the server already runs Traefik (e.g. Hostinger's n8n template)

Check first: `sudo ss -tlnp | grep -E ':80 |:443 '`. If **Traefik** already owns ports 80/443, **skip steps 9–10** (installing Nginx would clash with it) and route DataPilot through the existing Traefik instead. Its Let's Encrypt resolver must be named `letsencrypt`, which is the default in Hostinger's template.

```bash
cd /opt/datapilot
# Pick a free port if 8501 is taken by another app: set APP_PORT=8502 in .env, then `docker compose up -d`
printf "DATAPILOT_DOMAIN=%s\nAPP_PORT=%s\n" "$DOMAIN" "$(grep -E '^APP_PORT=' .env | cut -d= -f2)" | sudo tee deploy/traefik/route.env
sudo chmod 600 deploy/traefik/route.env
sudo bash deploy/traefik/users.sh add YOUR_USERNAME --generate   # creates a login AND starts the route
```

- **No login, no route:** the route only starts once at least one login exists, so the app is never public without one.
- **What you get:** per-person logins stored as bcrypt hashes, an automatic certificate, and the same security headers as the Nginx config.
- **Managing logins:** `users.sh add <name>` (change a password), `users.sh remove <name>`, `users.sh list`.

## 11. Logs **(VPS)**

```bash
cd /opt/datapilot
docker compose logs -f app                 # Streamlit + agents (secrets are redacted)
docker compose logs -f sandbox-runner      # sandbox jobs: exit code, duration, timeouts
docker compose logs --since 1h             # everything from the last hour
sudo tail -f /var/log/nginx/access.log /var/log/nginx/error.log
docker stats                               # live CPU/memory per container
```

Each question's full record is in `/srv/datapilot/outputs/sessions/<session>/runs/<run>/`: `metadata.json`, `agent_log.json`, the scripts, charts and PDF report. Logs rotate automatically (10 MB × 3 per container).

## 12. Restart **(VPS)**

```bash
docker compose restart app                 # restart one service
docker compose restart                     # restart everything
docker compose down && docker compose up -d   # full stop/start (data is kept)
sudo reboot                                # containers come back by themselves (restart: unless-stopped)
```

After a reboot, the sandbox-runner re-checks the data folder's ownership on start, so the app can always write to it.

## 13. Update after code changes

**(PC)** Commit and push your changes:

```bash
git add . && git commit -m "Describe the change" && git push
```

**(VPS)** Pull, rebuild, restart and verify:

```bash
cd /opt/datapilot && bash deploy/scripts/update.sh
```

`update.sh` rebuilds only what changed, recreates those containers, waits for health, prunes old images and runs `verify_deployment.sh`. Your `.env`, `secrets/` and `/srv/datapilot/outputs` are untouched.

To roll back:

```bash
git log --oneline
git checkout <previous-commit>
docker compose up -d --build
```

## 14. Optional: stronger sandbox isolation with gVisor **(VPS)**

Docker containers share the host kernel. gVisor (`runsc`) adds a user-space kernel between the generated code and your server, with no code changes:

```bash
sudo bash deploy/scripts/server_setup.sh YOUR_LINUX_USER --gvisor   # installs runsc and registers it
echo "SANDBOX_RUNTIME=runsc" >> .env
docker compose up -d                       # recreates the runner with the new setting
bash scripts/verify_deployment.sh          # the sandbox job now runs under gVisor
```

## 15. Backups **(VPS)**

```bash
sudo tar czf ~/datapilot-backup-$(date +%F).tar.gz /srv/datapilot/outputs /opt/datapilot/.env /opt/datapilot/secrets
```

Copy the archive off the server (`scp`) and store it securely: it contains your API key. Hostinger's VPS snapshots (hPanel → VPS → Snapshots) are a simple whole-server alternative.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `docker: permission denied` | Your session predates joining the docker group | Log out and back in, or run `newgrp docker` |
| `docker compose up` says *Set SANDBOX_RUNNER_TOKEN in .env* | The token is empty | Step 6 |
| `sandbox-runner` unhealthy | Sandbox image missing, or the Docker socket isn't mounted | `docker compose logs sandbox-runner`; rebuild with `docker compose up -d --build` |
| App shows *"This app has encountered an error"* | Usually the data folder isn't writable | `docker compose logs app`. Restarting the runner repairs ownership: `docker compose restart sandbox-runner` |
| `502 Bad Gateway` from Nginx | The app container isn't running or healthy yet | `docker compose ps`; wait for "healthy"; check `docker compose logs app` |
| Page loads but stays on *"Connecting…"* / *"Please wait"* | The WebSocket isn't passing through | Use the provided `datapilot.conf` unchanged (the `Upgrade`/`Connection` headers and `Host $http_host`). If you use Cloudflare, enable WebSockets |
| Certbot: *Timeout / Connection refused* | DNS doesn't point to the VPS yet, or port 80 is closed | `nslookup YOUR_DOMAIN`; `sudo ufw status` (80 and 443 allowed); also check the Hostinger firewall in hPanel |
| Certbot: *unauthorized / 404 on acme-challenge* | The bootstrap site isn't active | Step 9; `sudo nginx -t`; check `/var/www/certbot` exists |
| *"OPENAI_API_KEY is not set"* or *"unexpected character"* | Key file missing or damaged | Step 6: one line, no quotes; then `docker compose restart app` |
| Analyses fail with *Connection error* | The VPS can't reach `api.openai.com` | `docker compose exec app python -c "import urllib.request; urllib.request.urlopen('https://api.openai.com')"`; check the provider firewall and DNS |
| Every analysis times out or is very slow | The VPS is too small, or `MAX_CONCURRENT_ANALYSES` is too high | `docker stats`; lower `MAX_CONCURRENT_ANALYSES`, raise `EXECUTION_TIMEOUT`, or upgrade the plan |
| *"Waiting for a free analysis slot"* | All slots are busy | Expected under load; raise `MAX_CONCURRENT_ANALYSES` if the CPU and RAM allow |
| Disk full | Old sessions or images | `docker system df`; `docker image prune -a`. Sessions older than 24 h are removed when the app restarts |
| `413 Request Entity Too Large` | Upload above 30 MB | Raise `client_max_body_size` in Nginx **and** `MAX_UPLOAD_SIZE_MB` together |
| Build fails with *toomanyrequests* | Docker Hub rate limit | Wait, or run `docker login` |

## Security checklist before going live

- [ ] `APP_PASSWORD` is set (and, optionally, Nginx `auth_basic`).
- [ ] `.env` and `secrets/openai_api_key.txt` are `chmod 600`, and neither is in Git.
- [ ] `bash scripts/verify_deployment.sh` shows **all checks passed**.
- [ ] `sudo ufw status` shows only OpenSSH, 80 and 443.
- [ ] `https://YOUR_DOMAIN` works and `http://` redirects to it; `sudo certbot renew --dry-run` succeeds.
- [ ] SSH key login works, and password login is disabled (step 3).
- [ ] Optional: gVisor enabled (step 14). A spending limit is set in your OpenAI account.

See [SECURITY.md](SECURITY.md) for the full threat model.
