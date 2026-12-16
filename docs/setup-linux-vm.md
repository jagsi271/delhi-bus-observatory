# Run the collector on a Linux VM

Use this instead of a phone if you have a small always-on Linux server
(Ubuntu 22.04 or 24.04; 1 CPU, 1 GB RAM and 20 GB disk are plenty). No server yet? `docs/setup-oracle-cloud.md` sets up a free one
on Oracle Cloud from your phone. Every
command is copied as is. The only thing you type yourself is marked
**PASTE_YOUR_KEY_HERE**.

## 1. Install the tools and set the clock to IST

```
sudo apt update && sudo apt install -y python3 git rclone nano
```
```
sudo timedatectl set-timezone Asia/Kolkata
```

## 2. Get the code and add your key

```
git clone https://github.com/jagsi271/delhi-bus-observatory ~/delhi-bus-observatory
```
```
cp ~/delhi-bus-observatory/docs/dbo.env.example ~/.dbo.env && chmod 600 ~/.dbo.env && nano ~/.dbo.env
```

Replace **PASTE_YOUR_KEY_HERE** with your key. Save with Ctrl+O, Enter;
quit with Ctrl+X.

## 3. Run it as a service (starts on boot, restarts if it stops)

```
sudo tee /etc/systemd/system/dbo-collector.service >/dev/null <<EOT
[Unit]
Description=Delhi Bus Observatory collector
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
ExecStart=/bin/sh $HOME/delhi-bus-observatory/scripts/run-collector.sh --foreground
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOT
```
```
sudo systemctl daemon-reload && sudo systemctl enable --now dbo-collector
```

Check after a minute:

```
sh ~/delhi-bus-observatory/scripts/status.sh
```

## 4. Watchdog and nightly job

```
(crontab -l 2>/dev/null; echo "*/5 * * * * sh $HOME/delhi-bus-observatory/scripts/watchdog.sh"; echo "30 2 * * * sh $HOME/delhi-bus-observatory/scripts/nightly.sh") | crontab -
```

## 5. Alerts

A server has no phone screen, so set up at least one of these in
`~/.dbo.env` (see the comments in that file): `DBO_NTFY_TOPIC` (ntfy app on
your phone), email (`DBO_SMTP_...`), and `DBO_PING_URL` (healthchecks.io,
which emails you if the server itself goes down). Then:

```
sh ~/delhi-bus-observatory/scripts/test-alert.sh
```

## 6. Connect Google Drive

A server has no browser, so the Google sign-in happens on your own
computer:

1. On your computer, install rclone (https://rclone.org/downloads/).
2. On the server run `rclone config`: `n`, name `gdrive`, storage `drive`,
   client_id and secret empty, scope `drive.file`, advanced `n`, and answer
   `n` to "Use web browser to automatically authenticate".
3. rclone then shows a command starting with `rclone authorize "drive"`.
   Run that on your computer, sign in to Google in the browser that opens,
   and copy the long code it prints back into the server prompt.
4. Shared Drive `n`, keep `y`, quit `q`. Then:

```
rclone mkdir gdrive:DelhiBusObservatory && rclone lsd gdrive:
```

## Everyday commands

| What | Command |
|---|---|
| Is it working? | `sh ~/delhi-bus-observatory/scripts/status.sh` |
| Stop / start | `sudo systemctl stop dbo-collector` / `sudo systemctl start dbo-collector` |
| Get updates | `cd ~/delhi-bus-observatory && git pull && sudo systemctl restart dbo-collector` |
| Service log | `journalctl -u dbo-collector -n 50` |
