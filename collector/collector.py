"""MRU-5G, WAN traffic and NAT exporter for OneOS6, using NETCONF.

Keeps one NETCONF session (SSH subsystem) to the router, reads the cellular
state data and the NAT statistics every INTERVAL seconds with a read-only <get>,
and serves the values in Prometheus format. Standard library only; needs an
OpenSSH client.
"""

import calendar
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_NS = "urn:ietf:params:xml:ns:netconf:base:1.0"
ONEOS_NS = "http://oneaccess-net.com/oneos/infrastructure"
END = b"]]>]]>"
MAX_MESSAGE = 4 * 1024 * 1024

HELLO = (f'<?xml version="1.0" encoding="UTF-8"?><hello xmlns="{BASE_NS}">'
         "<capabilities><capability>urn:ietf:params:netconf:base:1.0"
         "</capability></capabilities></hello>")

# Only these subtrees are requested: three cellular ones and the NAT statistics.
FILTER = (f'<cellular-ru xmlns="{ONEOS_NS}/outdoor5g">'
          + "".join(f'<{name} xmlns="{ONEOS_NS}/cellular-ru-{name}"/>'
                    for name in ("network", "status", "context"))
          + "</cellular-ru>"
          + '<system xmlns="http://oneaccess-net.com/oneos/glob"><ip>'
          '<nat xmlns="http://oneaccess-net.com/oneos/ipservices/nat">'
          "<statistics/></nat></ip></system>")

# OneOS6 power history (needs `system power-consumption historical-stats enable`),
# requested separately so a router without it cannot break the other metrics.
POWER_FILTER = ('<power-consumption xmlns="http://oneaccess-net.com/oneos/'
                'infrastructure/hwmgr-stats-show"><historical-stats/>'
                "</power-consumption>")
POWER_WINDOWS = {"stat-15-min": "15m", "stat-2-hours": "2h",
                 "stat-24-hours": "24h"}

# Values outside these ranges are placeholders (for example SNR 254 or -32768).
LIMITS = {
    "rsrp": (-156.0, -30.0),
    "rsrq": (-43.0, 20.0),
    "snr": (-30.0, 50.0),
    "rssi": (-130.0, -1.0),
    "txpower": (-60.0, 35.0),
    "cqi": (0.0, 15.0),
}


