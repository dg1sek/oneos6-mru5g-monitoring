"""Parser and session tests. Run: python3 -m unittest -v test_collector"""

import sys
import textwrap
import unittest
import xml.etree.ElementTree as ET

import collector

NS = "http://oneaccess-net.com/oneos/infrastructure"


def band(type_, rat, name, pci, earfcn, bandwidth, rsrp, sinr, state):
    return (f"<Band_list><type>{type_}</type><RAT>{rat}</RAT><band>{name}</band>"
            f"<pci>{pci}</pci><earfcn>{earfcn}</earfcn><dlBw>{bandwidth}</dlBw>"
            f"<txPower>-4.0</txPower><RSSI>-40.0</RSSI><RSRQ>-11.0</RSRQ>"
            f"<RSRP>{rsrp}</RSRP><SINR>{sinr}</SINR><CQI>12</CQI>"
            f"<SCS>&lt;n/a>\n</SCS><state>{state}</state></Band_list>")


def antenna(name, rsrp):
    return (f"<RxLevel_list><antenna>{name}</antenna><RSRP>{rsrp}</RSRP>"
            "<RSRQ>0.0</RSRQ><SINR>0.0</SINR><mode>5g</mode></RxLevel_list>")


REPLY = f"""<rpc-reply xmlns="urn:ietf:params:xml:ns:netconf:base:1.0" message-id="1">
<data><cellular-ru xmlns="{NS}/outdoor5g">
<network xmlns="{NS}/cellular-ru-network"><networkList><ctrlId>0</ctrlId>
<currentOperator>Example Net</currentOperator><roaming>Home</roaming>
<RSSI>-40.0</RSSI><RSRQ>-11.0</RSRQ><RSRP>-75.0</RSRP><SNR>6.0</SNR>
<RAT>5g-nsa</RAT><PSAS>attached</PSAS><PLMN>00101</PLMN>
<serviceOption>5G NR NSA</serviceOption>
{band("P", "4g", "B3", 481, 1300, 20, -75.0, 6.0, "Registered on home network")}
{band("S", "4g", "B7", 30, 3000, 20, -82.0, 254.0, "Configuration deactivated")}
{band("S", "5g", "N78", 373, 650400, 90, -78.0, 1.0, "Configuration activated")}
{band("S", "5g", "N28", 898, 153630, 10, -61.0, -32768.0, "Configuration deactivated")}
{antenna("prx", -74.0)}{antenna("rx2", 0.0)}
</networkList></network>
<status xmlns="{NS}/cellular-ru-status"><statusList><ctrlId>0</ctrlId>
<Temperature_list><sensor>modem-lte-sub6-pa2</sensor><temperature>-3</temperature></Temperature_list>
<pa_lte_sdr0_dsc_state>1</pa_lte_sdr0_dsc_state>
</statusList></status>
<context xmlns="{NS}/cellular-ru-context"><contextList><ctrlId>0</ctrlId>
<context_data_list><ctx_controllerId>0</ctx_controllerId>
<ctx_vlanInterface>TenGigE 1/0.1</ctx_vlanInterface>
<ctx_ipv4OperState>up</ctx_ipv4OperState><ctx_ipv6OperState>down</ctx_ipv6OperState>
<ctx_ipv4Uptime>39673</ctx_ipv4Uptime>
<ctx_TxBytesOk>909561439</ctx_TxBytesOk><ctx_RxBytesOk>11590576895</ctx_RxBytesOk>
<ctx_RxPacketsError>3</ctx_RxPacketsError></context_data_list>
<context_data_list><ctx_controllerId>0</ctx_controllerId>
<ctx_vlanInterface>&lt;not available>
</ctx_vlanInterface><ctx_ipv4OperState>--</ctx_ipv4OperState>
<ctx_RxBytesOk>0</ctx_RxBytesOk></context_data_list>
</contextList></context>
</cellular-ru>
<system xmlns="http://oneaccess-net.com/oneos/glob"><ip>
<nat xmlns="http://oneaccess-net.com/oneos/ipservices/nat"><statistics>
<sess-activ>114</sess-activ><sess-closed>10990</sess-closed>
<in-trans>1907400</in-trans><out-trans>1767284</out-trans>
<in-drops>0</in-drops><out-drops>71</out-drops><mem-drops>0</mem-drops>
<alloc-drop>0</alloc-drop>
<alg><alg-name>ftp</alg-name><in-trans-alg>0</in-trans-alg></alg>
</statistics></nat></ip></system>
</data></rpc-reply>"""


def lookup(metrics, name, **labels):
    return [v for n, l, v in metrics
            if n == name and all(l.get(k) == w for k, w in labels.items())]


