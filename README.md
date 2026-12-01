# Magnum MRC floor-heating scheduler

I built this because the MAGNUM Heat app on my MRC 1 limits the built-in schedule to three periods, and my thermostat kept falling back to 23 °C outside the times I wanted it warm. I wanted warm floors in the morning and evening and a lower set temperature the rest of the day. This small Docker service applies that schedule directly over my home network. The MRC still uses its own sensors and floor-temperature limits.

## Daily schedule

| Local time | Set temperature |
| --- | --- |
| 06:00–07:30 | Comfort |
| 07:30–19:00 | Low |
| 19:00–22:00 | Comfort |
| 22:00–06:00 | Low |

The service raises the set temperature at the start of each comfort window. It uses `Europe/Berlin` time, including daylight saving time. Startup and reconnects apply the schedule for the current time. The two temperatures are configurable.

To customize the hours or time zone, edit `SCHEDULE_TRANSITIONS` and `TIME_ZONE` in [heating.py](heating.py). In the transitions, `True` selects the comfort temperature and `False` selects the low temperature. Set `TZ` in [compose.yaml](compose.yaml) to the same zone for local log timestamps, then rebuild the service.

## 1. Get the project

This project was tested with a **Magnum MRC 1 (825100)** using **Tuya 3.3**. Your Docker host needs to reach the thermostat on **TCP 6668**. Use Docker Compose **2.30 or later** with a current Docker Desktop installation or Docker Engine **28 or later** on Linux.

