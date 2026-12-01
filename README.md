# BCD Control

Web control for the **Uniden BCD996XT** scanner, in one Docker container.

Plug the scanner into a Raspberry Pi or any Linux box. From any browser on your network
(phone included) you can then:

- **Run the scanner**: see its live display, signal meter and what it's receiving. Use
  Scan, Hold and Lockout, the full keypad and the knob, set volume and squelch, tune a
  frequency, and save presets.
- **Listen live**: hear the scanner's audio in the browser with low delay. There's also an
  MP3 stream that keeps playing when your phone is locked.
- **Keep a log of transmissions**: every time squelch opens, with channel or talkgroup,
  system, group, frequency, mode, signal and length.
- **Back up its memory**: read every system, site, group, channel and talkgroup on the
  scanner, browse it, and download it as JSON.
- **Program it**: add a conventional system from a frequency list, or a P25 or Motorola
  trunked system from its sites and talkgroups. Lists and systems can be imported from
  RadioReference CSV exports, CHIRP exports or spreadsheets. Programming only adds: nothing
  already on the scanner is touched (see [Safety](#safety)).

It also runs against a **built-in simulated scanner**, so you can try everything first.

> Not affiliated with or endorsed by Uniden. "Uniden" and "BCD996XT" are used only to say
> which scanner this works with.

## Try it (no scanner needed)

```sh
docker run --rm -p 8080:8080 -e BCD_SIMULATE=1 ghcr.io/OWNER/bcd-control
```

Open <http://localhost:8080>.

## Set it up with your scanner

### 1. Cables

| Scanner | Computer | For |
| --- | --- | --- |
| Rear DB-9 serial port (or the front remote port, with Uniden's cable) | USB-to-serial adapter (FTDI or Prolific) | control |
| Rear **REC** jack, 3.5 mm | line or mic input of a USB sound card | audio (optional) |

The REC output has a fixed level that doesn't depend on the volume knob. If the sound card
has only a mic input, keep its capture gain low (`alsamixer -c <card>`) so it doesn't clip.

### 2. The scanner

**Menu → Settings → Set Serial Port**: choose the port you cabled and a baud rate
(115200, or 57600 if your firmware doesn't offer it). Use the same rate in `BCD_BAUD`.

### 3. Run it

```sh
mkdir bcd-control && cd bcd-control
curl -LO https://raw.githubusercontent.com/OWNER/bcd-control/main/docker-compose.yml
curl -L -o .env https://raw.githubusercontent.com/OWNER/bcd-control/main/.env.example
# edit .env: serial device, baud, audio device, password
docker compose run --rm scanner devices      # lists serial ports and sound cards
docker compose run --rm scanner probe        # checks the serial link
docker compose up -d
```

`probe` should print `MDL -> MDL,BCD996XT` and the firmware version. "No response" means
the port, baud rate or cable is wrong.

Open `http://<host>:8080`.

### Settings

All settings are environment variables. In Docker Compose they go in `.env`.

| Variable | Default | |
| --- | --- | --- |
| `BCD_SERIAL_DEVICE` | `/dev/ttyUSB0` | Compose only: the host's serial device, mapped to `/dev/scanner` inside the container. Prefer the stable `/dev/serial/by-id/...` path. |
| `BCD_BAUD` | `115200` | Must match the scanner. |
| `BCD_AUDIO_DEVICE` | none | ALSA capture device, e.g. `plughw:CARD=Device,DEV=0`. Without it there's no live audio. |
| `BCD_PASSWORD` | none | Ask for this password in the browser (any user name). |
| `BCD_NAME` | `BCD996XT` | What the page calls the scanner. |
| `BCD_HANG_TIME` | `1.5` | Seconds of closed squelch that end a logged transmission. |
| `BCD_KEEP_DAYS` | `30` | Days of the transmission log to keep (0 keeps everything). |
| `BCD_SIMULATE` | `0` | `1` runs the built-in simulated scanner instead. |
| `BCD_PORT` | | Outside Docker: the serial port, e.g. `/dev/ttyUSB0`. |
| `BCD_HTTP_PORT`, `BCD_HTTP_HOST` | `8080`, `0.0.0.0` | Where the web interface listens. |
| `BCD_DATA` | `data` (`/data` in Docker) | Where the SQLite database is kept. |

### Security

There are no user accounts, only one optional password. Anyone who can open the page can
control the scanner and write to its memory.

- Set `BCD_PASSWORD` if anyone else can reach the port.
- If it's reachable from outside your network, put it behind a reverse proxy with HTTPS.
  Basic authentication sends the password with every request.

The container runs as an unprivileged user with a read-only root filesystem and no
capabilities. It reaches the hardware only through the devices and groups in
`docker-compose.yml`.

## Safety

The scanner's memory holds what you've programmed, which can be a lot of work. So:

- **Reading memory is read-only.** The reader can send only program-mode enter and exit
  (`PRG`, `EPG`), `MEM`, `SIH`, and the "get" forms of `SIN`, `TRN`, `SIF`, `TFQ`, `GIN`,
  `CIN` and `TIN`. Anything else is refused in code before it reaches the serial port.
- **Programming only adds.** The writer creates one new system and fills it in. Every set,
  append or delete command must name something it created itself in the same run. The only
  delete it can send is for that new system. Commands that would change your existing
  systems are refused in code.
- **Every write is checked.** Before writing, the scanner's memory is read into a backup.
  After writing, the new system is read back and compared with what was meant to be
  written. If anything failed or doesn't match, the new system is deleted again. Each run
  keeps a log of every command and reply.

While its memory is read or written, the scanner shows "Remote Mode" and doesn't scan.
Afterwards it is put back to scanning.

## Limits

- **CTCSS/DCS tones aren't programmed.** Firmware 1.07.03 accepts a tone over the serial
  port but doesn't keep it. Set tones on the scanner. `bcd-control tone-test` checks this on
  your firmware.
- **P25 Phase II (TDMA) talkgroups are left out.** The BCD996XT decodes Phase I only.
  Encrypted talkgroups (RadioReference mode `E`) are left out too. Partly encrypted ones
  (`e`) are kept.
- **Motorola systems** use the standard 800 MHz band plan. Sites below 806 MHz need a
  custom band plan, which isn't supported yet.
- **One scanner per container.** Run a second container for a second scanner.
- **Tested on:** a BCD996XT with firmware 1.07.03. Its serial protocol is shared with other
  Uniden XT models, which may work but haven't been tried. Reports are welcome.

## Diagnostics

With the service stopped, so the serial port is free:

```sh
docker compose stop scanner
docker compose run --rm scanner probe                 # model, firmware, one status poll
docker compose run --rm scanner read-memory --raw     # read-only memory dump
docker compose run --rm scanner write-test            # add, check and delete a locked-out test system
docker compose run --rm scanner write-test --conventional
docker compose run --rm scanner tone-test             # does this firmware keep CTCSS/DCS codes?
docker compose start scanner
```

The test systems are named `BCDC WRITE TEST` and `BCDC TONE TEST`. They are locked out, and
each command deletes its test system again (`write-test --keep` leaves it on the scanner).

## Using the library from Python

`bcdcontrol.scanner` needs only `pyserial`:

```python
import asyncio
from bcdcontrol.scanner import Scanner, MemoryReader, SerialTransport


async def main():
    t = SerialTransport("/dev/ttyUSB0", 115200)
    await t.open()
    memory = await MemoryReader(t.request).read()
    print(memory["counts"])
    await t.close()


asyncio.run(main())
```

`Scanner.run(listener)` keeps a connection up and reports state, transmissions and audio to
your listener. `MockBCD996XT` is the simulator, which is handy in tests.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
cd frontend && npm ci && npm run build && cd ..
BCD_SIMULATE=1 .venv/bin/bcd-control serve           # http://localhost:8080
.venv/bin/pytest && .venv/bin/ruff check . && .venv/bin/mypy bcdcontrol
```

For UI work, run `npm run dev` in `frontend/`. It proxies the API to the service on port
8080.

The protocol details come from Uniden's *BCD996XT Operation Specification* (section 7.13,
Remote Command) and were checked against a real scanner.

## License

MIT. See [LICENSE](LICENSE).