class ParserTest(unittest.TestCase):
    def setUp(self):
        self.metrics = collector.parse_reply(ET.fromstring(REPLY), "0")

    def test_headline_and_info(self):
        self.assertEqual(lookup(self.metrics, "mru_rsrp_dbm"), [-75.0])
        self.assertEqual(lookup(self.metrics, "mru_info", operator="Example Net",
                                technology="5g-nsa", plmn="00101"), [1])
        self.assertEqual(lookup(self.metrics, "mru_attached"), [1])

    def test_bands(self):
        m = self.metrics
        self.assertEqual(len(lookup(m, "mru_band_active")), 4)
        self.assertEqual(lookup(m, "mru_band_rsrp_dbm", band="N78"), [-78.0])
        self.assertEqual(lookup(m, "mru_band_snr_db", band="N78"), [1.0])
        for name, active in (("B3", 1), ("B7", 0), ("N78", 1), ("N28", 0)):
            self.assertEqual(lookup(m, "mru_band_active", band=name), [active])
        self.assertEqual(lookup(m, "mru_5g_active"), [1])
        self.assertEqual(lookup(m, "mru_band_downlink_bandwidth_mhz",
                                band="N78", role="S"), [90.0])

    def test_cell_series_only_for_active_bands(self):
        cells = [l for n, l, v in self.metrics if n == "mru_band_cell"]
        self.assertEqual(sorted(c["band"] for c in cells), ["B3", "N78"])
        for c in cells:
            self.assertTrue(c["pci"].isdigit())

    def test_placeholders_are_dropped(self):
        m = self.metrics
        self.assertEqual(lookup(m, "mru_band_snr_db", band="B7"), [])
        self.assertEqual(lookup(m, "mru_band_snr_db", band="N28"), [])
        self.assertEqual(lookup(m, "mru_antenna_rsrp_dbm"), [-74.0])
        self.assertEqual(len(lookup(m, "mru_antenna_snr_db")), 1)

    def test_status(self):
        self.assertEqual(lookup(self.metrics, "mru_temperature_celsius",
                                sensor="modem-lte-sub6-pa2"), [-3.0])
        self.assertEqual(lookup(self.metrics, "mru_thermal_mitigation_state",
                                sensor="pa_lte_sdr0_dsc_state"), [1.0])

    def test_wan(self):
        m = self.metrics
        self.assertEqual(lookup(m, "wan_up", interface="TenGigE 1/0.1"), [1])
        self.assertEqual(lookup(m, "wan_receive_bytes_total"), [11590576895.0])
        self.assertEqual(lookup(m, "wan_transmit_bytes_total"), [909561439.0])
        self.assertEqual(lookup(m, "wan_receive_errors_total"), [3.0])

    def reconnect_metrics(self, state, uptime):
        """The fixture with the data context in the given state, as seen during a reconnect."""
        xml = REPLY.replace("<ctx_ipv4OperState>up</ctx_ipv4OperState>",
                            f"<ctx_ipv4OperState>{state}</ctx_ipv4OperState>")
        xml = xml.replace("<ctx_ipv4Uptime>39673</ctx_ipv4Uptime>",
                          f"<ctx_ipv4Uptime>{uptime}</ctx_ipv4Uptime>")
        return collector.parse_reply(ET.fromstring(xml), "0")

    def test_wan_counters_skipped_while_context_is_down(self):
        m = self.reconnect_metrics("down", 0)
        self.assertEqual(lookup(m, "wan_up", interface="TenGigE 1/0.1"), [0])
        self.assertEqual(lookup(m, "wan_receive_bytes_total"), [])
        self.assertEqual(lookup(m, "wan_transmit_bytes_total"), [])
        self.assertEqual(lookup(m, "wan_receive_errors_total"), [])

    def test_wan_counters_skipped_with_stale_values_right_after_reconnect(self):
        # Up again, but the router still reports the old counters and an uptime of 0.
        m = self.reconnect_metrics("up", 0)
        self.assertEqual(lookup(m, "wan_up", interface="TenGigE 1/0.1"), [1])
        self.assertEqual(lookup(m, "wan_connection_uptime_seconds"), [0.0])
        self.assertEqual(lookup(m, "wan_receive_bytes_total"), [])

    def test_wan_counters_published_once_uptime_has_started(self):
        m = self.reconnect_metrics("up", 8)
        self.assertEqual(lookup(m, "wan_receive_bytes_total"), [11590576895.0])

    def test_nat(self):
        m = self.metrics
        self.assertEqual(lookup(m, "nat_sessions_active"), [114.0])
        self.assertEqual(lookup(m, "nat_sessions_closed_total"), [10990.0])
        self.assertEqual(lookup(m, "nat_translated_in_packets_total"), [1907400.0])
        self.assertEqual(lookup(m, "nat_dropped_out_packets_total"), [71.0])
        self.assertEqual(lookup(m, "nat_sessions_dropped_memory_total"), [0.0])

    def test_reply_without_nat_still_works(self):
        root = ET.fromstring(REPLY)
        for data in list(root):
            for child in list(data):
                if child.tag.endswith("}system"):
                    data.remove(child)
        m = collector.parse_reply(root, "0")
        self.assertEqual(lookup(m, "nat_sessions_active"), [])
        self.assertEqual(lookup(m, "wan_up", interface="TenGigE 1/0.1"), [1])

    def test_filter_requests_nat_only_as_statistics(self):
        self.assertIn("<statistics/>", collector.FILTER)
        self.assertIn("ipservices/nat", collector.FILTER)
        ET.fromstring(f"<filter>{collector.FILTER}</filter>")

    def test_other_controller_is_ignored(self):
        # NAT belongs to the router, not to a modem controller.
        other = collector.parse_reply(ET.fromstring(REPLY), "1")
        self.assertEqual([n for n, _, _ in other if not n.startswith("nat_")], [])

    def test_render(self):
        text = collector.render([("a", {"x": 'q"\\'}, 1), ("b", {}, -1.5),
                                 ("c", {}, 11590576895.0)])
        self.assertEqual(text, 'a{x="q\\"\\\\"} 1\nb -1.5\nc 11590576895\n')