Clone the repository using the URL under **Code** on GitHub, or choose **Code → Download ZIP** and extract it. Open a shell in the project folder. [Install Docker Engine](https://docs.docker.com/engine/install/), [Install Docker Desktop](https://docs.docker.com/desktop/)

## 2. Find the thermostat details

1. **Local key and device ID.** Follow the instructions in [Tuya Local Key](https://github.com/vineetchoudhary/tuya-local-key). If your MRC needs to be paired with Smart Life, put it in Wi-Fi pairing mode under **Menu → Settings → Wi-Fi setup → Standard mode** and add it on your 2.4 GHz network. In the helper, select the MRC and copy its **Device ID** and **Local Key**. If you are reading the JSON, use **`id`** and **`local_key`**. Pairing again can change the local key. [MRC 1 manual](https://www.magnumheating.nl/wp-content/uploads/2023/10/MRC_quickguide_2023_EN_V1.pdf)
2. **Local IPv4 address.** Find the MRC in your router’s connected-device list. If the thermostat’s app shows its MAC address, use that to match the entry. A DHCP reservation lets the MRC keep the same address.
3. **Protocol version.** Use the version the discovery tool reports for your MRC. If you need to confirm the address or version, run a TinyTuya scan on a computer on the same LAN as the thermostat. Use the **Address** and **Version** from the row that matches your device ID. [TinyTuya network scanner](https://github.com/jasonacox/tinytuya#network-scanner)

<details>
<summary>Optional local scan with TinyTuya</summary>

This step requires Python on the computer running the scan. Use the commands for your system from the project directory.

Linux or macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m tinytuya scan -no-poll-configured
```

Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m tinytuya scan -no-poll-configured
```

</details>

## 3. Configure the service

For a fresh installation, copy [`thermostat.env.example`](thermostat.env.example) to `thermostat.env` next to `compose.yaml`.

Linux or macOS

```sh
install -m 600 thermostat.env.example thermostat.env
```

Windows PowerShell

```powershell
Copy-Item thermostat.env.example thermostat.env
```

Open `thermostat.env` in a text editor and fill in these fields.

| Setting | What to enter |
| --- | --- |
| `TUYA_IP` | The MRC’s local IPv4 address |
| `TUYA_DEVICE_ID` | The device’s `id` |
| `TUYA_LOCAL_KEY` | The device’s `local_key` |
| `TUYA_VERSION` | The reported LAN protocol version, such as `3.3` |
| `COMFORT_C` | The set temperature during the two comfort windows |
| `LOW_C` | A lower set temperature for the rest of the day |

Choose temperatures appropriate for the floor and sensor setup. The service accepts **5–40 °C in 0.5 °C steps**. Use a decimal point when needed. Paste the key literally, including characters such as `#` or `$`, without quotes or escapes. Keep `thermostat.env` and any key-tool exports private. This repository includes the example files for sharing.

## 4. Check the connection and start

1. Put the MRC in **Manual** mode and set its unit to **°C**.
2. Run the read-only check.

   ```sh
   docker compose run --build --rm heating check
   ```

3. Compare the reported set temperature with the thermostat display. Change the set temperature by one 0.5 °C step and run the check again. If the MRC initially omits its set temperature, changing it once in **Manual** mode can populate the field.
4. Start the scheduler once the check matches the display.

   ```sh
   docker compose up -d heating
   docker compose ps heating
   docker compose logs --tail 30 heating
   ```

## 5. Open the status page

On the Docker host, open [http://127.0.0.1:8088/](http://127.0.0.1:8088/). The read-only page shows the current set temperature reported by the MRC, the active time range, and the last thermostat check. **Healthy** means the MRC confirmed the scheduled target. The Docker health check uses `/healthz`.

To move the service to a Linux server or access the page from another device on your private network, follow the [local server deployment guide](DEPLOY.md).

## FAQ

### Can I uninstall the Smart Life app after setup?

Yes. Uninstall the phone app and leave the MRC paired to your Smart Life account. Keep the current device ID and local key in your private `thermostat.env` file. The scheduler uses those values to talk directly to the thermostat over your LAN. Removing the device from the app or deleting the account are separate actions. [Tuya device removal](https://support.tuya.com/en/help/_detail/K9hutgejuwfh1), [TinyTuya LAN control](https://github.com/jasonacox/tinytuya#description)

### Can I pair the MRC with another app or choose my own key?

[Tuyeasie](https://github.com/esauvisky/Tuyeasie) is an Android alternative that pairs Tuya devices over Wi-Fi hotspot mode and exposes the device ID and local key. Home Assistant is optional. Pairing still uses Tuya for initial activation, and compatibility with the MRC 1 remains unverified.

The stock MRC gets its local key during pairing. A self-generated key and fully offline pairing are unsupported by the documented setup. [Tuya Wi-Fi AP pairing](https://developer.tuya.com/en/docs/app-development/extension-activator-ap?id=Kcy3878yku80y)

### What if Smart Life shuts down?

An existing installation can keep working as long as the MRC responds on the LAN and its current key remains valid. A reset or re-pair requires a fresh key, which could become unavailable if Tuya stops providing the pairing service. Some Tuya devices stop responding locally after an extended loss of access to Tuya's servers. Long-term offline operation of this MRC remains unverified. If local scheduling becomes unavailable, you can still set the temperature on the thermostat itself. [Tuya Local offline operation notes](https://github.com/make-all/tuya-local#offline-operation-issues), [MRC 1 manual](https://www.magnumheating.nl/wp-content/uploads/2023/10/MRC_quickguide_2023_EN_V1.pdf)

### Does MAGNUM support using MAGNUM Heat alongside this scheduler?

MAGNUM Heating support confirmed that the MRC 1 uses Tuya with the MAGNUM Heat app. MAGNUM offers no supported way to retrieve the device ID or Tuya local key for an MRC 1 paired with MAGNUM Heat. It also offers no official local API for using MAGNUM Heat alongside a third-party controller.

MAGNUM recommends its app for control and programming. Local Tuya integrations fall outside its support, and changes to the pairing or the Tuya platform can affect whether they continue to work.

### Why did local control stop after I paired the MRC with MAGNUM Heat again?

Re-pairing can change the local key and leave the scheduler's configuration out of date. To restore the working setup, pair the MRC with Smart Life again and retrieve its current device ID and local key. [Tuya Local pairing notes](https://github.com/make-all/tuya-local#configuration), [Find the thermostat details](#2-find-the-thermostat-details)

On the machine running Docker, update `TUYA_DEVICE_ID` and `TUYA_LOCAL_KEY` in `thermostat.env` and confirm that `TUYA_IP` still matches the MRC's local address. Put the MRC in **Manual** mode with **°C** selected, then run the read-only check.

```sh
docker compose stop heating
docker compose run --rm heating check
```

Once the reported set temperature matches the display, recreate the service so it loads the new values.

```sh
docker compose up -d --force-recreate heating
```

## Operation and troubleshooting

- The scheduler checks the MRC at startup and every 30 seconds. When the MRC is unreachable, the last set temperature may stay active until the connection returns.
- Switching the MRC out of **Manual** pauses scheduling. To keep a manually chosen set temperature while staying in **Manual**, stop the service with `docker compose stop heating`.
- Run only one scheduler for a thermostat. Stop the service before rerunning the read-only `check`, then use `docker compose up -d heating` to resume.
- If the connection check fails, confirm that you used the local address and matching key for the current pairing, and that TCP 6668 is reachable from the Docker host. If health reports **Needs attention**, check `docker compose logs --tail 30 heating` for the cause.
- After editing the local configuration, use `docker compose up -d --force-recreate heating`. After updating the source, use `docker compose up -d --build heating`.
