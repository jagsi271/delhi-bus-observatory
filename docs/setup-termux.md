# Run the collector on an Android phone (Termux)

This keeps an old or spare Android phone collecting bus positions 24/7.
Every command below is copied and pasted as is. The only thing you type
yourself is marked **PASTE_YOUR_KEY_HERE**.

You need: an Android phone that stays plugged in, on Wi-Fi, with at least
4 GB free. About 30 minutes.

## 1. Install the three apps (all from F-Droid)

Install from **F-Droid** (https://f-droid.org), not the Play Store. The
three apps must come from the same place or they cannot talk to each other.

1. Termux
2. Termux:API (lets the collector show phone notifications)
3. Termux:Boot (starts the collector when the phone restarts)

Open **Termux:Boot** once after installing it, then close it. That is all it
needs.

## 2. Stop Android from killing it

Android shuts down background apps to save battery. For each of **Termux**,
**Termux:API** and **Termux:Boot**:

- Settings > Apps > (the app) > Battery > **Unrestricted** (on some phones:
  "Don't optimise", "No restrictions" or "Allow background activity").
- On Xiaomi, Oppo, Vivo, Realme and OnePlus phones also turn on
  **Autostart** for the app (Settings > Apps > Autostart, or in the phone's
  Security / Phone Manager app), and lock Termux in the recent-apps screen
  (open recents, long-press Termux, tap the lock).

The site https://dontkillmyapp.com shows the exact steps for each brand.

## 3. Install the tools

Open Termux and paste these lines one at a time. Answer `Y` if asked.

```
pkg update -y && pkg upgrade -y
```
```
pkg install -y python git rclone cronie termux-api nano
```

## 4. Get the code

```
git clone https://github.com/jagsi271/delhi-bus-observatory ~/delhi-bus-observatory
```

## 5. Add your key (private settings file)

```
cp ~/delhi-bus-observatory/docs/dbo.env.example ~/.dbo.env && chmod 600 ~/.dbo.env && nano ~/.dbo.env
```

In the editor, replace **PASTE_YOUR_KEY_HERE** with your Transport Stack key
(long-press > Paste). Save with **Ctrl+O** then **Enter**, and quit with
**Ctrl+X** (Ctrl is on the extra keys row above the keyboard).

The key lives only in this file on your phone. It is never uploaded.

## 6. Start it and check it

```
sh ~/delhi-bus-observatory/scripts/run-collector.sh
```

Wait one minute, then:

```
sh ~/delhi-bus-observatory/scripts/status.sh
```

You should see "Running: yes" and polls marked `ok` with about 1,500 to
4,000 buses each.

Test the phone notification:

```
sh ~/delhi-bus-observatory/scripts/test-alert.sh
```

## 7. Keep it running through restarts

```
mkdir -p ~/.termux/boot && cp ~/delhi-bus-observatory/scripts/termux-boot.sh ~/.termux/boot/start-dbo.sh && chmod +x ~/.termux/boot/start-dbo.sh
```

Then set up the watchdog (every 5 minutes) and the nightly job (02:30):

```
(crontab -l 2>/dev/null; echo "*/5 * * * * sh $HOME/delhi-bus-observatory/scripts/watchdog.sh"; echo "30 2 * * * sh $HOME/delhi-bus-observatory/scripts/nightly.sh") | crontab -
```
```
sh ~/.termux/boot/start-dbo.sh
```

To check: restart the phone, wait two minutes, open Termux and run the
status command from step 6.

## 8. Connect Google Drive for the nightly upload

```
rclone config
```

Answer like this (press Enter for anything not listed):

- `n` (new remote), name: `gdrive`
- Storage: type `drive`
- client_id, client_secret: Enter (leave empty)
- scope: type `drive.file` (rclone can then see only the files it uploads)
- Edit advanced config: `n`
- Use web browser to automatically authenticate: `y`. A Google sign-in
  page opens in your phone's browser. If it does not, long-press the link
  Termux shows, copy it and open it in the browser. Sign in and allow.
- Shared Drive: `n`, then `y` to keep the remote, then `q` to quit.

Check it, then run tonight's job by hand once:

```
rclone mkdir gdrive:DelhiBusObservatory && rclone lsd gdrive:
```

After the first full day, check `~/dbo-data/logs/nightly.log` and the
`DelhiBusObservatory` folder in your Drive.

## Optional: alerts when the phone itself dies

A phone that is switched off cannot warn you. Two free options:

- **healthchecks.io**: make a check with a 5-minute period, copy its ping
  address into `DBO_PING_URL` in `~/.dbo.env`. If the pings stop, it
  emails you.
- **ntfy**: install the ntfy app on your main phone, subscribe to a long
  random topic name, and put the same name in `DBO_NTFY_TOPIC`. Feed and
  collector alerts then reach your main phone too.

## Everyday commands

| What | Command |
|---|---|
| Is it working? | `sh ~/delhi-bus-observatory/scripts/status.sh` |
| Stop | `sh ~/delhi-bus-observatory/scripts/stop-collector.sh` |
| Start | `sh ~/delhi-bus-observatory/scripts/run-collector.sh` |
| Get updates | `cd ~/delhi-bus-observatory && git pull` then stop and start |
| Free space | `df -h ~` |

The collector warns you when free space drops below 2 GB. Each night it
deletes raw files older than 14 days, but only once Drive has a checked copy.