PWR_NS = "http://oneaccess-net.com/oneos/infrastructure/hwmgr-stats-show"


def power_row(date, rtc, low, high, avg):
    return (f"<history_rows><date>{date}</date><rtc>{rtc}</rtc>"
            "<sysUpTime>P1DT17H30M7S</sysUpTime>"
            f"<powerPIN_min>{low}</powerPIN_min><powerPIN_max>{high}</powerPIN_max>"
            f"<powerPIN_avg>{avg}</powerPIN_avg></history_rows>")


def power_reply(rows):
    """Reply shaped like the router's: the 15-minute table, plus the same
    data again under stat-15-min, which the parser must not count twice."""
    return ET.fromstring(
        f'<rpc-reply xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><data>'
        f'<power-consumption xmlns="{PWR_NS}"><historical-stats>'
        "<powerconverters><hs_index>1</hs_index><hs_pwrname>PWR_PIN</hs_pwrname>"
        f"<history_tables><hist_name>stat-15-min</hist_name>{''.join(rows)}"
        "</history_tables></powerconverters>"
        "<stat-15-min><powerconverters><hs_index>1</hs_index>"
        f"<hs_pwrname>PWR_PIN</hs_pwrname>{''.join(rows)}</powerconverters>"
        "</stat-15-min></historical-stats></power-consumption></data></rpc-reply>")


class PowerTest(unittest.TestCase):
    # 2026-12-03 11:50:00 local time is 10:50:00 UTC (router on CET, UTC+1).
    NOW = 1796295000.0 + 15

    def test_last_finished_interval_is_reported_with_its_end_time(self):
        root = power_reply([
            power_row("2026-12-03", "11:45:00", 11544, 14637, 12069),
            power_row("2026-12-03", "11:50:15", 11800, 12100, 11950)])
        out = collector.parse_power(root, now=self.NOW)
        got = {labels["stat"]: (value, stamp) for _, labels, value, stamp in out}
        end_ms = (1796295000 - 300) * 1000   # 10:45:00 UTC
        self.assertEqual(got, {"min": (11.544, end_ms), "max": (14.637, end_ms),
                               "avg": (12.069, end_ms)})
        self.assertEqual({tuple(l.items()) for _, l, _, _ in out},
                         {(("input", "PWR_PIN"), ("window", "15m"), ("stat", s))
                          for s in ("min", "max", "avg")})

    def test_only_the_running_interval_gives_nothing(self):
        root = power_reply([power_row("2026-12-03", "11:50:15", 1, 2, 3)])
        self.assertEqual(collector.parse_power(root, now=self.NOW), [])

    def test_empty_reply_gives_nothing(self):
        root = ET.fromstring('<rpc-reply xmlns="urn:ietf:params:xml:ns:netconf:'
                             'base:1.0"><data/></rpc-reply>')
        self.assertEqual(collector.parse_power(root), [])

    def test_row_order_does_not_matter(self):
        rows = [power_row("2026-12-03", "11:50:15", 1, 2, 3000),
                power_row("2026-12-03", "11:45:00", 1, 2, 2000),
                power_row("2026-12-03", "11:30:00", 1, 2, 1000)]
        out = collector.parse_power(power_reply(rows), now=self.NOW)
        self.assertEqual({v for n, l, v, _ in out if l["stat"] == "avg"}, {2.0})

    def test_render_with_timestamp(self):
        text = collector.render([("p", {"stat": "avg"}, 12.069, 1796293500000),
                                 ("q", {}, 1)])
        self.assertEqual(text, 'p{stat="avg"} 12.069 1796293500000\nq 1\n')

    def test_power_filter_is_valid_xml(self):
        ET.fromstring(f"<filter>{collector.POWER_FILTER}</filter>")
        self.assertIn("hwmgr-stats-show", collector.POWER_FILTER)


