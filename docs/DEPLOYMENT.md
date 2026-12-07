# Deploying the trainer

This guide sets up the trainer on one small Linux server for a single user. It is the shape the
project was built and tested with: no containers, no CI,
code copied over with `rsync`. Placeholders look like `<server-ip>`; replace them with your own.

The examples assume Ubuntu, a user called `ubuntu`, and the code at `/home/ubuntu/zettelkasten-trainer`. Any Linux
with Python 3, Git and systemd works.

## 1. The server

- A small VM is enough. 0.5 GB of RAM works if you add a 1 GB swapfile.
- Give it a static IP, so its address survives a stop and start.
- Open ports 22 (SSH), 80 and 443.

## 2. Copy the code

Build the frontend on your own machine first (Vite needs Node 20+); the server only serves the
built files in `apps/web/dist/`:

```bash
cd apps/web && npm run build && cd ../..
rsync -az --delete \
  --exclude .git/ --exclude node_modules/ --exclude .venv/ --exclude .env \
  --exclude data/ --exclude learning_repo_dev/ --exclude learning_repo_cloud_experiment/ \
  --exclude .trainer-runtime/ \
  ./ ubuntu@<server-ip>:/home/ubuntu/zettelkasten-trainer/
```

The excludes matter: without them `--delete` would wipe the server's own `.env` and data. The
server never needs Git credentials for this repository.

On the server, once:

```bash
cd /home/ubuntu/zettelkasten-trainer
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 3. Settings

Create `/home/ubuntu/zettelkasten-trainer/.env` on the server and `chmod 600` it. The README lists every setting; a
typical server needs:

```bash
ANTHROPIC_API_KEY=<your key>
TRAINER_DB_PATH=data/trainer.sqlite3
TRAINER_LEARNING_REPO=learning_repo_dev
TRAINER_HOST=127.0.0.1          # only the reverse proxy talks to the app
TRAINER_PORT=8000
TRAINER_AUTH_USERNAME=<username>
TRAINER_AUTH_PASSWORD=<a long random password>
# Optional off-server backup of your learning repo (see the settings table in the README):
# TRAINER_LEARNING_REPO_REMOTE=https://<git-host>/<you>/<backup-repo>.git
# TRAINER_LEARNING_REPO_REMOTE_TOKEN=<token with write access>
```

**Changing a setting or credential:** edit this `.env` only, then `sudo systemctl restart zettelkasten-trainer-api`.
The worker reads `.env` afresh on every run. Don't edit the learning repo's Git remote by hand:
every API start and worker run rewrites it from the `TRAINER_LEARNING_REPO_REMOTE*` settings.

## 4. Services

Two systemd units: the API server, and the worker on a 60-second timer.

`/etc/systemd/system/zettelkasten-trainer-api.service`:

```ini
[Unit]
Description=AI trainer API
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/zettelkasten-trainer
ExecStart=/home/ubuntu/zettelkasten-trainer/.venv/bin/python -m services.api.server
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/zettelkasten-trainer-worker.service`:

```ini
[Unit]
Description=AI trainer worker (one run)

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/zettelkasten-trainer
ExecStart=/home/ubuntu/zettelkasten-trainer/.venv/bin/python -m services.worker.run_worker
```

`/etc/systemd/system/zettelkasten-trainer-worker.timer`:

```ini
[Unit]
Description=Run the AI trainer worker every minute

[Timer]
OnBootSec=30
OnUnitActiveSec=60

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now zettelkasten-trainer-api.service zettelkasten-trainer-worker.timer
```

**Deploying a change** is: build locally, rsync, `sudo systemctl restart zettelkasten-trainer-api`. A change to the
database schema also needs `.venv/bin/python -m services.worker.run_worker --rebuild-projection` on
the server, with the API stopped. There is no automatic rollback; rsync the previous version back,
or fix forward.

## 5. HTTPS

Install [Caddy](https://caddyserver.com/docs/install) as the reverse proxy. Pick one of two setups.

### Option A: you have a domain (simplest)

Point the domain at `<server-ip>` and use this `/etc/caddy/Caddyfile`; Caddy fetches and renews a
Let's Encrypt certificate by itself:

```
trainer.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Let's Encrypt refuses cloud providers' shared hostnames (such as `ec2-…compute.amazonaws.com`), so
this needs a domain of your own.

### Option B: no domain, a private certificate authority on the bare IP

This avoids a domain and any third-party service. The cost is that every device you use
must trust your CA once.

On the server, create a CA and a certificate for the IP:

```bash
sudo mkdir -p /etc/caddy/certs && cd /etc/caddy/certs
sudo openssl req -x509 -newkey rsa:4096 -nodes -keyout ca.key -out ca.crt -days 3650 \
  -subj "/CN=trainer-local-CA" -addext "basicConstraints=critical,CA:TRUE"
sudo openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj "/CN=<server-ip>"
printf 'subjectAltName=IP:<server-ip>\nextendedKeyUsage=serverAuth\n' | sudo tee server.ext
sudo openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out server.crt -days 820 -sha256 -extfile server.ext
sudo chown caddy:caddy server.key   # ca.key stays readable by root only
```

`/etc/caddy/Caddyfile`:

```
:443 {
    tls /etc/caddy/certs/server.crt /etc/caddy/certs/server.key
    reverse_proxy 127.0.0.1:8000
}
```

Two things that look wrong but aren't, and cost real debugging time:

1. **Use a port-only site block (`:443`), not a hostname.** Browsers send no SNI for a bare IP
   (RFC 6066), so a hostname-keyed block never matches and the handshake fails with
   `tlsv1 alert internal error`.
2. **Keep the server certificate at 825 days or less.** Apple devices reject longer-lived
   certificates even from a CA you trust yourself. Safari says "This Connection Is Not Private"
   while a plain `security verify-cert` passes. The check Safari really makes is
   `security verify-cert -p ssl -c leaf.pem -c ca.crt -s <server-ip>`.

**Trusting the CA on a device.** Copy `ca.crt` off the server
(`scp ubuntu@<server-ip>:/etc/caddy/certs/ca.crt .`), then:

- macOS: `security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db ca.crt`,
  then quit and reopen Safari.
- Android: put the file in Downloads, then Settings → Security → Encryption & credentials → Install
  a certificate → CA certificate. Android requires doing this step by hand.
- iOS: AirDrop or mail the file, install the profile, then turn on full trust under Settings →
  General → About → Certificate Trust Settings.

**Renewing the server certificate** before it expires (the CA stays, so devices need nothing):

```bash
cd /etc/caddy/certs
sudo openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out server.crt -days 820 -sha256 -extfile server.ext
sudo systemctl restart caddy
```

Check the current expiry date with `openssl x509 -enddate -noout -in /etc/caddy/certs/server.crt`.

## 6. Checking it works

```bash
curl --cacert ca.crt -u "<username>:<password>" https://<server-ip>/api/health   # Option B
curl -u "<username>:<password>" https://trainer.example.com/api/health            # Option A
```

On macOS, `curl` uses its own CA list, not the Keychain, so with Option B plain `curl` fails even
when Safari trusts the site; pass `--cacert`.

Then open the site, create a deck and a concept, and within a minute the worker should have
written its first question. `sudo journalctl -u zettelkasten-trainer-api -u zettelkasten-trainer-worker` shows the logs.
