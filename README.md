## AI disclosure

This repo was written by Claude Fable 5, after a bit of a back and forth debug session.  The test setup did not use this script; Claude did the steps by hand iteratively, based on feedback supplied.  If the script doesn't work for you as-is, please feel free to repair yourself (either ask your own agent or do by hand) and submit a pull request with the fix.

# ghetto-ql580n

Turn a USB-only **Brother QL-570** label printer into a network **QL-580N** that
Brother's own software happily prints to.

Plug the QL-570 into any Linux box (a Raspberry Pi is perfect), run one
command, and every device on your LAN sees a genuine-looking network
"Brother QL-580N" — discoverable by P-touch Editor, installable with Brother's
QL-580N drivers, printable over raw port 9100.

## Install

```sh
curl -sSL https://raw.githubusercontent.com/EspoTek/ghetto-ql580n/master/install.sh | sudo bash
```

or from a clone:

```sh
git clone https://github.com/EspoTek/ghetto-ql580n
cd ghetto-ql580n
sudo ./install.sh
```

Requirements: Linux with systemd, Python 3 (stdlib only), Avahi. Debian /
Ubuntu / Raspberry Pi OS are handled automatically; on other distros install
`python3` and `avahi-daemon` yourself first.

## Using it

- **macOS — P-touch Editor**: the printer appears in Editor's printer list as
  a Brother QL-580N (no driver install needed on macOS 11+). Tested with
  P-touch Editor 5.3.23 on macOS 15 (Apple Silicon).
- **Windows**: install Brother's QL-580N driver from here: https://support.brother.com/g/b/downloadtop.aspx?c=au&lang=en&prod=lpql580eas
    Select "Brother Peer to Peer Network Printer"
    Specify by IP address (enter the local IP of the Linux server)
    Tested with Win11, the Win10 driver from Brother works fine.
    Both port modes work: **Raw** (port 9100) and **LPR** (port 515, any
    queue name — Brother's wizard defaults to LPR). If the queue shows
    offline with jobs stuck, untick **"SNMP Status Enabled"** in the port
    settings.
- **Anything else**: send raw QL raster data to port 9100 — with or without
  compression. Tools like [brother_ql](https://github.com/pklaus/brother_ql)
  work out of the box.
- **Optional CUPS**: a local CUPS queue on the same box (driver:
  `printer-driver-ptouch`, device URI `socket://127.0.0.1:9100`) can be
  shared for driverless IPP printing from phones and non-Brother apps.
  Localhost connections bypass the transcoder entirely, so any CUPS driver
  output passes through untouched.

## How it works

Three small pieces, all dependency-free Python + standard Linux plumbing:

1. **`ql-proxy.py`** — a TCP server on port 9100 (raw, like the real
   hardware) and port 515 (LPD / RFC 1179 receive-job, what Windows LPR
   ports speak) bridging to `/dev/ql570` (a udev-created stable symlink for
   USB vendor/product `04f9:2028`).
   The QL-570 and QL-580N speak the same raster protocol with exactly one
   difference that matters: **the 580N accepts TIFF/PackBits-compressed
   raster lines; the 570 does not** — and Brother drivers targeting a 580N
   always compress. The proxy parses the command stream, rewrites the
   compression-select command (`M 0x02` → `M 0x00`), and PackBits-decodes
   every raster line on the fly. The printer's status backchannel is relayed
   back to the client, and error-status blocks are logged.

2. **`brother-snmp.py`** — Brother software refuses to print to a network
   printer until an SNMP `GetRequest` for Brother's enterprise status OID
   (`1.3.6.1.4.1.2435.3.3.9.1.6.1.0`, community `internal`) returns the
   printer's 32-byte status block. This responder answers with the *real*
   printer's live status (fetched through the proxy), patching the model-code
   byte from QL-570 (`0x32`) to QL-580N (`0x33`). Media type, roll size, and
   error states are therefore always truthful — Brother apps show the actual
   roll loaded in the printer.

3. **Avahi service file** — advertises `_pdl-datastream._tcp` on port 9100
   with QL-580N TXT identity, which is how P-touch Editor finds the printer
   in the first place.

## Troubleshooting

- **Follow the logs**: `journalctl -u ql-proxy -f` and
  `journalctl -u brother-snmp -f`. Every connection, decompressed job, SNMP
  query, and printer error block is logged.
- **Red flashing LED**: the printer rejected a job. The proxy logs the
  printer's error-info bytes (`printer ERROR status: info1=... info2=...`) —
  media mismatch (your layout's label size vs the loaded roll) is the usual
  cause. Clear with a power-cycle or by opening/closing the lid.
- **Port 9100 already in use**: stop whatever holds it (commonly `p910nd`:
  `sudo systemctl mask --now p910nd`, then
  `sudo pkill -x p910nd`) and re-run the installer.
- **`unknown ESC i ...` in the log followed by a failed print**: some Brother
  software sent a command this proxy doesn't know the length of. Please open
  an issue with that log line.
- **Printer not found by apps**: check the advertisement is visible
  (`avahi-browse -art | grep QL-580N` from another Linux box, or Discovery.app
  on macOS), and that UDP 161, UDP 5353, TCP 9100 and TCP 515 are open on
  the Linux box's firewall.
- **Windows shows the printer offline / jobs never leave the queue**: untick
  "SNMP Status Enabled" in the port configuration — the Windows port monitor
  polls standard Printer-MIB OIDs this responder doesn't serve.

## Caveats

- One print job at a time (like the real hardware). Concurrent network jobs
  queue; a localhost (CUPS) job sent while another job is printing is
  refused, so retry it once the printer is free.
- No authentication, same as a real QL-580N — intended for trusted LANs.
- 62 mm media is where the transcoding path has real-world mileage; other
  widths use identical framing and should work, but reports are welcome.
- Only the QL-570 is targeted out of the box. Sibling models missing network
  variants (QL-500/550/560) speak near-identical raster and would likely work
  with the udev rule and model-code bytes adjusted — PRs welcome.

## License

MIT
