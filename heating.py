import argparse
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from datetime import time as wall_time
from decimal import Decimal, InvalidOperation
from ipaddress import IPv4Address
from zoneinfo import ZoneInfo

from heating_status import HeatingHealth, serve_status


LOG = logging.getLogger("heating")
TIME_ZONE = "Europe/Amsterdam"
POLL_SECONDS = 30
SCHEDULE_TRANSITIONS = (
    (wall_time(6, 0), True),
    (wall_time(7, 30), False),
    (wall_time(18, 0), True),
    (wall_time(22, 0), False),
)
MODES = ("AUTO", "MANUAL", "HOLIDAY", "FROST", "SLOW")
# Each pair is (mode DP, Celsius setpoint DP).
MRC_PROFILES = (("2", "16"), ("103", "102"))
TUYA_VERSIONS = ("3.1", "3.2", "3.3", "3.4", "3.5")


class ThermostatError(Exception):
    """The thermostat could not be reached or is temporarily unsafe to control."""

    def __init__(self, message, *, reported_target=None):
        super().__init__(message)
        self.reported_target = reported_target


def required_setting(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} ontbreekt in thermostat.env.")
    return value


def to_tenths(value):
    try:
        temperature = Decimal(value)
    except InvalidOperation:
        temperature = Decimal("NaN")
    if (
        not temperature.is_finite()
        or not 5 <= temperature <= 40
        or temperature % Decimal("0.5")
    ):
        raise ValueError("gebruik een temperatuur van 5 tot 40 °C in stappen van 0,5 °C.")
    return int(temperature * 10)


@dataclass(frozen=True)
class ScheduleWindow:
    start: wall_time
    end: wall_time
    comfort: bool
    target: int

    @property
    def label(self):
        name = "Comfort" if self.comfort else "Low"
        return f"{self.start:%H:%M}–{self.end:%H:%M} · {name}"


@dataclass(frozen=True)
class Schedule:
    comfort: int
    low: int

    @classmethod
    def from_env(cls):
        temperatures = {}
        for name in ("COMFORT_C", "LOW_C"):
            value = required_setting(name)
            try:
                temperatures[name] = to_tenths(value)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
        if temperatures["LOW_C"] >= temperatures["COMFORT_C"]:
            raise ValueError("LOW_C moet lager zijn dan COMFORT_C.")
        return cls(comfort=temperatures["COMFORT_C"], low=temperatures["LOW_C"])

    def window_at(self, local_time):
        current = local_time.time()
        next_index = next(
            (index for index, (start, _) in enumerate(SCHEDULE_TRANSITIONS) if current < start),
            0,
        )
        start, comfort = SCHEDULE_TRANSITIONS[next_index - 1]
        end, _ = SCHEDULE_TRANSITIONS[next_index]
        return ScheduleWindow(start, end, comfort, self.comfort if comfort else self.low)

    def target_at(self, local_time):
        return self.window_at(local_time).target


@dataclass(frozen=True)
class ThermostatState:
    mode_dp: str
    target_dp: str
    mode: str
    target: int


def connect_thermostat():
    import tinytuya

    address = required_setting("TUYA_IP")
    try:
        IPv4Address(address)
    except ValueError as exc:
        raise ValueError("TUYA_IP moet het lokale IPv4-adres van de MRC zijn.") from exc

    version = required_setting("TUYA_VERSION")
    if version not in TUYA_VERSIONS:
        raise ValueError("TUYA_VERSION moet 3.1, 3.2, 3.3, 3.4 of 3.5 zijn.")

    device_id = required_setting("TUYA_DEVICE_ID")
    local_key = required_setting("TUYA_LOCAL_KEY")
    if len(local_key) != 16 or any(ord(char) > 255 for char in local_key):
        raise ValueError("TUYA_LOCAL_KEY moet 16 bytes lang zijn.")

    return tinytuya.Device(
        dev_id=device_id,
        address=address,
        local_key=local_key,
        version=float(version),
        connection_timeout=3,
        connection_retry_limit=1,
        send_retry_limit=0,
    )


