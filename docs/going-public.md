# Putting the app on the internet

For a Linux server (the commands are for Debian and Ubuntu) and anyone with the link, without
a password. The app runs as a service that only the server itself can reach. Caddy stands in
front of it, takes care of HTTPS and passes visitors on.

You need:

- a domain name, such as `drawings.example.com`, whose DNS record points to the server,
- ports 80 and 443 open to the internet. **Close port 5050**, it is not needed any more,
- Python 3.9 or newer, and 4 GB of memory or more for files up to 50 MB. With 2 GB, smaller
  parts still work and larger ones are turned down with a message.

## Setting it up

    # The app, under its own user
    sudo apt install -y git python3-venv caddy
    sudo git clone https://github.com/00johnny/stl_to_image /opt/stl_to_image
    cd /opt/stl_to_image
    sudo python3 -m venv venv
    sudo venv/bin/pip install -r requirements.txt
    sudo useradd --system --no-create-home stl-drawings
    sudo cp deploy/stl-drawings.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now stl-drawings

    # HTTPS. This replaces Caddy's settings: if it serves other sites, add the block to them instead.
    sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
    sudo nano /etc/caddy/Caddyfile          # put in your domain name
    sudo systemctl reload caddy

If the app was started on this server by hand before, stop that one first. Then open
`https://your-domain` and draw a part. If something is wrong, look here:

    sudo systemctl status stl-drawings
    sudo journalctl -u stl-drawings -n 50
    sudo journalctl -u caddy -n 50

To update later:

    cd /opt/stl_to_image && sudo git pull && sudo venv/bin/pip install -r requirements.txt && sudo systemctl restart stl-drawings

## What strangers can and can't do

| | |
|---|---|
| Files up to 50 MB | larger ones are turned down |
| One drawing or check: 120 seconds, up to 4.5 GB of memory | then it is stopped, and the others go on |
| 60 new drawings in 10 minutes per visitor | each change of a setting is a new drawing |
| 6 requests at a time per visitor, 16 waiting in all | then the page says the server is busy |
| Uploads and drawings | kept in memory only, removed 30 minutes after last use, and with the service above never written to the disk |
| Someone else's drawing | can only be opened with its random address |

On a server with little memory the memory limit is lower. To change a limit, create
`/opt/stl_to_image/.env` with the lines you need from `.env.example`, and restart the
service. For larger files also raise `max_size` in the Caddyfile.

Visitors are told apart by their address, so people in one office count as one visitor.

## Without the service or a domain name

`PUBLIC=1 ./run.sh` starts the app with the same limits. It still listens on this computer only,
and expects a proxy such as Caddy or nginx in front. The proxy has to send `X-Forwarded-For`
and `X-Forwarded-Proto`: Caddy does, nginx needs to be told. With Cloudflare in front of Caddy
all visitors look like one, unless you set `trusted_proxies` in the Caddyfile and `PROXIES=2` here.

`HOST=0.0.0.0 ./run.sh` lets others reach port 5050 directly, for a short test. There is no HTTPS then, so
anyone on the way can read the files: use it only with parts that are no secret.

## Before you share the link

Anyone who uploads an invention that is not filed yet trusts you with it. The page says how long
files are kept. If you change what the app does with them, change that text too.
