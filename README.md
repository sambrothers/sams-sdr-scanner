# Sam's SDR Scanner

<img src="app.svg" width="96" align="right" alt="">

**See the Bluetooth, Wi-Fi and radio devices around you, live, in your browser.**

![The scanner showing a signal meter, colored tiles and a list of devices](docs/screenshot.png)

## Why this exists

Modern homes are full of things that talk through the air: locks, lights, TVs, watches, meters, even car tires. Most people have no idea how much is being broadcast, or what it says.

This project makes it visible. It's for learning:

- what your own devices announce about themselves
- how crowded the airwaves around you are, and when
- how Bluetooth, Wi-Fi and low-cost software-defined radio (SDR) work

It shows what devices already broadcast. It doesn't connect to them, unlock anything or decode private content.

**It isn't for tracking people.** Other people's devices are counted, not followed, and that part can't be switched off. See [Privacy](#privacy).

## What it does

- Sorts devices into categories, such as locks, lights, TVs, speakers and tire sensors
- Shows a signal meter you can use to play hot and cold with your own devices
- Reads tire sensors, utility meters, weather stations and remotes with an SDR dongle
- Lists Wi-Fi networks with their security, bands and channels, and shows what to fix on your own
- Marks each device green (on the air now), yellow (within the hour) or red (within 4 hours, your own devices only)
- Records totals for 5 minutes to 30 days, with charts and a spreadsheet
- Shows everything a device announces, once you tick **Mine** on one you own
- Looks up maker logos and product photos, if you turn that on

## Hardware you need