class SessionTest(unittest.TestCase):
    # A tiny NETCONF server. The argument selects how it answers.
    FAKE = textwrap.dedent("""
        import re, sys
        mode = sys.argv[1]
        end = "]]>]]>"
        ns = "urn:ietf:params:xml:ns:netconf:base:1.0"
        def send(text):
            sys.stdout.write(text + end); sys.stdout.flush()
        send('<hello xmlns="%s"/>' % ns)
        buffer = ""
        while True:
            c = sys.stdin.read(1)
            if not c:
                break
            buffer += c
            if not buffer.endswith(end):
                continue
            request, buffer = buffer[:-len(end)], ""
            match = re.search(r'message-id="(\\d+)"', request)
            if not match:
                continue
            if mode == "quit":
                sys.stderr.write("Permission denied (publickey).\\n")
                break
            body = "<data/>"
            if mode == "error":
                body = "<rpc-error><error-tag>access-denied</error-tag></rpc-error>"
            send('<rpc-reply xmlns="%s" message-id="%s">%s</rpc-reply>'
                 % (ns, match.group(1), body))
    """)

    def session(self, mode):
        session = collector.NetconfSession(
            [sys.executable, "-u", "-c", self.FAKE, mode], timeout=5)
        self.addCleanup(session.close)
        session.open()
        return session

    def test_repeated_requests(self):
        session = self.session("ok")
        self.assertEqual(session.get("<a/>").get("message-id"), "1")
        self.assertEqual(session.get("<a/>").get("message-id"), "2")

    def test_rpc_error(self):
        with self.assertRaisesRegex(ConnectionError, "access-denied"):
            self.session("error").get("<a/>")

    def test_lost_session_reports_ssh_message(self):
        with self.assertRaisesRegex(ConnectionError, "Permission denied"):
            self.session("quit").get("<a/>")

    def test_stale_data_is_withheld(self):
        c = collector.Collector(None, "0", 30)
        c.metrics = collector.parse_reply(ET.fromstring(REPLY), "0")
        text = c.exposition()
        self.assertIn("mru_up 0\n", text)
        self.assertNotIn("mru_rsrp_dbm", text)


IW_DEV = """phy#2
\tInterface iwl1.1
\t\tifindex 29
\t\tssid Example_5
\t\ttype AP
\t\tchannel 132 (5660 MHz)
\tInterface wlan0
\t\tifindex 27
\t\ttype AP
phy#1
\tInterface wlx000a520c1783
\t\ttype managed
\t\tssid Upstream
phy#0
\tInterface iwl0.1
\t\tssid Example_2.4
\t\ttype AP
"""

IW_STATIONS = """Station 8C:E9:EE:00:00:01 (on iwl1.1)
\tinactive time:\t40 ms
\tsignal:  \t-80 [-80, -82] dBm
Station 02:00:00:00:00:02 (on iwl1.1)
\tinactive time:\t900 ms
"""


class WifiTest(unittest.TestCase):
    def test_only_named_access_points_are_listed(self):
        self.assertEqual(collector.parse_iw_interfaces(IW_DEV),
                         [("iwl1.1", "Example_5"), ("iwl0.1", "Example_2.4")])

    def test_station_macs_are_lowercase_and_unique(self):
        self.assertEqual(collector.parse_iw_stations(IW_STATIONS),
                         ["02:00:00:00:00:02", "8c:e9:ee:00:00:01"])
        self.assertEqual(collector.parse_iw_stations(""), [])

    def test_metrics(self):
        macs = collector.parse_iw_stations(IW_STATIONS)
        m = collector.wifi_metrics(collector.parse_iw_interfaces(IW_DEV),
                                   {"iwl1.1": macs})
        self.assertEqual(lookup(m, "wifi_clients", interface="iwl1.1"), [2])
        self.assertEqual(lookup(m, "wifi_clients", interface="iwl0.1"), [0])
        self.assertEqual(len(lookup(m, "wifi_client_info")), 2)
        self.assertEqual(lookup(m, "wifi_client_info",
                                mac="8c:e9:ee:00:00:01", ssid="Example_5"), [1])


if __name__ == "__main__":
    unittest.main()
