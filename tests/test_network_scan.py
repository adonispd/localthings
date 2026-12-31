"""Finding appliances on the network instead of asking for an address (#1404).

`probing.scan` looks at every address of the subnets Home Assistant is on;
the config flow's empty-address submission runs it and offers what answered.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.localthings import config_flow as cf
from custom_components.localthings import probing
from custom_components.localthings.const import CONF_HOST, DOMAIN


def test_targets_are_the_subnets_other_hosts():
    hosts = probing.scan_targets("192.168.1.10", 24, skip=["192.168.1.20"])

    assert len(hosts) == 252
    assert "192.168.1.10" not in hosts and "192.168.1.20" not in hosts
    assert hosts[0] == "192.168.1.1" and hosts[-1] == "192.168.1.254"


def test_a_wide_subnet_is_cut_to_the_24_around_the_address():
    hosts = probing.scan_targets("10.1.7.9", 16)

    assert len(hosts) == 253
    assert {host.rsplit(".", 1)[0] for host in hosts} == {"10.1.7"}


def test_a_point_to_point_link_has_its_peer_and_a_host_route_nobody():
    assert probing.scan_targets("10.0.0.1", 31) == ["10.0.0.0"]
    assert probing.scan_targets("10.0.0.1", 32) == []


def test_scan_keeps_only_what_answered_in_address_order():
    answers = {
        "10.0.0.30": probing.ScanHit("10.0.0.30", "RF-A"),
        "10.0.0.4": probing.ScanHit("10.0.0.4"),
    }
    with patch.object(probing, "_scan_one", side_effect=answers.get):
        found = probing.scan(["10.0.0.30", "10.0.0.9", "10.0.0.4"])

    assert [hit.host for hit in found] == ["10.0.0.4", "10.0.0.30"]


def _probe(responders):
    return patch(
        "smartthings_local.protocol.dtls_probe.probe_dtls_ports",
        return_value=SimpleNamespace(responder_ports=responders),
    )


def test_a_dtls_answer_makes_a_hit_and_names_the_model():
    with (
        _probe((49154,)),
        patch.object(probing, "_legacy_http_open", return_value=False),
        patch.object(probing, "_discover_advertised_ports", return_value=((49154,), 5683)),
        patch.object(
            probing,
            "_read_plaintext_identity",
            return_value=probing.PlaintextIdentity(
                device_id="x", model="DW60", vendor_id="", firmware="", name="Dishwasher"
            ),
        ),
    ):
        assert probing._scan_one("10.0.0.7") == probing.ScanHit("10.0.0.7", "DW60")


def test_the_legacy_bridge_alone_makes_a_hit():
    with (
        _probe(()),
        patch.object(probing, "_legacy_http_open", return_value=True),
        patch.object(probing, "_discover_advertised_ports", side_effect=OSError),
    ):
        assert probing._scan_one("10.0.0.8") == probing.ScanHit("10.0.0.8", "")


def test_silence_is_not_a_hit():
    with _probe(()), patch.object(probing, "_legacy_http_open", return_value=False):
        assert probing._scan_one("10.0.0.9") is None


def _adapters():
    return [
        {"enabled": True, "ipv4": [{"address": "192.168.1.2", "network_prefix": 24}]},
        {"enabled": False, "ipv4": [{"address": "172.17.0.1", "network_prefix": 16}]},
    ]


async def _submit_empty(hass: HomeAssistant, found):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with (
        patch.object(cf.network, "async_get_adapters", return_value=_adapters()),
        patch.object(cf.probing, "scan", return_value=found) as scan,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: ""})
    return result, scan


async def test_an_empty_address_scans_and_offers_what_answered(
    hass: HomeAssistant, enable_custom_integrations
):
    MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "192.168.1.50"}).add_to_hass(hass)

    result, scan = await _submit_empty(hass, [probing.ScanHit("192.168.1.20", "DW60")])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scan_results"
    hosts = scan.call_args.args[0]
    # Not this machine, not a configured appliance, and not a disabled adapter.
    assert "192.168.1.2" not in hosts and "192.168.1.50" not in hosts
    assert not any(host.startswith("172.17.") for host in hosts)
    options = result["data_schema"].schema[CONF_HOST].config["options"]
    assert options == [{"value": "192.168.1.20", "label": "192.168.1.20 (DW60)"}]


async def test_a_scan_that_finds_nothing_returns_to_the_form_with_a_reason(
    hass: HomeAssistant, enable_custom_integrations
):
    result, _scan = await _submit_empty(hass, [])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "scan_empty"}


async def test_the_address_picked_from_a_scan_is_set_up_as_if_typed(
    hass: HomeAssistant, enable_custom_integrations
):
    result, _scan = await _submit_empty(hass, [probing.ScanHit("192.168.1.20")])

    with patch.object(
        cf.LocalThingsConfigFlow, "async_step_user", return_value={"type": FlowResultType.ABORT}
    ) as user:
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.168.1.20"}
        )

    user.assert_awaited_once_with({CONF_HOST: "192.168.1.20"})
