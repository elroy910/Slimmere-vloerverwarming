# Deploy on a local Linux server

Use Docker Engine 28 or later and Docker Compose 2.30 or later. The server needs access to the thermostat on TCP port 6668. [Install Docker Engine](https://docs.docker.com/engine/install/), [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/)

## 1. Put the project on the server

Clone the project into a private directory on the server, or copy it over SSH from your current project folder. Replace `user@server` with your own SSH login.

```sh
ssh user@server 'mkdir -p ~/magnum-heating && chmod 700 ~/magnum-heating'
scp Dockerfile .dockerignore compose.yaml requirements.txt heating.py heating_status.py .env.example thermostat.env.example user@server:magnum-heating/
```

### Tip for permission errors under `/opt`

If `mkdir` returns **Permission denied** or `chmod` returns **Operation not permitted**, use your normal SSH account with sudo access. Replace both instances of `user` with that account name.

```sh
ssh -t user@server 'sudo install -d -m 700 -o user /opt/docker-projects/magnum-heating'
```

The `-t` option lets sudo prompt for your password. The command creates the directory if needed, gives your SSH account ownership, and sets mode `700`. If sudo refuses the command, check your permissions with `ssh -t user@server 'sudo -l'`.

For any copy commands below, use `user@server:/opt/docker-projects/magnum-heating/` as the destination if you chose this path. Use the same directory when you run Compose on the server.

### Set up the private thermostat configuration

For a fresh install, [get the thermostat details and fill in the configuration](README.md#2-find-the-thermostat-details) in the server’s project directory. When moving an existing installation, copy your working config over SSH from the original project folder.

```sh
scp thermostat.env user@server:magnum-heating/
```

On the server, enter the project directory and run `chmod 600 thermostat.env`. The current local key belongs only in this private file.

## 2. Set where the status page is reachable

For host-only access, the default page is [http://127.0.0.1:8088/](http://127.0.0.1:8088/). To allow other devices on your private LAN, find the server’s IPv4 address and LAN subnet with `ip -4 addr show` and `ip -4 route`.

On the server, copy [`.env.example`](.env.example) to `.env` next to `compose.yaml` and edit the values. The following example is for a server at `192.168.1.20` on a `192.168.1.0/24` LAN. Use your own address and subnet.

```dotenv
STATUS_BIND_IP=192.168.1.20
STATUS_ALLOWED_CIDR=192.168.1.0/24
STATUS_PORT=8088
```

The `.env` file contains only status-page settings, and mode `600` is optional for it. Compose publishes the page on the chosen address and the app checks requests against the allowed subnet. Keep the port free of internet-facing proxies and router port forwarding. Docker-published ports can bypass ordinary UFW rules, so use a router ACL or a Docker-aware firewall if you also restrict access at the network level. [Docker and firewall rules](https://docs.docker.com/engine/network/packet-filtering-firewalls/)

## 3. Check and start the server copy

In the server’s project directory, build the image.

```sh
docker compose build heating
```

When moving the scheduler from another machine, run `docker compose stop heating` on that machine before continuing. One scheduler should control the thermostat at a time.

Put the thermostat in **Manual** mode with **°C** selected. On the server, run the read-only check and compare its output with the thermostat display before starting the service.

```sh
docker compose run --rm heating check
docker compose up -d heating
docker compose ps heating
docker compose logs --tail 30 heating
```

Open the status page from an allowed device using the server address and published port, for example `http://192.168.1.20:8088/`. Check that the page shows the current set temperature, the active time range, and a recent thermostat check. If you have an excluded guest network, verify that the page is inaccessible from it.

For updates, copy the changed project files and run `docker compose up -d --build heating` on the server. If a move fails, stop the server copy and start the old copy with `docker compose up -d heating`.
