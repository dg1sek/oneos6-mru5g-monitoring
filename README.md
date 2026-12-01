# OneOS6 MRU-5G monitoring

Monitor 5G signal quality and WAN traffic of a OneOS6 router with an MRU-5G, using containers
on the router that are deployed through [nuvla.io](https://nuvla.io).

    MRU-5G > OneOS6 <NETCONF- mru5g-collector <- VictoriaMetrics (vmui)
                               node_exporter  <-

| Nuvla app | Compose file | Purpose | Listens on |
|---|---|---|---|
| collector | `nuvla/collector.yml` | Per-band radio values, modem temperatures, WAN counters | `127.0.0.1:9877` |
| VictoriaMetrics | `nuvla/victoriametrics.yml` | Storage and dashboards | LAN address, 8428 |
| Portainer (optional) | `nuvla/portainer.yml` | Manage containers without Nuvla | LAN address, 9443 |

VictoriaMetrics also scrapes a Prometheus `node_exporter` on port 9100, which is not part of
this repository.

The router needs the FlexEdge/container feature, a NuvlaEdge and an ARM64 CPU.
The LAN address defaults to `192.168.164.1`; set `VM_LISTEN_ADDR` and `PORTAINER_LISTEN_ADDR`
to yours.

## Setup

1. In the GitHub repository, add the Actions secrets `DOCKERHUB_USERNAME` and
   `DOCKERHUB_TOKEN` (a Docker Hub access token with write permission). Push a tag such as
   `v0.1.0`; GitHub Actions tests the collector and publishes
   `dg1sek/dg1sek:mru5g-collector-<version>` for `linux/arm64` on Docker Hub. For a private
   Docker Hub repository, add registry credentials to the app in Nuvla.
2. In Nuvla, create one Docker application per compose file and deploy them.
3. Copy the public key printed in the `mru5g-collector` log.
4. On the router, create an **administrator** user with a strong password and authorize the key
   (replace `YourPasswordHere` and the key line):

       configure terminal
       user add mrucollector YourPasswordHere administrator
       ip ssh authorized-key mrucollector key "<public key line>"
       end
       show ip ssh

   `show ip ssh` must list the key. If the inline form does not persist, copy the key to a file
   under `/security/ssh/` and authorize that file instead.

   `user add` is for routers that keep CLI users in the password file. If the router keeps them in
   the running configuration, use
   `username mrucollector password YourPasswordHere administrator encrypted 0 type 2` and save the
   configuration. Do not delete the password file to switch between the two. If
   `user single-admin-user` is configured, only one administrator is possible: adding another can
   be rejected or remove the existing one.
5. Restart the collector (otherwise it retries with a growing delay, up to 10 minutes).

### Why an administrator

NETCONF operations such as `get` are only allowed for privilege level 15 (OneOS6 Data Book,
section 2.8.1). With level `user` the login works but the request fails with `access-denied`.

This means that **whoever obtains the collector's private key has full control of the router**.
The key is in the Docker volume of the deployment, so it is exposed to anyone who controls Docker
on the router, and to whoever can publish or deploy the image that runs with it. The account can
also log in with its password. Consider this before using the setup outside a lab; remove the
account when it is no longer needed.

## Dashboards

    http://<router>:8428/vmui/#/dashboards?g0.range_input=30m&g0.relative_time=last_30_minutes&g0.step_input=30s

Keep `g0.step_input`: without it the panels have been seen to load empty (HTTP 422).

vmui has no login unless `VM_USER` and `VM_PASSWORD` are set, and its API also allows deleting
data.

## Collector

`collector/collector.py` uses only the Python standard library and an OpenSSH client. It keeps
one NETCONF session (SSH subsystem `netconf`, port 830) and sends one read-only `<get>` every
`INTERVAL` seconds for three subtrees of `cellular-ru`:

| Subtree | Content used |
|---|---|
| `network` | Operator, technology, per-band and per-antenna signal values |
| `status` | Modem temperatures, thermal mitigation |
| `context` | WAN bytes, packets, errors, connection state and uptime |

The WAN counters are those of the cellular data context; they restart when the connection does.
Implausible values (for example SNR 254 or -32768) are dropped. `mru_up` is 0 when data is stale.

| Variable | Default |
|---|---|
| `ROUTER_USER` | `mrucollector` |
| `ROUTER_HOST` | `127.0.0.1` |
| `NETCONF_PORT` | `830` |
| `CONTROLLER` | `0` |
| `INTERVAL` | `30` (minimum 10) |
| `LISTEN` | `127.0.0.1:9877` |

NETCONF must be enabled on the router (`netconf-server`, `enable`, `transport ssh-listen`).

Tests:

    cd collector && python3 -m unittest -v test_collector