def number(text, kind=None):
    """Return text as a float, or None if it is not a number or is implausible."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if kind:
        low, high = LIMITS[kind]
        if not low <= value <= high:
            return None
    return value


def local(element):
    """Tag name without its namespace."""
    return element.tag.rsplit("}", 1)[-1]


def values(element):
    """Direct leaf children as a dict of stripped strings."""
    return {local(c): (c.text or "").strip() for c in element if len(c) == 0}


def entries(root, name):
    return [e for e in root.iter() if local(e) == name]


def add(out, name, labels, raw, kind=None):
    value = number(raw, kind)
    if value is not None:
        out.append((name, labels, value))


def parse_network(entry):
    """Metrics from one networkList entry."""
    info = values(entry)
    out = [("mru_info", {
        "operator": info.get("currentOperator", ""),
        "technology": info.get("RAT", ""),
        "service": info.get("serviceOption", ""),
        "roaming": info.get("roaming", ""),
        "plmn": info.get("PLMN", ""),
    }, 1), ("mru_attached", {}, int(info.get("PSAS") == "attached"))]
    for name, key, unit in (("rssi", "RSSI", "dbm"), ("rsrq", "RSRQ", "db"),
                            ("rsrp", "RSRP", "dbm"), ("snr", "SNR", "db")):
        add(out, f"mru_{name}_{unit}", {}, info.get(key), name)

    seen = set()
    nr_active = 0
    for item in entries(entry, "Band_list"):
        band = values(item)
        labels = {"role": band.get("type", ""), "rat": band.get("RAT", ""),
                  "band": band.get("band", ""),
                  "earfcn": band.get("earfcn", "")}
        key = tuple(labels.values())
        if key in seen:
            continue
        seen.add(key)
        state = band.get("state", "").lower()
        active = int("deactivated" not in state
                     and ("activated" in state
                          or state.startswith("registered")
                          or state in ("noconn", "connect")))
        if labels["rat"].lower() == "5g" and active:
            nr_active = 1
        out.append(("mru_band_active", labels, active))
        # One series per cell while the band is in use: a new cell is a new series.
        pci = number(band.get("pci"))
        if active and pci is not None:
            out.append(("mru_band_cell", dict(labels, pci=str(int(pci))), 1))
        for metric, leaf, kind in (
                ("mru_band_rsrp_dbm", "RSRP", "rsrp"),
                ("mru_band_rsrq_db", "RSRQ", "rsrq"),
                ("mru_band_snr_db", "SINR", "snr"),
                ("mru_band_rssi_dbm", "RSSI", "rssi"),
                ("mru_band_txpower_dbm", "txPower", "txpower"),
                ("mru_band_cqi", "CQI", "cqi"),
                ("mru_band_pci", "pci", None),
                ("mru_band_downlink_bandwidth_mhz", "dlBw", None)):
            add(out, metric, labels, band.get(leaf), kind)

    for item in entries(entry, "RxLevel_list"):
        level = values(item)
        # An unused antenna reports 0.0 everywhere: skip it as a whole.
        if number(level.get("RSRP"), "rsrp") is None:
            continue
        labels = {"antenna": level.get("antenna", ""),
                  "mode": level.get("mode", "")}
        for metric, leaf, kind in (("mru_antenna_rsrp_dbm", "RSRP", "rsrp"),
                                   ("mru_antenna_rsrq_db", "RSRQ", "rsrq"),
                                   ("mru_antenna_snr_db", "SINR", "snr")):
            add(out, metric, labels, level.get(leaf), kind)
    out.append(("mru_5g_active", {}, nr_active))
    return out


def parse_status(entry):
    """Temperatures and thermal mitigation from one statusList entry."""
    out = []
    for item in entries(entry, "Temperature_list"):
        reading = values(item)
        add(out, "mru_temperature_celsius",
            {"sensor": reading.get("sensor", "")}, reading.get("temperature"))
    for element in entry.iter():
        if local(element).endswith("_dsc_state"):
            add(out, "mru_thermal_mitigation_state",
                {"sensor": local(element)}, element.text)
    return out


def parse_context(root, controller):
    """WAN counters of the cellular data contexts."""
    out = []
    for item in entries(root, "context_data_list"):
        context = values(item)
        interface = context.get("ctx_vlanInterface", "")
        if (context.get("ctx_controllerId") != controller
                or not interface or interface.startswith(("<", "-"))):
            continue
        labels = {"interface": interface}
        up = "up" in (context.get("ctx_ipv4OperState"),
                      context.get("ctx_ipv6OperState"))
        out.append(("wan_up", labels, int(up)))
        # When the data context reconnects the router first reports the link down with
        # all counters 0, then up with the OLD counters and an uptime of 0, and only then
        # the fresh counters. Rate and increase queries count the jump 0 -> old value as
        # real traffic (1.8 GB in one step on 2026-12-03 09:09 UTC). Publish the counters
        # only while the context is up and its uptime has started, so that a reconnect
        # leaves a gap and one clean counter reset.
        uptime = number(context.get("ctx_ipv4Uptime"))
        settled = up and (uptime is None or uptime > 0)
        for metric, leaf in (
                ("wan_receive_bytes_total", "ctx_RxBytesOk"),
                ("wan_transmit_bytes_total", "ctx_TxBytesOk"),
                ("wan_receive_packets_total", "ctx_RxPacketsOk"),
                ("wan_transmit_packets_total", "ctx_TxPacketsOk"),
                ("wan_receive_errors_total", "ctx_RxPacketsError"),
                ("wan_transmit_errors_total", "ctx_TxPacketsError"),
                ("wan_receive_overflows_total", "ctx_RxPacketsOverflow"),
                ("wan_transmit_overflows_total", "ctx_TxPacketsOverflow"),
                ("wan_connection_uptime_seconds", "ctx_ipv4Uptime")):
            if settled or leaf == "ctx_ipv4Uptime":
                add(out, metric, labels, context.get(leaf))
    return out


def parse_nat(root):
    """NAT session counts and counters; nothing if the router does not report them."""
    out = []
    for item in entries(root, "statistics"):
        stats = values(item)
        if "sess-activ" not in stats:
            continue
        for metric, leaf in (
                ("nat_sessions_active", "sess-activ"),
                ("nat_sessions_closed_total", "sess-closed"),
                ("nat_translated_in_packets_total", "in-trans"),
                ("nat_translated_out_packets_total", "out-trans"),
                ("nat_dropped_in_packets_total", "in-drops"),
                ("nat_dropped_out_packets_total", "out-drops"),
                ("nat_sessions_dropped_memory_total", "mem-drops"),
                ("nat_session_allocation_failures_total", "alloc-drop")):
            add(out, metric, {}, stats.get(leaf))
        break
    return out


def row_time(row):
    """Router-local time of a history row as seconds, as if it were UTC."""
    try:
        return calendar.timegm(time.strptime(
            f"{row['date']} {row['rtc']}", "%Y-%m-%d %H:%M:%S"))
    except (KeyError, ValueError):
        return None


def parse_power(root, now=None):
    """Min, max and average power of the last finished OneOS history interval.

    The newest row of each table is the interval still running; it is stamped
    with the router's clock, which gives the router's offset from UTC. The row
    before it is the last finished interval: it is returned with its own end
    time as the sample timestamp (milliseconds), so a chart shows each
    average at the moment its interval ended. Values are in watts."""
    now = time.time() if now is None else now
    out = []
    for converter in entries(root, "powerconverters"):
        name = values(converter).get("hs_pwrname", "")
        for table in converter:
            window = POWER_WINDOWS.get(values(table).get("hist_name"))
            if local(table) != "history_tables" or window is None:
                continue
            rows = sorted(((row_time(values(r)), values(r))
                           for r in table if local(r) == "history_rows"
                           and row_time(values(r)) is not None),
                          key=lambda item: item[0])
            if len(rows) < 2:
                continue
            offset = round((rows[-1][0] - now) / 900) * 900
            ended, finished = rows[-2]
            labels = {"input": name, "window": window}
            for stat, leaf in (("min", "powerPIN_min"), ("max", "powerPIN_max"),
                               ("avg", "powerPIN_avg")):
                value = number(finished.get(leaf))
                if value is not None:
                    out.append(("oneos_power_watt", dict(labels, stat=stat),
                                value / 1000.0, int((ended - offset) * 1000)))
    return out


def parse_reply(root, controller):
    """All metrics from the reply to the <get> request."""
    out = []
    for list_name, parser in (("networkList", parse_network),
                              ("statusList", parse_status)):
        for entry in entries(root, list_name):
            if values(entry).get("ctrlId") == controller:
                out.extend(parser(entry))
    out.extend(parse_context(root, controller))
    out.extend(parse_nat(root))
    return out


def parse_iw_interfaces(text):
    """(interface, ssid) of every access point in the output of `iw dev`."""
    found, name, kind, ssid = [], None, None, None
    for line in text.splitlines() + ["Interface "]:
        words = line.split(None, 1)
        if not words:
            continue
        if words[0] == "Interface":
            if name and kind == "AP" and ssid:
                found.append((name, ssid))
            name, kind, ssid = (words[1].strip() if len(words) > 1 else None), None, None
        elif words[0] == "type" and len(words) > 1:
            kind = words[1].strip()
        elif words[0] == "ssid" and len(words) > 1:
            ssid = words[1].strip()
    return found


def parse_iw_stations(text):
    """MAC addresses in the output of `iw dev <interface> station dump`."""
    return sorted({m.group(1).lower() for m in re.finditer(
        r"^Station\s+((?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})", text, re.M)})


def wifi_metrics(interfaces, stations):
    """Client counts per access point and one series per connected client.

    stations maps an interface name to the list of client MAC addresses."""
    out = []
    for name, ssid in interfaces:
        macs = stations.get(name, [])
        out.append(("wifi_clients", {"interface": name, "ssid": ssid}, len(macs)))
        for mac in macs:
            out.append(("wifi_client_info",
                        {"interface": name, "ssid": ssid, "mac": mac}, 1))
    return out


def read_wifi():
    """Wi-Fi client metrics from `iw`; empty if iw is missing or fails."""
    try:
        run = lambda *args: subprocess.run(  # noqa: E731
            ["iw", *args], capture_output=True, text=True, timeout=10,
            check=True).stdout
        interfaces = parse_iw_interfaces(run("dev"))
        stations = {name: parse_iw_stations(run("dev", name, "station", "dump"))
                    for name, _ in interfaces}
    except (OSError, subprocess.SubprocessError):
        return []
    return wifi_metrics(interfaces, stations)


def render(metrics):
    """Prometheus text exposition format."""
    lines = []
    for name, labels, value, *stamp in metrics:
        if labels:
            inner = ",".join(
                '{}="{}"'.format(k, str(v).replace("\\", "\\\\")
                                 .replace('"', '\\"').replace("\n", " "))
                for k, v in labels.items())
            name = f"{name}{{{inner}}}"
        text = str(int(value)) if float(value).is_integer() else repr(float(value))
        lines.append(f"{name} {text}" + (f" {stamp[0]}" if stamp else ""))
    return "\n".join(lines) + "\n"


class NetconfSession:
    """One NETCONF 1.0 session over an SSH subprocess."""

    def __init__(self, command, timeout):
        self.command = command
        self.timeout = timeout
        self.process = None
        self.chunks = None
        self.buffer = b""
        self.message_id = 0

    def open(self):
        self.close()
        self.process = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0)
        self.chunks = queue.Queue()
        self.errors = []
        self.buffer = b""
        self.message_id = 0
        threading.Thread(target=self._read, args=(self.process, self.chunks),
                         daemon=True).start()
        threading.Thread(target=self._read_errors,
                         args=(self.process, self.errors), daemon=True).start()
        if local(self._receive()) != "hello":
            raise ConnectionError("no NETCONF hello from the router")
        self._send(HELLO)

    @staticmethod
    def _read(process, chunks):
        while True:
            try:
                data = process.stdout.read(65536)
            except (OSError, ValueError):
                data = b""
            chunks.put(data)
            if not data:
                return

    @staticmethod
    def _read_errors(process, errors):
        try:
            for line in process.stderr:
                errors.append(line.decode("utf-8", "replace").strip())
                del errors[:-5]
        except (OSError, ValueError):
            pass

    def _send(self, message):
        self.process.stdin.write(message.encode() + END)

    def _receive(self):
        deadline = time.monotonic() + self.timeout
        while END not in self.buffer:
            try:
                data = self.chunks.get(
                    timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError("no answer from the router") from None
            if not data:
                time.sleep(0.2)
                raise ConnectionError("SSH session ended: "
                                      + " | ".join(self.errors))
            self.buffer += data
            if len(self.buffer) > MAX_MESSAGE:
                raise ConnectionError("reply too large")
        message, self.buffer = self.buffer.split(END, 1)
        if b"<!DOCTYPE" in message:
            raise ConnectionError("unexpected document type in reply")
        try:
            return ET.fromstring(message.strip())
        except ET.ParseError as error:
            raise ConnectionError(f"invalid XML from router: {error}") from None

    def get(self, subtree):
        if self.process is None or self.process.poll() is not None:
            raise ConnectionError("NETCONF session is not open")
        self.message_id += 1
        self._send(f'<rpc message-id="{self.message_id}" xmlns="{BASE_NS}">'
                   f'<get><filter type="subtree">{subtree}</filter></get></rpc>')
        reply = self._receive()
        if reply.get("message-id") != str(self.message_id):
            raise ConnectionError("reply does not match the request")
        problems = entries(reply, "rpc-error")
        if problems:
            text = " ".join(" ".join(problems[0].itertext()).split())
            raise ConnectionError(f"router returned an error: {text[:300]}")
        return reply

    def close(self):
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            for pipe in (self.process.stdin, self.process.stdout,
                         self.process.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            self.process = None


class Collector:
    def __init__(self, session, controller, interval):
        self.session = session
        self.controller = controller
        self.interval = interval
        self.lock = threading.Lock()
        self.metrics = []
        self.power = []
        self.wifi = []
        self.last_success = 0.0
        self.duration = 0.0

    def poll_wifi(self):
        wifi = read_wifi()
        with self.lock:
            self.wifi = wifi

    def poll(self):
        started = time.monotonic()
        if self.session.process is None:
            self.session.open()
        metrics = parse_reply(self.session.get(FILTER), self.controller)
        names = {m[0] for m in metrics}
        complete = {"mru_info", "wan_up"} <= names
        if not complete:
            print("reply lacks radio or WAN data; found: "
                  + (", ".join(sorted(names)) or "nothing (check the user's "
                     "read access)"), flush=True)
        try:
            power = parse_power(self.session.get(POWER_FILTER))
        except ConnectionError as error:
            # Only a refusal of this request is tolerated (statistics off).
            if not str(error).startswith("router returned an error"):
                raise
            power = []
        with self.lock:
            self.metrics = metrics
            self.power = power
            self.duration = time.monotonic() - started
            if complete:
                self.last_success = time.time()

    def forever(self):
        delay = self.interval
        while True:
            started = time.monotonic()
            self.poll_wifi()
            try:
                self.poll()
                delay = self.interval
            except (OSError, TimeoutError) as error:
                print(f"poll failed: {error}", flush=True)
                self.session.close()
                with self.lock:
                    self.metrics = []
                    self.power = []
                # Back off so a refused key does not hammer the router.
                delay = min(max(delay * 2, self.interval), 600)
            time.sleep(max(1.0, delay - (time.monotonic() - started)))

    def exposition(self):
        with self.lock:
            fresh = time.time() - self.last_success < 3 * self.interval
            names = {m[0] for m in self.metrics}
            up = int(fresh and {"mru_info", "wan_up"} <= names)
            status = [("mru_up", {}, up),
                      ("mru_poll_duration_seconds", {}, round(self.duration, 3)),
                      ("mru_last_success_timestamp_seconds", {},
                       int(self.last_success))]
            return render(status + (self.metrics + self.power if fresh else [])
                          + self.wifi)


def ensure_key(path):
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                        "-C", "mru5g-collector", "-f", path], check=True)
    with open(path + ".pub", encoding="utf-8") as handle:
        return handle.read().strip()


def main():
    env = os.environ.get
    user = env("ROUTER_USER", "mrucollector")
    host = env("ROUTER_HOST", "127.0.0.1")
    netconf_port = env("NETCONF_PORT", "830")
    controller = env("CONTROLLER", "0")
    interval = max(10, int(env("INTERVAL", "30")))
    listen, port = env("LISTEN", "127.0.0.1:9877").rsplit(":", 1)
    key = env("SSH_KEY", "/keys/id_ed25519")

    if not re.fullmatch(r"\d{1,2}", controller):
        sys.exit("CONTROLLER must be a number")

    command = shlex.split(env("SSH_COMMAND", "ssh")) + [
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
    if key:
        public = ensure_key(key)
        print("Authorize this public key for the router user "
              f"'{user}':\n{public}", flush=True)
        command += ["-i", key, "-o", "IdentitiesOnly=yes",
                    "-o", "StrictHostKeyChecking=accept-new",
                    "-o", "UserKnownHostsFile="
                    + os.path.join(os.path.dirname(key), "known_hosts")]
    command += ["-p", netconf_port, "-l", user, "-s", host, "netconf"]

    collector = Collector(NetconfSession(command, timeout=30),
                          controller, interval)
    threading.Thread(target=collector.forever, daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = collector.exposition().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    print(f"Serving http://{listen}:{port}/metrics", flush=True)
    ThreadingHTTPServer((listen, int(port)), Handler).serve_forever()


if __name__ == "__main__":
    main()