| | Needed? | Notes |
|---|---|---|
| **Linux computer** | Yes | Built and tested on a Raspberry Pi 5. Other Debian or Ubuntu computers should work too. |
| **Bluetooth 4.0 or newer** | For Bluetooth devices | Built into the Raspberry Pi 5 and most laptops. A USB adapter works too. |
| **Wi-Fi with NetworkManager** | For Wi-Fi networks | Built-in Wi-Fi works. The scanner sees only the bands your adapter supports. |
| **Second Wi-Fi adapter** | Optional | Leaves your own connection alone while scanning, and can add bands. Being tested with an Alfa AWUS036AXML (2.4, 5 and 6 GHz). |
| **RTL-SDR dongle** | For radio devices | Built and tested with the [RTL-SDR Blog V4](https://www.rtl-sdr.com/). Other RTL-SDR dongles that work with rtl_433 should too. |
| **Antenna** | With the dongle | The small one that comes with most dongles is fine for 315, 433 and 915 MHz. |
| **Internet** | Optional | Only for logos, product photos and product pages. |

You can start with just the Bluetooth and Wi-Fi built into your computer, and add the rest later. A Raspberry Pi 5 has both.

If you add a USB adapter that also has Bluetooth, the scanner keeps using the built-in Bluetooth. Use `--bluetooth` to change that. Keep USB Wi-Fi adapters away from the dongle and its antenna, because they can cause interference.

## Software you need

- Debian, Ubuntu or Raspberry Pi OS, with Python 3.10 or newer (tested on Ubuntu 26.04)
- [rtl_433](https://github.com/merbanan/rtl_433), BlueZ, iw and Pillow, which the installer adds for you
- NetworkManager, for the Wi-Fi list only. Many desktop systems already use it. The installer doesn't add it, because switching network software can cut off your connection. Everything else works without it.

## Install

```bash
git clone https://github.com/sambrothers/sams-sdr-scanner.git
cd sams-sdr-scanner
bash install.sh
```

## Use

```bash
python3 scanner.py
```

It prints its address and opens the page in your browser, normally at <http://localhost:8092>. If another program is using that port, it picks a free one and tells you. Press Ctrl+C in the terminal to stop.

| Option | What it does |
|---|---|
| `--port 9000` | Use a port you choose |
| `--wifi NAME`, `--no-wifi` | Choose the Wi-Fi adapter, or leave Wi-Fi out |
| `--bluetooth NAME` | Choose the Bluetooth radio, such as `hci1` |
| `--no-radio` | Bluetooth only, for when you have no dongle |
| `--no-bluetooth` | Radio only |
| `--bands 315,433` | Listen only on these bands. Choose from 315, 345, 433 and 915 |
| `--no-browser` | Don't open the page automatically |
| `--help` | List these options |

The dongle listens to one band at a time, 20 seconds each. Fewer bands means fewer missed signals.

## Wi-Fi

If the computer uses NetworkManager, the scanner also lists Wi-Fi networks with their security, bands and channels. A spare adapter is used if there is one, so your own connection is left alone.

Tick **Mine** on your own network to see what to fix, such as WPS or old WPA. Those findings come only from what the network announces. The scanner never joins a network, tests passwords or disconnects anyone.

## Cases

Case mode is for security research and digital forensics practice, on devices you own or have written permission to test.

- Each case needs a case number, an examiner, an authority and a list of devices in scope. Only those are recorded one by one. Everything else is only counted.
- Each case has its own SQLite database, with UTC times and the data each device broadcast.
- The audit log is hash-chained: every entry includes the hash of the one before it.
- **Close and seal** writes a report and hashes every file with SHA-256. Keep the fingerprint it shows somewhere else. Without that, someone could change a case and reseal it unnoticed.
- **Verify** checks a sealed case. You can also check one without the scanner: `python3 casefile.py CASE`

It hasn't been validated for casework. Confirm important findings with a second, validated tool.

## Privacy

**Always on, with no setting to change it:**

- A temporary session keeps its data in its own SQLite file, `session.db`, and deletes that file when the session ends. If the scanner is off at that moment, it's deleted the next time you start it. Pictures and links you've turned on and copies you've downloaded stay. The file is overwritten first, but SD cards and SSDs can still hold traces.
- Other people's devices are never saved one by one.
- Other people's phones and other devices that change their Bluetooth ID are never matched up across changes. Your own Nest and MyQ devices, speakers and streaming boxes can be.
- A utility meter can only be marked as yours by typing the number printed on it. Readings from other meters are never shown or saved. Recordings keep only totals, such as "12 phones." The 1 day and 1 week views list only the kinds and models heard on each day.
- Other people's health devices and police equipment are shown only as "Personal device."
- IDs of devices that aren't yours stay off the main list. While you're adding a device, you see the last few characters so you can pick the right one.
- Other people's Wi-Fi networks are kept in memory for up to an hour and never saved. The IDs of their routers never reach the page.
- The page can only be opened on the computer running it.

**Your choice:**

- Full details and history are kept only for devices you tick as **Mine**. Collecting this about devices that don't belong to you may be illegal, so only tick what you own or have permission to test.
- Logos and product photos are **off** until you turn them on. When on, the names of makers and products near you are sent to jsDelivr, Icecat, Wikimedia Commons and some makers' own sites. A list of Bluetooth companies is also downloaded from GitHub once a week.
- **Find product pages automatically** is also off until you turn it on. Each new product or maker is looked up once with DuckDuckGo, and the page is saved in the database for next time.
- Each device says how it was identified: **confirmed** by a standard code it broadcasts, **likely** from its name or broadcast, or a **guess** from its maker. Broadcasts can be faked, so even confirmed isn't proof. Choose **Fix** to correct a name. That's saved for that kind of device, never with an ID.
- Maker and product names are links. Nothing is sent until you click one. Then that website sees your internet address. DuckDuckGo, which finds many of the product pages, sees the product's name too.
- **Erase data** clears the logs or everything, except cases. Those stay in the `cases` folder until you delete it.

## If something goes wrong

Choose **Show log** near the bottom of the page. You can also set how much it writes down.

| Problem | Try this |
|---|---|
| "Another program is using the radio" | Close other programs using the dongle, such as SDR++ or Gqrx. |
| The dongle isn't found | Newer dongles may need a newer driver. See the [RTL-SDR setup guide](https://www.rtl-sdr.com/rtl-sdr-quick-start-guide/). |
| No Bluetooth devices | Run `bluetoothctl show` and check that it says `Powered: yes`. |
| No Wi-Fi networks | Run `nmcli device` and check that your Wi-Fi adapter is listed and isn't "unmanaged" or "unavailable". |
| No tire sensors | Most only transmit while the car is moving. |
| A device is in the wrong category | Choose **Fix** beside it. |
| Few product photos | Only photos with a clean, white background are used, and many devices never say which model they are. |

## Credits and license

© 2026 Sam Brothers. Written with the help of Claude, an AI assistant.

Licensed under the GNU General Public License, version 3 or later. See [LICENSE](LICENSE). The SB logo is Sam Brothers' personal mark. If you publish your own version, please use your own name and logo.

Radio decoding is done by [rtl_433](https://github.com/merbanan/rtl_433). For the icons and data lists, see [THIRD_PARTY.md](THIRD_PARTY.md).

Company names and logos belong to their owners. This project isn't affiliated with or endorsed by any of them.
