# Run the collector on a free Oracle Cloud server

This guide sets up a small Linux server on Oracle Cloud's **Always Free**
tier and runs the collector on it, all from your Android phone. It costs
nothing as long as you stay inside the free limits in part 3.

Checked against Oracle's own pages in December 2026. Oracle changes its
screens now and then, so a button may be worded a little differently from
what is written here.

You will need:

- an email address and a mobile number
- a **credit card**, or a debit card that works like a credit card (more in
  part 1)
- your Android phone with **Termux** installed from F-Droid
  (the same Termux as in `docs/setup-termux.md`)
- your Transport Stack API key, and the static GTFS zip you downloaded

Every grey box is copied and pasted as it is. In Termux, long-press and
choose **Paste**. Only two things are typed by you: your key
(**PASTE_YOUR_KEY_HERE**) and your server's address (**SERVER_IP**).

---

## Part 1. Make the Oracle account

1. Open https://www.oracle.com/cloud/free/ and press **Start for free**.
2. Fill in your country (India), name and email. Use your real name and
   the address your card is registered to, because Oracle checks them
   against the card.
3. **Home region.** Pick **India West (Mumbai)** or **India South
   (Hyderabad)**. Either is fine. This choice is permanent: Oracle's own
   help says the home region can't be changed later, and the free server
   only stays free in the home region.
4. Verify your mobile number with the code Oracle texts you.
5. **Card check.** Oracle places a small temporary hold on the card to
   check it is real. Oracle says this is not a charge and banks remove it
   in 3 to 5 days. Oracle accepts credit cards and debit cards that work
   like credit cards. It does **not** accept debit cards that need a PIN,
   prepaid cards, or virtual single-use cards.
6. Accept the agreement and finish. The account can take a few minutes,
   sometimes longer, to be ready. You get an email when it is.