def read_thermostat(device):
    response = device.status()
    if not isinstance(response, dict) or "Error" in response or "Err" in response:
        raise ThermostatError("MRC niet bereikbaar. Controleer LAN, sleutel en protocolversie.")
    dps = response.get("dps")
    if not isinstance(dps, dict) or not dps:
        raise ThermostatError("De MRC geeft geen statusgegevens terug.")

    profiles = [
        (mode_dp, target_dp)
        for mode_dp, target_dp in MRC_PROFILES
        if dps.get(mode_dp) in MODES
    ]
    if len(profiles) != 1:
        raise ThermostatError("MRC-profiel onbekend of dubbelzinnig.")
    if dps.get("107") is not False:
        raise ThermostatError("Celsius niet bevestigd door de MRC.")
    fault = dps.get("104")
    if type(fault) is not int:
        raise ThermostatError("Sensorstatus niet bevestigd door de MRC.")
    if fault != 0:
        raise ThermostatError(f"MRC meldt een sensorfout (code {fault}).")

    mode_dp, target_dp = profiles[0]
    target = dps.get(target_dp)
    if target is None:
        raise ThermostatError(
            f"MRC bereikbaar, maar doeltemperatuur ontbreekt (DP {target_dp}). "
            "Wijzig de doeltemperatuur eenmalig in Handmatig op de MRC of in de app."
        )
    if type(target) is not int or not 50 <= target <= 400:
        raise ThermostatError("De MRC meldt een ongeldige doeltemperatuur in Celsius.")
    return ThermostatState(mode_dp, target_dp, dps[mode_dp], target)


def require_manual(state):
    if state.mode != "MANUAL":
        raise ThermostatError(
            f"MRC staat op {state.mode}. Kies Handmatig om te regelen.",
            reported_target=state.target,
        )


def reconcile(device, schedule, now):
    state = read_thermostat(device)
    require_manual(state)
    target = schedule.target_at(now())
    if state.target == target:
        return target, False

    # A missing acknowledgement can still mean the command reached the MRC.
    # Use a fresh status query to verify the result before reporting success.
    device.set_value(state.target_dp, target)
    expected = ThermostatState(state.mode_dp, state.target_dp, state.mode, target)
    confirmed = read_thermostat(device)
    if confirmed != expected:
        raise ThermostatError(
            "De MRC heeft de nieuwe doeltemperatuur niet bevestigd.",
            reported_target=confirmed.target,
        )
    return target, True


def seconds_until_poll(now):
    # Align to :00 and :30 so the periodic checks include every schedule boundary.
    return POLL_SECONDS - now.timestamp() % POLL_SECONDS


def run_controller(device, schedule, now, health):
    LOG.info(
        "Regeling gestart (%s). Comfort %.1f °C, laag %.1f °C.",
        TIME_ZONE, schedule.comfort / 10, schedule.low / 10,
    )
    previous_issue = None
    while True:
        try:
            target, changed = reconcile(device, schedule, now)
        except (ThermostatError, OSError) as exc:
            if isinstance(exc, ThermostatError):
                issue = str(exc)
                reported_target = exc.reported_target
            else:
                issue = "LAN-verbinding onderbroken."
                reported_target = None
            health.record(False, now(), reported_target)
            if issue != previous_issue:
                LOG.warning("Regeling gepauzeerd. %s", issue)
            previous_issue = issue
        else:
            health.record(True, now(), target)
            if previous_issue is not None:
                LOG.info("Regeling hervat.")
                previous_issue = None
            if changed:
                LOG.info("Doeltemperatuur bevestigd: %.1f °C.", target / 10)
        time.sleep(seconds_until_poll(now()))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lokale Magnum MRC-vloerverwarmingsregeling.")
    parser.add_argument("command", nargs="?", choices=("run", "check"), default="run")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        if args.command == "check":
            state = read_thermostat(connect_thermostat())
            print(
                f"MRC-profiel DP {state.mode_dp}/{state.target_dp}, "
                f"modus {state.mode}, doeltemperatuur {state.target / 10:.1f} °C."
            )
            require_manual(state)
            return 0

        schedule = Schedule.from_env()
        zone = ZoneInfo(TIME_ZONE)
        device = connect_thermostat()
        health = HeatingHealth()

        def now():
            return datetime.now(zone)

        with serve_status(health, lambda: schedule.window_at(now()).label):
            run_controller(device, schedule, now, health)
    except (ValueError, ThermostatError) as exc:
        LOG.error("%s", exc)
        return 1
    except OSError:
        LOG.error("LAN-verbinding onderbroken.")
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
