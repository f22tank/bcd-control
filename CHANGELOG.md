# Changelog

## 0.1.0

First release.

- Live control of a Uniden BCD996XT over its serial port: display, signal meter, Scan,
  Hold, Lockout, keypad and knob, volume, squelch, frequency entry and presets.
- Live audio in the browser, plus an MP3 stream that keeps playing on a locked phone.
- Transmission log.
- Read-only memory backups: browse them or download them as JSON.
- Add-only programming of conventional systems (frequency lists) and P25/Motorola trunked
  systems, with a backup before each write and a read-back check after it.
- Library of frequency lists and trunked systems, importing RadioReference, CHIRP and
  spreadsheet CSVs.
- Built-in simulated scanner.
- Command-line diagnostics: `probe`, `read-memory`, `write-test`, `tone-test`, `devices`.