**If Oracle refuses the sign-up** ("unable to process", "transaction
declined"):

- Check that the name and address match the card exactly.
- Turn off any VPN and try again from your normal connection.
- Try a different credit card. Indian debit cards often fail; a credit card
  usually works.
- Use the chat button on Oracle's sign-up page and ask support to check the
  account.
- Oracle allows one free account per person, so don't make a second account
  with another email.

You get a 30-day trial with credit as well. You don't need it. Everything in
this guide is Always Free, and stays free after the 30 days end.

---

## Part 2. Make a key for your phone (Termux)

This is the lock-and-key pair your phone uses to log in to the server. Do
it before creating the server, because you paste it in while creating it.

Open Termux and paste:

```
pkg update -y && pkg install -y openssh rclone
```
```
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
```
```
cat ~/.ssh/id_ed25519.pub
```

The last command prints one line starting with `ssh-ed25519`. Long-press,
select that whole line and copy it. This is the **public** half and is safe
to paste into Oracle. Never copy or share the file `~/.ssh/id_ed25519`
(without `.pub`).

---

## Part 3. Stay inside the free limits

Keep to these and nothing is charged:

- Make everything in your **home region** (Mumbai or Hyderabad, whichever you
  chose).
- Only pick shapes and images marked **Always Free-eligible**.
- Use **one** server as in part 4 (1 OCPU and 6 GB on Ampere, or one
  E2.1.Micro). The Ampere allowance is 2 OCPUs and 12 GB in total, so one
  server of 1 OCPU and 6 GB uses half of it.
- Keep the boot disk at the default size. Total disk across all your servers
  must stay under 200 GB.
- Don't press **Upgrade to Pay As You Go** unless you decide to after
  reading part 12.
- Don't add load balancers, databases or extra disks.

Optional safety net: in the menu go to **Billing & Cost Management** >
**Budgets** > **Create budget**, set an amount such as ₹100 and an email
alert. If anything ever starts costing money, Oracle emails you.

---

## Part 4. Create the server

1. Sign in at https://cloud.oracle.com. Check that the region shown at the
   top is your home region.
2. Open the menu (☰) > **Compute** > **Instances** > **Create instance**.
3. **Name:** `dbo-collector`.
4. **Image:** press **Change image** (or Edit) > **Ubuntu** > **Canonical
   Ubuntu 24.04**.
5. **Shape:** press **Change shape** > **Virtual machine** > **Ampere** >
   **VM.Standard.A1.Flex**. Set **OCPUs 1** and **Memory 6 GB**.
6. **Networking:** keep the defaults (a new virtual cloud network and a
   public subnet). Make sure **Assign a public IPv4 address** is on.
7. **Add SSH keys:** choose **Paste public keys** and paste the line you
   copied in part 2.
8. **Boot volume:** leave as it is.
9. Press **Create**. After a minute or two the server shows **Running**.
   Copy its **Public IP address**. That is your **SERVER_IP**.

**If you see "Out of capacity" or "Out of host capacity":** Oracle has no
free Ampere machines left in your region at that moment. This is common and
not your fault. Your options:

- Press **Create** again a few hours later, or early in the morning. It often
  works on a later try. The Indian regions have one availability domain, so
  there isn't another one to switch to.
- Or use the small free machine instead: in step 5 choose **Specialty and
  previous generation** > **VM.Standard.E2.1.Micro** (1 GB memory). It is
  enough for the collector. After part 5, add the extra memory step in
  part 6.

---

## Part 5. Log in from your phone

In Termux (type your own address where it says SERVER_IP):

```
ssh ubuntu@SERVER_IP
```

The first time it asks "Are you sure you want to continue connecting?".
Type `yes` and press Enter. You are in when the line ends with
`ubuntu@dbo-collector:~$`.

To leave the server, type `exit`. To come back, run the `ssh` line again.

**Using a browser instead of the phone:** in the Oracle Console, press the
Cloud Shell icon (a small `>_` at the top right). It opens a terminal in the
browser. If you want to use it, run part 2's `ssh-keygen` and `cat` lines
there instead, before creating the server, and paste that key in part 4.
Cloud Shell's network may not be able to reach your server's public address;
if `ssh` just hangs there, use Termux.

---

## Part 6. Set up the server

Paste these on the server (after `ssh`), one box at a time.

Tools and India time:

```
sudo apt update && sudo apt install -y python3 git rclone nano
```
```
sudo timedatectl set-timezone Asia/Kolkata
```

**Only if you used the small E2.1.Micro machine**, add 2 GB of extra memory
(swap) so the nightly processing has room:

```
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Get the code:

```
git clone https://github.com/jagsi271/delhi-bus-observatory ~/delhi-bus-observatory
```

---

## Part 7. Add your API key (only on the server, never in the repo)

```
cp ~/delhi-bus-observatory/docs/dbo.env.example ~/.dbo.env && chmod 600 ~/.dbo.env && nano ~/.dbo.env
```

The file opens in the editor. Move to **PASTE_YOUR_KEY_HERE**, delete it and
paste your key in its place. Save with **Ctrl+O** then **Enter**, quit with
**Ctrl+X**. (In Termux, Ctrl is on the extra keys row above the keyboard.)

Why this is safe: `~/.dbo.env` lives only on your server, only your user can
read it (`chmod 600`), and it is outside the code folder, so it can never be
committed to GitHub. The collector reads it at start and never prints or
logs the key. Don't paste the key anywhere else, and don't run `cat` on this
file where someone can see your screen.

---

## Part 8. Copy the timetable (static GTFS) to the server

The nightly processing needs the GTFS zip at `~/delhi_buses_static_gtfs.zip`
on the server. Open a **second Termux session** on your phone (swipe in from
the left edge > **New session**) so this runs on the phone, not the server.

Let Termux see your Downloads folder (press **Allow** when Android asks):

```
termux-setup-storage
```

Copy the zip (this assumes the file in Downloads is called
`delhi_buses_static_gtfs_v1.zip`; change the name if yours differs):

```
scp ~/storage/downloads/delhi_buses_static_gtfs_v1.zip ubuntu@SERVER_IP:delhi_buses_static_gtfs.zip
```

---

## Part 9. Start the collector as a service

Back on the server (first Termux session). This makes the collector start
by itself when the server boots and restart within 30 seconds if it stops:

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

Watchdog every 5 minutes and the nightly job at 2:30 AM:

```
(crontab -l 2>/dev/null; echo "*/5 * * * * sh $HOME/delhi-bus-observatory/scripts/watchdog.sh"; echo "30 2 * * * sh $HOME/delhi-bus-observatory/scripts/nightly.sh") | crontab -
```

Wait a minute, then check:

```
sh ~/delhi-bus-observatory/scripts/status.sh
```

You want `running: yes`, a heartbeat a few seconds old, and recent polls
marked `ok`.

---

## Part 10. Alerts on your phone

A server has no screen, so alerts are how you find out something is wrong.
Set up both of these.

**ntfy (collector problems, such as the feed going down):**

1. Install the **ntfy** app from the Play Store.
2. In the app, press **+** and subscribe to a topic name only you would
   guess, such as `dbo-yourname-7392`.
3. On the server, open `nano ~/.dbo.env`, find `DBO_NTFY_TOPIC=` and put the
   same name after the `=`. Save and quit as before.

**healthchecks.io (the whole server going down):**

1. Make a free account at https://healthchecks.io and add a check with
   period **10 minutes** and grace **10 minutes**.
2. Copy its ping address (it starts `https://hc-ping.com/`).
3. On the server, `nano ~/.dbo.env`, put it after `DBO_PING_URL=`, save.

healthchecks.io emails you when the pings stop, which also covers the case
in part 12 where Oracle stops the server.

Then restart and send a test alert (it should appear on your phone):

```
sudo systemctl restart dbo-collector && sh ~/delhi-bus-observatory/scripts/test-alert.sh
```

---

## Part 11. Connect Google Drive (nightly upload)

The server has no browser, so the Google sign-in happens on your phone.

1. On the server run:

   ```
   rclone config
   ```

   Answer: `n` (new remote), name `gdrive`, storage `drive`, client_id and
   client_secret just Enter, scope `drive.file`, root folder and service
   account just Enter, advanced config `n`, and **`n`** to "Use web browser
   to automatically authenticate".

2. rclone now shows a line that starts with `rclone authorize "drive"`. Copy
   that whole line.
3. Switch to your **second Termux session** (the phone), paste that line and
   press Enter. It prints a web address; open it in your phone's browser,
   sign in to Google and allow access. Termux then prints a long code
   between arrows.
4. Copy the code, switch back to the server session and paste it at the
   `config_token>` prompt.
5. Shared Drive `n`, keep this remote `y`, quit `q`. Then:

```
rclone mkdir gdrive:DelhiBusObservatory && rclone lsd gdrive:
```

You should see `DelhiBusObservatory` in the list. Each night after 2:30 AM
the day's files appear in that Drive folder.

---

## Part 12. Can Oracle switch off a free server? Yes, and this one may count as idle

Oracle's rule, in its own words: idle Always Free compute instances may be
reclaimed. A server counts as idle when, over 7 days, its CPU use at the
95th percentile is under 20%, its network use is under 20%, and (for Ampere)
its memory use is under 20%.

The collector is very light. On a test machine, reading one feed of 3,000
buses took about 0.03 seconds of CPU, once every 20 seconds, which is well
under 1% of one CPU. It downloads about 4 MB every 10 minutes. So **expect
Oracle to treat this server as idle.**

What then happens, going by Oracle's emails as reported by users: Oracle
emails a warning and stops the server about a week later. The disk and data
stay. You can start it again in the Console (**Instances** > your server >
**Start**) as long as the shape is available in your region, and the
collector starts by itself because it is a service. healthchecks.io emails
you when it stops, so the gap in data is as long as it takes you to press
Start.

The way to stop this happening is to **upgrade the account to Pay As You
Go**. Oracle's warning email says converting to Pay As You Go keeps idle
servers from being stopped, and Oracle's FAQ says Always Free resources are
not charged after an upgrade; only use above the free limits is. The catch
is that anything you add beyond the free limits would then be charged to
your card, so set up the budget alert in part 3 if you upgrade. Some users
report that the upgrade is refused for their account; then the stop and
restart above is what you live with.

I don't suggest running fake load to look busy; it goes against the purpose
of Oracle's rule and could still be stopped.

Oracle may also suspend an account that nobody signs in to for 30 days or
more, so sign in to the Console once a month.

---

## Everyday commands (on the server, after `ssh ubuntu@SERVER_IP`)

| What | Command |
|---|---|
| Is it working? | `sh ~/delhi-bus-observatory/scripts/status.sh` |
| Stop / start | `sudo systemctl stop dbo-collector` / `sudo systemctl start dbo-collector` |
| Get updates | `cd ~/delhi-bus-observatory && git pull && sudo systemctl restart dbo-collector` |
| Service log | `journalctl -u dbo-collector -n 50` |
| Last night's job | `tail -n 30 ~/dbo-data/logs/nightly.log` |
| Disk space left | `df -h ~` |

Data credit: Open Transit Data, Department of Transport, GNCTD.
